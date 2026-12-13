"""Mart flattening: ``lower_marts(mart_set, draft) -> MartLowering``
(S-0027/martir–S-0027/validation-compile-errors-batched-with-guardrails, S-0027/D-6).

Pure: spec in, wide schema out — every consumer sees the *resolved* column
set, never the flatten recipe. Each mart resolves against the draft IR's
entities, relationships, and reachable metrics: the base entity anchors the
grain; ``via:`` steps flatten declared ``many_to_one``/``one_to_one``
relationships transitively in authored order under mandatory prefixes;
``date:`` steps expand a base-entity date/timestamp column into
``<role>_<bucket>`` columns for exactly ``{day, week, month, quarter, year}``
(S-0027/D-4). Every flattened column becomes a requestable
:class:`~bloomery.ir.MartDimensionIR` (S-0027 (§10)), and every column traces
to exactly one source entity column.

Validation is total — this module never raises. Violations are collected as
:class:`~bloomery.errors.GuardrailError` leaves: :class:`GrainViolation`
(mart grain must equal the base grain, and measure grain must strictly equal
mart grain — S-0027/D-2), :class:`FanoutRisk` (a ``via:`` step that is not
a declared, transitively reachable ``many_to_one``/``one_to_one``
relationship — S-0027/D-3), :class:`HistoricalFanout` (a ``via:`` step onto an
``scd: type2`` entity without an ``as_of:`` anchor, an anchor declared on an
entity that is not historical or naming a base column that is not temporal,
or a ``base:`` of a ``type2`` entity — S-0040/D-1, S-0040/D-2, S-0040/phase-2-the-as-of-join),
:class:`MartMissingTimeDimension` (a
measure-carrying mart without a date role — S-0027/D-9), and untyped
:class:`GuardrailError` leaves for collisions and unresolvable names. The
guardrail stage (S-0023/stage-shape) batches them into its single aggregate; a
mart with any violation contributes no :class:`~bloomery.ir.MartIR`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from bloomery.errors import (
    FanoutRisk,
    GrainViolation,
    GuardrailError,
    HistoricalFanout,
    InvariantViolated,
    MartMissingTimeDimension,
    MeasureRef,
    guaranteed,
)
from bloomery.ir import (
    OK_COLUMN,
    REJECT_SUFFIX,
    Cardinality,
    DimensionRef,
    GrantsIR,
    MartAssertIR,
    MartColumnIR,
    MartDimensionIR,
    MartIR,
    MartJoinIR,
    Materialization,
    SCDKind,
    carries_quality_flags,
    partition_specs,
)
from bloomery.semantic import AsOfState, qualify_as_of
from bloomery.spec.marts import ViaStep
from bloomery.typing import (
    BoolType,
    DateType,
    DecimalType,
    IntType,
    LogicalType,
    StringType,
    TimestampType,
    VariantType,
)

if TYPE_CHECKING:
    from bloomery.ir import EntityIR, ProjectIR, RelationshipIR
    from bloomery.spec.marts import DateRoleStep, Mart, MartSet

# ----------------------- #

__all__ = [
    "DATE_BUCKETS",
    "HAS_QUALITY_FLAGS",
    "MartLowering",
    "lower_marts",
]

#: The bucket set a date role expands into — exactly the S-0028 ``TimeGrain``
#: set minus ``hour``, which is deliberately not expanded (S-0027/D-4).
DATE_BUCKETS = ("day", "week", "month", "quarter", "year")

#: The quality dimension every mart over a quality-carrying entity flattens in
#: (S-0033/schema-additions-and-the-array-capability, S-0033/D-9 — the S-0027 amendment). It is an **ordinary
#: dimension**, which is the whole point: "revenue excluding flagged rows"
#: becomes a plain ``MetricRequest`` filter, not a new planner concept. It is
#: *derived* from the base entity's generated ``_quality_ok`` per the D23
#: physical contract (``has_quality_flags = NOT _quality_ok``) — never by
#: re-evaluating the rules over the mart, which would be a second
#: implementation of the same predicate and the two would drift.
HAS_QUALITY_FLAGS = "has_quality_flags"

_TYPE_NAMES: dict[type[LogicalType], str] = {
    StringType: "string",
    IntType: "int",
    BoolType: "bool",
    DateType: "date",
    TimestampType: "timestamp",
    VariantType: "variant",
}


def _type_name(t: LogicalType) -> str:
    if isinstance(t, DecimalType):
        return f"decimal({t.precision}, {t.scale})"

    return _TYPE_NAMES[type(t)]


# ....................... #


@dataclass(frozen=True, slots=True)
class MartLowering:
    """The flattener's product: cleanly lowered marts (sorted by name) and
    every violation found, as guardrail leaves for the stage aggregate."""

    marts: tuple[MartIR, ...]
    violations: tuple[GuardrailError, ...]


# ....................... #


@dataclass(slots=True)
class _Flatten:
    """Mutable per-mart flatten state, threaded through the authored steps.

    ``prefixes`` maps each flattened entity to its *earliest* prefix (``""``
    for the base): when the same entity is flattened twice, chains keep
    resolving against the first flatten — deterministic, authored-order rule.
    """

    columns: dict[str, MartColumnIR]
    prefixes: dict[str, str]
    joins: list[MartJoinIR]
    roles: list[str]


# ....................... #


def _grain_prose(entity_name: str, entities: dict[str, EntityIR]) -> str:
    entity = entities.get(entity_name)
    return entity.grain if entity is not None else "undeclared in this project"


# ....................... #


#: What a `type2` entity's author is told to do instead. The two sides of the
#: refusal used to share one line, because there was one shipped answer; the
#: as-of join (S-0040/phase-2-the-as-of-join) gave the *flatten* side a better one and left the
#: base side where it was, so they are now two.
#:
#: A join can be qualified by an anchor. A base cannot: there is nothing to
#: qualify, and the grain lie — a mart declaring one row per entity over a
#: relation holding one per version — is untouched by any predicate. Telling a
#: base-side author to add an `as_of:` would route them to a clause with
#: nowhere to go.
#:
#: Both lead with the current reading (S-0080/D-5), which each side has. It
#: leads only now that the closure proves a rollup over a current-reading mart
#: (S-0080/D-4) — before, it sent the author from this refusal into
#: `HISTORICAL_GRAIN`.
_HISTORICAL_FLATTEN_FIX = (
    "Fix: declare reading: current on the via: step to read each key's current "
    "version, or declare an anchor — as_of: <a date or timestamp column of the base> — "
    "to read the dimension as of that instant, or declare the entity scd: type1"
)

_HISTORICAL_BASE_FIX = (
    "Fix: declare reading: current on the mart to read each key's current version, "
    "or declare the entity scd: type1, or build a type1 current-view entity "
    "from it and base the mart on that"
)


def _historical_leaf(
    step: ViaStep,
    rel: RelationshipIR,
    entities: dict[str, EntityIR],
    base: EntityIR,
    step_path: str,
) -> list[GuardrailError]:
    """The leaves for the historical/anchor pairing on this step (S-0040
    D1, §5.3), or ``[]``.

    Which state the pairing is in is **not decided here** — it is
    :func:`~bloomery.semantic.qualify_as_of`, shared with the grain model that
    admits a dependency across a historical relationship only when the same
    call comes back qualified (S-0017/D-4). Two readings of SCD2 validity in
    one compiler is the divergence that row exists to prevent. What stays here
    is the wording: a mart author is told which spec line to change, which is
    not what a rollup proof needs from the same fact.

    A list rather than an optional so the callers can splice it into whatever
    they were already returning: these leaves never *replace* a structural
    refusal, they accompany one.

    An entity no mapping lowers yields ``[]``: it has no ``scd`` to read, and
    its own leaf is the one worth reporting.
    """
    to_entity = entities.get(rel.to_entity)

    if to_entity is None:
        return []

    # S-0080/D-1: the current reading replaces the anchor on a type2 hop. The
    # two pairings it refuses are worded here; the one it admits is
    # `qualify_as_of`'s CURRENT, the state the closure reads (S-0080/D-4).
    if step.reading == "current":
        if step.as_of is not None:
            msg = (
                f"flatten step declares both reading: current and as_of: {step.as_of!r} — "
                "one reads the version current now, the other the version current at the "
                "anchor, and a hop reads one version (S-0080/D-1). Fix: drop one of them"
            )
            return [HistoricalFanout(msg, source_path=step_path)]

        if to_entity.scd is not SCDKind.TYPE2:
            msg = (
                f"flatten step declares reading: current, but {rel.to_entity!r} is not "
                "scd: type2 — it holds one row per key, so there is no current version to "
                "choose and no valid_to column to read it by (S-0080/D-1). Fix: drop the "
                "reading, or declare the entity scd: type2"
            )
            return [HistoricalFanout(msg, source_path=step_path)]

    match qualify_as_of(
        reading=base, target=to_entity, as_of=step.as_of, current=step.reading == "current"
    ):
        case AsOfState.CURRENT | AsOfState.QUALIFIED:
            return []

        case AsOfState.UNANCHORED:
            # The join would be an equality on the relationship's columns and
            # nothing else, and a ``type2`` relation holds one row per version
            # per key, so it matches every version and multiplies the base
            # grain. Nothing downstream notices.
            msg = (
                f"flatten step joins entity {rel.to_entity!r} through relationship "
                f"{rel.name!r} ({rel.cardinality}), and {rel.to_entity!r} is declared "
                "scd: type2 — without an anchor the emitted join carries no validity "
                f"predicate, so it matches every version of each {rel.to_entity!r} key "
                "and each base row is multiplied by that key's version count. The "
                "declared cardinality is a claim about the domain; the relation holds "
                f"one row per version (S-0040/D-1). {_HISTORICAL_FLATTEN_FIX}"
            )

        case AsOfState.ANCHOR_ON_CURRENT:
            # There is no version to choose between, so the anchor names a
            # reading that does not exist. Left accepted it would emit a
            # predicate against columns the relation does not have.
            msg = (
                f"flatten step declares as_of: {step.as_of!r}, but {rel.to_entity!r} is not "
                "scd: type2 — it holds one row per key, so there is no version to read the "
                "join as of, and the validity columns the anchor joins against do not exist "
                "on it (S-0040/phase-2-the-as-of-join). Fix: drop the as_of, or declare the entity scd: type2"
            )

        case AsOfState.INSTANT:
            # The instant is a request's (S-0100/D-9). A mart is built with
            # none, so reaching here means a caller asked for one it has not.
            msg = "a mart's flatten step was qualified at a request's instant"
            raise InvariantViolated(msg)

        case AsOfState.ANCHOR_UNKNOWN:
            # The anchor is read from the base row rather than from anywhere in
            # the mart, because that is where a fact's own date lives —
            # including in the two-hop shape S-0040/phase-2-the-as-of-join calls the common
            # case, where only the foreign key arrives through another flatten.
            known = sorted(c.name for c in base.columns)
            msg = (
                f"flatten step declares as_of: {step.as_of!r}, which names no column of the "
                f"mart's base entity {base.name!r}; known: {known}. The anchor is the fact's "
                "own date, so it is read from the base row (S-0040/phase-2-the-as-of-join). Fix: name a date "
                "or timestamp column of the base"
            )

        case AsOfState.ANCHOR_NOT_TEMPORAL:
            # Refusing a non-temporal anchor here rather than letting it reach
            # SQL is the same call the SQLMesh time-column check makes —
            # comparing a string to an interval bound is a comparison an engine
            # will happily perform and answer wrongly.
            #
            # `_type_name`, not the dataclass repr: the author wrote
            # `type: int`, and telling them `IntType()` names a class they have
            # never seen.
            column = guaranteed(
                (c for c in base.columns if c.name == step.as_of),
                expected=f"column {step.as_of!r} on {base.name!r}",
                by="qualify_as_of, which returns ANCHOR_UNKNOWN when it is absent",
            )
            msg = (
                f"flatten step declares as_of: {step.as_of!r}, which is "
                f"{_type_name(column.type)} on {base.name!r} — an anchor is compared against "
                f"{rel.to_entity!r}'s validity interval, and only a date or timestamp orders "
                "against one (S-0040/phase-2-the-as-of-join). Fix: name a date or timestamp column of the "
                "base"
            )

    return [HistoricalFanout(msg, source_path=step_path)]


# ....................... #


def _flatten_via(
    step: ViaStep,
    index: int,
    path: str,
    draft: ProjectIR,
    entities: dict[str, EntityIR],
    base: EntityIR,
    state: _Flatten,
) -> list[GuardrailError]:
    """One ``via:`` step: validate the relationship, record the resolved join,
    and flatten the joined entity's columns under the step's prefix."""
    step_path = f"{path}.flatten[{index}].via"
    rel = next((r for r in draft.relationships if r.name == step.via), None)

    if rel is None:
        known = sorted(r.name for r in draft.relationships)
        msg = f"flatten step names no declared relationship {step.via!r}; known: {known}"
        return [FanoutRisk(msg, source_path=step_path)]

    # Historical is checked *beside* the structural rules below rather than
    # after them, because the two are independent: ``one_to_many`` is a
    # property of the relationship and ``scd: type2`` a property of the
    # entity, and a step can be wrong in both ways at once. Behind an early
    # return it was the second reason that never got reported — and putting it
    # first would only have suppressed the other one instead. The stage exists
    # so an author fixes a spec in one round-trip, so both leaves go out.
    historical = _historical_leaf(step, rel, entities, base, step_path)

    if rel.cardinality is Cardinality.ONE_TO_MANY:
        msg = (
            f"relationship {rel.name!r} is one_to_many: flattening it multiplies the "
            f"mart's own rows once per {rel.to_entity!r} row (S-0023/grain-the-fan-out-guard). Fix: "
            "flatten only many_to_one/one_to_one relationships, or model a mart at "
            f"the grain of {rel.to_entity!r}"
        )
        return [*historical, FanoutRisk(msg, source_path=step_path)]

    if rel.from_entity not in state.prefixes:
        msg = (
            f"relationship {rel.name!r} joins from entity {rel.from_entity!r}, which is "
            "neither the base nor a previously flattened entity — chains flatten "
            "transitively in authored order (S-0027/D-3). Fix: flatten a relationship "
            f"reaching {rel.from_entity!r} first"
        )
        return [*historical, FanoutRisk(msg, source_path=step_path)]

    to_entity = entities.get(rel.to_entity)

    if to_entity is None:
        msg = (
            f"relationship {rel.name!r} joins entity {rel.to_entity!r}, which no mapping "
            "lowers — a mart cannot flatten an unbuilt entity"
        )
        return [GuardrailError(msg, source_path=step_path)]

    if historical:
        return historical

    from_prefix = state.prefixes[rel.from_entity]
    state.joins.append(
        MartJoinIR(
            relationship=rel.name,
            entity=rel.to_entity,
            prefix=step.prefix,
            on=tuple((f"{from_prefix}{from_col}", to_col) for from_col, to_col in rel.via),
            as_of=step.as_of,
            role_of=step.role_of,
            reading=step.reading,
        )
    )
    violations: list[GuardrailError] = []

    for column in to_entity.columns:  # sorted by name on EntityIR
        flattened = f"{step.prefix}{column.name}"
        existing = state.columns.get(flattened)
        if existing is not None:
            msg = (
                f"flattened column {flattened!r} (column {column.name!r} of entity "
                f"{rel.to_entity!r}) collides with the column already flattened from "
                f"entity {existing.source_entity!r} — collisions are errors, never "
                "auto-renamed (S-0027/D-3). Fix: change the prefix"
            )
            violations.append(GuardrailError(msg, source_path=f"{path}.flatten[{index}].prefix"))
            continue
        state.columns[flattened] = MartColumnIR(
            name=flattened,
            type=column.type,
            source_entity=rel.to_entity,
            source_column=column.name,
            # The declared role rides on every column the step flattens
            # (S-0007/roles-for-any-dimension): the family is what plays the
            # role, and the member is the source column it keeps.
            role_of=step.role_of,
        )

    state.prefixes.setdefault(rel.to_entity, step.prefix)

    return violations


# ....................... #


def _flatten_date(
    step: DateRoleStep,
    index: int,
    path: str,
    base: EntityIR,
    state: _Flatten,
) -> list[GuardrailError]:
    """One ``date:`` step: validate role and source column, then expand into
    the ``<role>_<bucket>`` columns with their :class:`DimensionRef`s."""
    role_path = f"{path}.flatten[{index}].role"

    if step.role in state.roles:
        msg = (
            f"date role {step.role!r} is declared more than once — a mart may declare "
            "the same role at most once (S-0027/date-roles). Fix: rename one of the roles"
        )
        return [GuardrailError(msg, source_path=role_path)]

    state.roles.append(step.role)
    date_path = f"{path}.flatten[{index}].date"
    # Any column flattened so far, the base's own or one a to-one step brought
    # in: its value is single per base row, so its buckets keep the mart's
    # grain (S-0027/D-11). A bucket of another role, and the derived quality
    # flag, are not columns a role can be declared over.
    candidates = {
        name: column
        for name, column in state.columns.items()
        if column.ref is None and name != HAS_QUALITY_FLAGS
    }
    source = candidates.get(step.date)

    if source is None:
        msg = (
            f"date role {step.role!r} names column {step.date!r}, which is not a column "
            f"of base entity {base.name!r} or one flattened before this step "
            f"(S-0027/D-11); known columns: {sorted(candidates)}"
        )
        return [GuardrailError(msg, source_path=date_path)]

    if not isinstance(source.type, (DateType, TimestampType)):
        msg = (
            f"date role source column {step.date!r} has type "
            f"{_type_name(source.type)!r}; a role-playing time dimension requires a "
            "date or timestamp column (S-0027/date-roles)"
        )
        return [GuardrailError(msg, source_path=date_path)]

    # The join whose column the buckets truncate; the base's own is `None`. A
    # flattened column is named after its join's prefix, which is how
    # `emit.lower.marts` finds an attribute's owner and why a bucket, named
    # after its role, has to carry it (S-0027/D-12).
    via = (
        None
        if source.source_entity == base.name and source.name == source.source_column
        else guaranteed(
            (
                join.prefix
                for join in state.joins
                if join.entity == source.source_entity
                and source.name == f"{join.prefix}{source.source_column}"
            ),
            expected=f"the join that flattened column {source.name!r}",
            by="the via step that put the column in the mart, which names it after its prefix",
        )
    )

    violations: list[GuardrailError] = []

    for bucket in DATE_BUCKETS:
        name = f"{step.role}_{bucket}"
        existing = state.columns.get(name)
        if existing is not None:
            msg = (
                f"date-role column {name!r} collides with the column already flattened "
                f"from entity {existing.source_entity!r} — collisions are errors, never "
                "auto-renamed (S-0027/D-3). Fix: rename the role"
            )
            violations.append(GuardrailError(msg, source_path=role_path))
            continue
        state.columns[name] = MartColumnIR(
            name=name,
            type=DateType(),  # buckets are calendar dates; emitters cast (S-0027/D-4)
            # Traced to the entity column itself, so the zone guard reads the
            # clock of the entity the date belongs to (S-0027/D-11).
            source_entity=source.source_entity,
            source_column=source.source_column,
            ref=DimensionRef(dimension=bucket, role=step.role),
            via=via,
        )

    return violations


# ....................... #


def _flatten_quality(base: EntityIR, path: str, state: _Flatten) -> list[GuardrailError]:
    """Flatten ``has_quality_flags`` when the base entity carries rules
    (S-0033/schema-additions-and-the-array-capability — the S-0027 amendment).

    Only the **base** contributes it: a mart is a fact table at exactly its
    base grain, so "was this row suspect" is a statement about the base row.
    Joined dimension entities keep their own flags on their own silver models
    (their generated columns are not ``EntityIR.columns`` and so never flatten
    through a ``via:`` step at all).

    An entity with no rules gets no column rather than a constant ``FALSE``
    one: the dimension would then be present-but-meaningless on marts whose
    base never evaluates anything, and a request filtering on it would read as
    "no flagged rows" instead of "nothing to flag".

    **A step-produced base gets none unless its relation actually has the two
    columns** — :func:`~bloomery.ir.carries_quality_flags` is the one
    definition of that, shared with the quality mart and with the Tier 2
    emission that puts them there. A ``python_model`` output's rows are
    written by the generated wrapper, which projects exactly the manifest's
    declared columns, so there is no ``_quality_flags`` to reduce and no
    ``_quality_ok`` to negate; and a ``fail`` rule stops the run rather than
    marking a row (S-0034/emission-and-the-dag), so nothing survives to be flagged in the
    first place. Flattening the dimension anyway emitted
    ``NOT customer._quality_ok`` against a relation with no such column: a mart
    that compiled clean, passed every golden, and failed on its first run with
    a binder error naming a generated column the author never wrote. A
    ``sql_model`` output carrying an ``on_fail: flag`` rule *does* have them
    (S-0059/onfail-flag-on-a-tier-2-output), and gets the dimension like any other base.
    """

    if not base.quality or not carries_quality_flags(base):
        return []

    existing = state.columns.get(HAS_QUALITY_FLAGS)

    if existing is not None:
        msg = (
            f"base entity {base.name!r} declares quality rules, so the mart flattens in the "
            f"reserved dimension {HAS_QUALITY_FLAGS!r} (S-0033/schema-additions-and-the-array-capability) — but the base already "
            f"has a column of that name. Collisions are errors, never auto-renamed "
            f"(S-0027/D-3). Fix: rename the entity field"
        )
        return [GuardrailError(msg, source_path=f"{path}.base")]

    state.columns[HAS_QUALITY_FLAGS] = MartColumnIR(
        name=HAS_QUALITY_FLAGS,
        type=BoolType(),
        source_entity=base.name,
        # Traced to the generated ``_quality_ok`` (D23), not re-derived: the
        # mart projection is ``NOT <base>._quality_ok``.
        source_column=OK_COLUMN,
    )

    return []


# ....................... #


def _check_measures(
    mart: Mart,
    path: str,
    draft: ProjectIR,
    entities: dict[str, EntityIR],
) -> list[GuardrailError]:
    """S-0027/validation-compile-errors-batched-with-guardrails rules 1 and 5: measures are reachable metrics whose
    grain strictly equals the mart grain."""
    metrics = {m.name: m for m in draft.metrics}
    unreachable = {u.name: u for u in draft.unreachable}
    violations: list[GuardrailError] = []

    for measure in mart.measures:
        measure_path = f"{path}.measures.{measure}"
        metric = metrics.get(measure)
        if metric is None:
            if measure in unreachable:
                missing = list(unreachable[measure].missing)
                msg = (
                    f"measure {measure!r} is an unreachable metric — its leaves "
                    f"{missing} have no mapped derivation path (S-0022/availability-and-reachability-bloomery-resolve-reach-py), so the "
                    "mart cannot serve it. Fix: map the missing leaves, or remove the "
                    "measure"
                )
            else:
                msg = f"measure names no declared metric {measure!r}; known: {sorted(metrics)}"
            violations.append(GuardrailError(msg, source_path=measure_path))
            continue
        if metric.grain != mart.grain:
            msg = (
                f"measure {measure!r} has grain {metric.grain!r} "
                f"({_grain_prose(metric.grain, entities)}), not the mart's grain "
                f"{mart.grain!r} ({_grain_prose(mart.grain, entities)}) — measure grain "
                "must strictly equal mart grain (S-0027/D-2). Flattened into the mart "
                f"it is duplicated once per {mart.grain!r} row and any SUM over it "
                "overstates. Fix: remove it from this mart's measures, or serve it "
                f"from a mart at grain {metric.grain!r}"
            )
            violations.append(
                GrainViolation(
                    msg,
                    source_path=measure_path,
                    offending_measures=(MeasureRef(measure=measure, grain=metric.grain),),
                )
            )

    return violations


# ....................... #


def _check_asserts(mart: Mart, path: str, state: _Flatten) -> list[GuardrailError]:
    """Every assertion names columns of the **flattened** mart (S-0033/D-89).

    Checked against ``state.columns`` rather than the base entity's, because
    that is the schema the audit runs over: a ``by:`` naming a bucket column a
    ``date:`` role produced is legitimate — it is the ``ordered_month`` case
    §10's example is about — and a ``measure:`` naming a prefixed column
    flattened from a joined entity is too.

    Names are checked here rather than at parse for the reason every other
    resolution check is: the mart's column set does not exist until the
    flatten steps have run (S-0019/D-4).
    """
    violations: list[GuardrailError] = []
    seen: set[str] = set()

    for index, clause in enumerate(mart.assert_):
        where = f"{path}.assert[{index}]"
        if clause.name in seen:
            msg = (
                f"two assertions on this mart are named {clause.name!r} — the name is the "
                "audit's identity, so the second would overwrite the first's artifact"
            )
            violations.append(GuardrailError(msg, source_path=f"{where}.name"))
        seen.add(clause.name)
        for role, column in (("measure", clause.measure), *(("by", name) for name in clause.by)):
            if column in state.columns:
                continue
            msg = (
                f"assertion {clause.name!r} names {role} column {column!r}, which this mart "
                f"does not carry; flattened columns: {sorted(state.columns)}"
            )
            violations.append(GuardrailError(msg, source_path=f"{where}.{role}"))

    return violations


# ....................... #


def _materialization(mart: Mart) -> Materialization:
    """S-0019/D-7, applied to marts as to entities (S-0027/goals): explicit
    wins; else partitioned marts default to incremental-by-partition."""

    if mart.materialization is not None:
        return Materialization(mart.materialization)

    if mart.partition_by:
        return Materialization.INCREMENTAL_BY_PARTITION

    return Materialization.FULL


# ....................... #


def _mart_ir(name: str, mart: Mart, state: _Flatten) -> MartIR:
    columns = tuple(sorted(state.columns.values(), key=lambda c: c.name))
    # Every flattened column is a requestable dimension (S-0027 (§10)). A
    # bucket column's ref.qualified equals its column name, so sorting by
    # column name is sorting by qualified name.
    dimensions = tuple(
        MartDimensionIR(
            ref=column.ref if column.ref is not None else DimensionRef(dimension=column.name),
            column=column.name,
        )
        for column in columns
    )
    return MartIR(
        name=name,
        grain=mart.grain,
        base=mart.base,
        columns=columns,
        measures=tuple(sorted(mart.measures)),
        dimensions=dimensions,
        joins=tuple(state.joins),  # authored order — join order is semantic
        partition_by=partition_specs(mart.partition_by),
        materialization=_materialization(mart),
        asserts=_mart_asserts(mart),
        cost_hint=mart.cost_hint,
        owner=mart.owner,
        grants=GrantsIR(select=mart.grants.select) if mart.grants is not None else None,
        reading=mart.reading,
        label=mart.label,
    )


# ....................... #


def _mart_asserts(mart: Mart) -> tuple[MartAssertIR, ...]:
    """The mart's aggregate assertions, sorted by name (S-0033/D-89).

    Bounds ride in ``params`` as text, the carrier every other bounded rule in
    this compiler uses (S-0033/D-57): a ``range`` bound and a mart assertion's
    bound are the same kind of value, and a second representation for it is how
    the two come to disagree about ``1e3``.
    """

    return tuple(
        sorted(
            (
                MartAssertIR(
                    name=clause.name,
                    column=clause.measure,
                    agg=clause.agg,
                    by=clause.by,
                    params=tuple(
                        sorted(
                            (bound, str(value))
                            for bound, value in (("min", clause.min), ("max", clause.max))
                            if value is not None
                        )
                    ),
                    blocking=clause.on_fail == "fail",
                )
                for clause in mart.assert_
            ),
            key=lambda clause: clause.name,
        )
    )


# ....................... #


def _reject_base(mart: Mart) -> str | None:
    """The message refusing a mart based on a reject table, or ``None``.

    S-0033/D-15: a mart's ``base`` must be a **silver entity**, never a
    ``<entity>__reject`` table. Reject tables hold raw source payloads under
    their own retention and are deliberately *not* an analytic surface (§7.4:
    they are never exposed through ``MetricRequest``) — a mart over one would
    publish quarantined PII through the semantic layer and report numbers
    built from rows the pipeline decided to withhold.

    Refused on the *name*, before the "no mapping lowers this entity" fallback,
    so the author reads why rather than a generic missing-entity message.
    """

    if not mart.base.endswith(REJECT_SUFFIX):
        return None

    entity = mart.base.removesuffix(REJECT_SUFFIX)
    return (
        f"mart base names the reject table {mart.base!r}: a mart's base must be a silver "
        f"entity, never a quarantine surface (S-0033/schema-additions-and-the-array-capability, S-0033/D-15). Reject rows hold raw "
        "source payloads under their own retention and are deliberately not queryable "
        f"through the semantic layer (§7.4). Fix: base the mart on {entity!r}, and read "
        "quarantine volume from the gold.mart_data_quality mart (§5.8)"
    )


# ....................... #


def _lower_mart(
    name: str, mart: Mart, draft: ProjectIR
) -> tuple[MartIR | None, list[GuardrailError]]:
    path = f"marts: marts.{name}"
    entities = {e.name: e for e in draft.entities}
    rejected = _reject_base(mart)

    if rejected is not None:
        return None, [GuardrailError(rejected, source_path=f"{path}.base")]

    base = entities.get(mart.base)

    if base is None:
        msg = (
            f"mart base names entity {mart.base!r}, which no mapping lowers; "
            f"mapped entities: {sorted(entities)}"
        )
        return None, [GuardrailError(msg, source_path=f"{path}.base")]

    violations: list[GuardrailError] = []

    if mart.reading == "current" and base.scd is not SCDKind.TYPE2:
        msg = (
            f"mart declares reading: current, but its base {mart.base!r} is not scd: type2 — "
            "it holds one row per key, so there is no current version to choose and no "
            "valid_to column to read it by (S-0080/D-1). Fix: drop the reading, or declare "
            "the entity scd: type2"
        )
        violations.append(HistoricalFanout(msg, source_path=f"{path}.reading"))

    reads_current = mart.reading == "current" or any(
        isinstance(step, ViaStep) and step.reading == "current" for step in mart.flatten
    )

    if reads_current and _materialization(mart) is not Materialization.FULL:
        # S-0080/D-3: a version stops being current after the partition that
        # holds it was written, and no incremental run revisits that partition.
        msg = (
            f"mart reads current versions but materializes {_materialization(mart).value} — "
            "a version that stops being current after its partition is written stays in "
            "the mart, so the mart would keep reading it as current (S-0080/D-3). Fix: "
            "declare materialization: full"
        )
        violations.append(GuardrailError(msg, source_path=f"{path}.materialization"))

    if base.scd is SCDKind.TYPE2 and mart.reading != "current":
        # S-0040/D-2. Nothing is multiplied here — there is no join — but the
        # mart declares one row per entity while the relation holds one per
        # entity per version, so every measure over it counts revisions rather
        # than entities. That is the same grain lie ``GrainViolation`` refuses
        # above, arriving through the physical relation instead of the header.
        msg = (
            f"mart base names entity {mart.base!r}, which is declared scd: type2 — the "
            f"relation holds one row per {mart.base!r} version, while the mart's grain "
            f"({mart.grain!r}) claims one row per {mart.base!r}. Every measure over it "
            f"counts revisions (S-0040/D-2). {_HISTORICAL_BASE_FIX}"
        )
        violations.append(HistoricalFanout(msg, source_path=f"{path}.base"))

    if mart.grain != mart.base:
        msg = (
            f"mart grain {mart.grain!r} does not equal its base entity {mart.base!r} "
            f"(grain: {base.grain}) — a mart is a fact table at exactly its base grain "
            f"(S-0027/D-2). Fix: declare grain: {mart.base}, or rebase the mart"
        )
        violations.append(GrainViolation(msg, source_path=f"{path}.grain"))

    state = _Flatten(
        columns={
            column.name: MartColumnIR(
                name=column.name,
                type=column.type,
                source_entity=base.name,
                source_column=column.name,
            )
            for column in base.columns
        },
        prefixes={base.name: ""},
        joins=[],
        roles=[],
    )
    violations.extend(_flatten_quality(base, path, state))

    for index, step in enumerate(mart.flatten):
        if isinstance(step, ViaStep):
            violations.extend(_flatten_via(step, index, path, draft, entities, base, state))
        else:
            violations.extend(_flatten_date(step, index, path, base, state))

    violations.extend(_check_measures(mart, path, draft, entities))
    violations.extend(_check_asserts(mart, path, state))

    if mart.measures and not state.roles:
        msg = (
            f"mart carries measures {sorted(mart.measures)} but declares no date role — "
            "MetricFlow requires agg_time_dimension on every measure and fails obscurely "
            "without one (S-0027/D-9). Fix: add a date role flatten step, e.g. "
            "{date: <date/timestamp column>, role: <role>}"
        )
        violations.append(MartMissingTimeDimension(msg, source_path=path))

    if violations:
        return None, violations

    return _mart_ir(name, mart, state), []


# ....................... #


def lower_marts(mart_set: MartSet | None, draft: ProjectIR) -> MartLowering:
    """Resolve every authored mart against the draft IR (S-0027/D-6).

    Total — never raises: the cleanly lowered marts come back sorted by name,
    and every violation across all marts comes back as guardrail leaves for
    the stage's single aggregate (S-0023/stage-shape). A mart with any violation
    contributes no :class:`MartIR`; a project without a marts document lowers
    to the empty tuple (S-0027/D-7).
    """

    if mart_set is None:
        return MartLowering(marts=(), violations=())

    marts: list[MartIR] = []
    violations: list[GuardrailError] = []

    for name in sorted(mart_set.marts):
        mart_ir, found = _lower_mart(name, mart_set.marts[name], draft)
        violations.extend(found)
        if mart_ir is not None:
            marts.append(mart_ir)

    return MartLowering(marts=tuple(marts), violations=tuple(violations))
