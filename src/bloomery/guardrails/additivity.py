"""The additivity guard (S-0023/additivity, S-0023/D-6, S-0023/D-11).

Checked over ``MetricIR.additivity`` on the draft IR:

- A ``non_additive`` metric declared without a ``derived:`` block (S-0050
  D1) is :class:`~bloomery.errors.NonAdditiveWithoutComponents`, whatever
  ``expr:`` it carries: on a mart an ``expr`` names columns, never the metrics
  it depends on, so it decomposes nothing (S-0053/D-14). With nothing
  additive to recompute from at query time, the metric could only ever be
  answered by storing it, which the next rule forbids. Its remediation names
  ``additivity: ratio`` for the quotient case, never a ``ratio:`` block under
  this word, which the shape guard refuses (S-0053/D-7).
- A :data:`~bloomery.ir.COMPUTED` metric — ``non_additive`` or ``ratio`` — may
  **never** materialize as a stored number. At M4 the only place that could
  arise is an entity column sharing the metric's name — a stored
  :class:`~bloomery.errors.AdditivityViolation`; emitters re-refuse
  independently (S-0025), defense in depth.
- A ``ratio`` metric needs no rule of its own beyond that one. Its operands are
  guaranteed by the shape guard, which refuses ``additivity: ratio`` without a
  ``ratio:`` block and a ``ratio:`` block under any other word (S-0053/D-2).
- A ``semi_additive`` metric aggregates only over dimensions *other than* its
  ``over:`` dimension: a missing ``semi_additive: {over, rule}`` policy makes
  the invariant unenforceable, and an expression that explicitly aggregates
  the ``over`` dimension away violates it directly — both
  :class:`~bloomery.errors.AdditivityViolation`. The query-time lowering of
  ``rule`` is S-0028's, not this stage's (D11).
- An ``additive`` metric must be telling the truth (S-0053/D-1, S-0053/D-2). Until
  then the word was taken on trust — the two rules above inspect only metrics
  declared ``non_additive`` or ``semi_additive``, so a false ``additive``
  claim was the one declaration nothing read. Two shapes are decidable from
  the spec alone and both are :class:`~bloomery.errors.FalseAdditivityClaim`:
  an ``avg`` re-averaged, and a measure summed across the very axis its origin
  grain is taken along.
- A ``distinct_count`` metric is a ``count_distinct`` over the identity it
  counts, and nothing else (S-0053/additivity-algebra; logs/T-0028.md). The word is what
  keeps every rollup — a composed branch, a rollup mart — from re-aggregating
  the stored count: summing per-group distinct counts double-counts an
  identity present in several. So a ``distinct_count`` with any other
  aggregation is an additive measure wearing a non-additive word, and is
  :class:`~bloomery.errors.FalseAdditivityClaim`.
  The converse — ``count_distinct`` under ``additive`` — is the allowlist rule
  above, whose remedy names this word.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

from sqlglot import exp

from bloomery.errors import (
    AdditivityViolation,
    FalseAdditivityClaim,
    GuardrailError,
    InvariantViolated,
    NonAdditiveWithoutComponents,
)
from bloomery.ir import Additivity
from bloomery.semantic import grain_of
from bloomery.typing import DateType, TimestampType

if TYPE_CHECKING:
    from bloomery.ir import EntityIR, MetricIR, ProjectIR, SqlExpr

# ----------------------- #

__all__ = [
    "check_additivity",
]


def _aggregates_over(expr: SqlExpr, dimension: str) -> bool:
    return any(
        col.name == dimension
        for agg in expr.ast().find_all(exp.AggFunc)
        for col in agg.find_all(exp.Column)
    )


# ....................... #


def _check_not_stored(metric: MetricIR, draft: ProjectIR, path: str) -> list[GuardrailError]:
    """A `COMPUTED` metric may not also exist as a stored column (S-0023/D-6).

    Shared by both computed classes rather than written twice: the reason is
    the class's own — a metric recomputed from components at query time and a
    column of the same name are two different numbers wearing one name, and
    re-aggregating the stored one does not give back what the components
    produce. The message says that rather than "a stored average", which was
    true only of the class this check used to serve alone. S-0053/D-2 is the
    same claim stated for ratios specifically.
    """

    stored = sorted(
        entity.name
        for entity in draft.entities
        for column in entity.columns
        if column.name == metric.name
    )

    if not stored:
        return []

    msg = (
        f"metric {metric.name!r} is {metric.additivity.value} and may not be materialized "
        f"as a stored number, but entity {stored[0]!r} stores a column of that name — a "
        "stored result re-aggregates wrongly — the value read back is not the value the "
        "components produce (S-0023/D-6). Fix: store the components and rename either the "
        "column or the metric; this metric is recomputed at query time"
    )

    return [AdditivityViolation(msg, source_path=path)]


# ....................... #


def _check_non_additive(metric: MetricIR, draft: ProjectIR, path: str) -> list[GuardrailError]:
    violations: list[GuardrailError] = []

    # The `ratio:` case is the shape guard's (S-0053/D-7), which refuses the
    # block under this word, so it is not reported twice. An `expr:` is no
    # decomposition: on a mart it names columns, never the metrics it depends
    # on (S-0050/D-16), so `agg: median` over `expr: amount` recomputes nothing,
    # and every consumer already refused or dropped it (S-0053/D-14, #455).
    if metric.ratio is None and metric.derived is None:
        expr_note = (
            " Its expr: is not one: it aggregates mart columns, not the metrics it depends on."
            if metric.expr is not None
            else ""
        )
        msg = (
            f"metric {metric.name!r} is non_additive but declares no derived: block — there "
            "is nothing additive to recompute it from at query time, so it could only ever "
            "be answered by storing it, which is forbidden (S-0023/additivity)."
            f"{expr_note} Fix: a derived: expression over the metrics it is recomputed "
            "from, or — if it is a quotient — additivity: ratio with ratio: {numerator, "
            "denominator} naming its additive components; a median or another aggregate "
            "with no decomposition has no non_additive form, so drop the metric"
        )
        violations.append(NonAdditiveWithoutComponents(msg, source_path=path))

    violations.extend(_check_not_stored(metric, draft, path))

    return violations


# ....................... #


def _check_semi_additive(metric: MetricIR, path: str) -> list[GuardrailError]:
    if metric.semi_additive is None:
        msg = (
            f"metric {metric.name!r} is semi_additive but declares no semi_additive: "
            "{over, rule} policy — without the over: dimension the only-aggregate-over-"
            "other-dimensions invariant is unenforceable (S-0023/D-11). Fix: add "
            "semi_additive: {over: <date column>, rule: last|first|avg|min|max}, where "
            "<date column> is the column a date role is declared over on every mart "
            "listing the metric (S-0023/D-13)"
        )
        return [AdditivityViolation(msg, source_path=path)]

    over = metric.semi_additive.over.dimension

    if metric.expr is not None and _aggregates_over(metric.expr, over):
        msg = (
            f"metric {metric.name!r} is semi_additive over {over!r} but its expr "
            f"aggregates {over!r} away — a semi_additive metric may only be aggregated "
            "over dimensions other than its over: dimension (S-0023/D-6). Fix: remove "
            f"the aggregation of {over!r}; the over-dimension rule "
            f"({metric.semi_additive.rule}) is applied at query time"
        )
        return [AdditivityViolation(msg, source_path=path)]

    return []


# ....................... #


#: Aggregations that **provably re-aggregate**, and the only ones an
#: ``additive`` claim is accepted over. An allowlist rather than a denylist,
#: because ``agg`` is a free string — nothing validates it against a
#: vocabulary — so a denylist blesses every spelling it has not heard of,
#: including typos and engine-specific names bloomery cannot reason about.
#:
#: The line is not idempotence but whether *any* rollup operator over the
#: stored value exists: ``sum``, ``min`` and ``max`` roll up under themselves,
#: and ``count`` rolls up under ``sum`` — the total is the sum of the counts.
#: An average, a median and a distinct count leave nothing to roll up from.
_REAGGREGABLE: Final = ("sum", "min", "max", "count")

#: Aggregations that accumulate magnitude across rows, and so are the ones a
#: snapshot's repeated state actually corrupts. ``min``, ``max`` and ``count``
#: over a snapshot are honest questions — the lowest balance in the period,
#: the number of account-days — and refusing them would be telling an author
#: to declare a restriction their query does not need.
_ACCUMULATING: Final = ("sum",)

#: How to repair an additive claim, per aggregation. The default is for an
#: aggregation bloomery does not recognise, where the honest thing to say is
#: that it cannot verify the claim rather than that the claim is false.
_REMEDIES: Final = {
    "avg": (
        "declare the additive components and let the quotient be calculated at query "
        "time — additivity: ratio with ratio: {numerator, denominator} naming them"
    ),
    "median": (
        "a median has no additive decomposition, so there is nothing to recompute it "
        "from — keep it at its own grain, or declare additivity: non_additive with a "
        "derived: block if one exists"
    ),
    "count_distinct": (
        "a distinct count cannot be summed across groups without double-counting an "
        "entity present in several — declare additivity: distinct_count, which is "
        "computed from rows at the requested grain and never rolled up"
    ),
}

_UNKNOWN_REMEDY = (
    "bloomery cannot verify that this aggregation re-aggregates, and will not accept an "
    f"additive claim it cannot check — the ones it knows are {', '.join(_REAGGREGABLE)}. "
    "If this aggregation does roll up, that is a gap worth reporting; if it does not, "
    "declare additivity: ratio with a ratio: block, or additivity: non_additive with a "
    "derived: decomposition"
)


def _check_average(metric: MetricIR, path: str) -> list[GuardrailError]:
    """An ``additive`` claim is accepted only over an aggregation whose rollup
    is known to be sound (S-0053/D-2).

    ``AVG(AVG(x))`` weights each group equally instead of each row, so a
    re-aggregated average is wrong wherever the groups differ in size — which
    is every real dataset. D2 is the general statement: a ratio is stored as
    its operands, never as the materialized quotient, because the quotient
    cannot be rolled up and looks exactly like a number that can.

    An ``agg`` of ``None`` is not judged here: a metric with no aggregation of
    its own has no rollup to be wrong about, and its shape is
    ``check_metrics``' business.
    """

    if metric.agg is None or metric.agg in _REAGGREGABLE:
        return []

    msg = (
        f"metric {metric.name!r} declares additivity: additive with agg: {metric.agg}, "
        "which bloomery does not accept an additive claim over (S-0053/D-2). Fix: "
        f"{_REMEDIES.get(metric.agg, _UNKNOWN_REMEDY)}"
    )

    return [FalseAdditivityClaim(msg, source_path=path)]


# ....................... #


def _check_snapshot(
    metric: MetricIR, entity: EntityIR, draft: ProjectIR, path: str
) -> list[GuardrailError]:
    """A measure is not additive along the axis its own grain is taken over
    (S-0053/D-1).

    The origin grain is the entity's key, read through the grain model so that
    "what the grain is" keeps one definition rather than growing a second,
    weaker one here (S-0017). A temporal determinant in that key means each
    row is a *snapshot* — one row per account per day — and summing across the
    axis adds every day's copy of the same money. Additive across the other
    determinants, and not across this one, is exactly what ``semi_additive``
    says, which is why that is what the message asks for.

    **Only an accumulating aggregation is at risk.** A ``min``, ``max`` or
    ``count`` over a snapshot asks an honest question — the lowest balance in
    the period, the number of account-days — and none of them is corrupted by
    the same state appearing on many days. Only ``sum`` adds the repeated
    magnitude, so only ``sum`` is refused.

    **A temporal key column is not enough on its own either** (see
    logs/T-0019.md, D-107). An entity keyed ``(payment_id, paid_at)`` is one row per payment:
    ``paid_at`` is functionally dependent on ``payment_id`` and the key is
    merely redundant, so there is no axis to be non-additive over — and telling
    that author to declare ``semi_additive`` would assert a rollup axis that
    does not exist. Nothing in the key distinguishes the two shapes, so the
    check asks the question §6 actually poses: is the axis *exposed for
    rollup*? A mart carrying this measure and flattening the column as a date
    dimension is what exposes it, and is what makes the wrong number reachable
    in the first place. Where no mart does, nothing can be summed across
    anything yet and there is no false claim to catch.
    """

    if metric.agg not in _ACCUMULATING:
        return []

    determinants = {d.column for d in grain_of(entity.name, entity.key).determinants}
    temporal = tuple(
        column.name
        for column in entity.columns  # sorted by name on EntityIR
        if column.name in determinants and isinstance(column.type, DateType | TimestampType)
    )

    exposed = tuple(
        column
        for column in temporal
        for mart in draft.marts
        if metric.name in mart.measures
        and any(dimension.column == column for dimension in mart.dimensions)
    )

    if not exposed:
        return []

    over = exposed[0]
    msg = (
        f"metric {metric.name!r} declares additivity: additive, but its grain "
        f"{entity.name!r} is one row per {', '.join(entity.key)} — {over!r} is part of "
        "that key, so each row is a point-in-time snapshot and summing across "
        f"{over!r} adds the same value once per period (S-0053/D-1). Fix: additivity: "
        f"semi_additive with semi_additive: {{over: {over}, rule: last|first|avg|min|max}}, "
        f"which stays additive across {', '.join(k for k in entity.key if k != over) or 'the other determinants'}"
    )

    return [FalseAdditivityClaim(msg, source_path=path)]


# ....................... #


#: The one aggregation a ``distinct_count`` claim is true of.
_DISTINCT: Final = "count_distinct"


def _check_distinct_count(metric: MetricIR, path: str) -> list[GuardrailError]:
    """``additivity: distinct_count`` is ``count_distinct`` over the counted
    identity, and nothing else (S-0053/additivity-algebra).

    The word exists so no rollup ever re-aggregates the stored count; a metric
    carrying it over ``sum`` would be additive in fact and non-additive in
    name — the composed path would refuse a rollup it could have answered, and
    the resolved IR would disagree with the artifact it produced, which is the
    second-spelling risk S-0053/D-5 names. ``expr`` is the identity being counted, so
    a metric without one has nothing to be distinct over — and the emitters
    refuse a measure with no expression anyway; saying it here names the
    class rather than the target.
    """

    if metric.agg == _DISTINCT and metric.expr is not None:
        return []

    if metric.agg != _DISTINCT:
        what = f"agg: {metric.agg}" if metric.agg is not None else "no agg:"
        fix = (
            "agg: count_distinct over the column that identifies what is counted, or "
            "the additivity the aggregation is actually true of"
        )
    else:
        what = "no expr:"
        fix = "expr: <the column that identifies what is counted>"

    msg = (
        f"metric {metric.name!r} declares additivity: distinct_count with {what} — a "
        "distinct count is count_distinct over the identity it counts, and the word "
        "exists so the stored count is never rolled up (S-0053/additivity-algebra). Fix: "
        f"{fix}"
    )

    return [FalseAdditivityClaim(msg, source_path=path)]


# ....................... #


def _check_additive(metric: MetricIR, draft: ProjectIR, path: str) -> list[GuardrailError]:
    """``additivity: additive`` is a claim; these are the two shapes of it that
    are false and decidable without a planner (S-0053/D-1, S-0053/D-2)."""

    violations = _check_average(metric, path)

    entity = next((e for e in draft.entities if e.name == metric.grain), None)
    if entity is not None:
        violations.extend(_check_snapshot(metric, entity, draft, path))

    return violations


# ....................... #


def check_additivity(draft: ProjectIR) -> list[GuardrailError]:
    """Every additivity violation across the draft's metrics."""
    violations: list[GuardrailError] = []

    for metric in draft.metrics:
        path = f"metrics: metrics.{metric.name}"
        if metric.additivity is Additivity.NON_ADDITIVE:
            violations.extend(_check_non_additive(metric, draft, path))
        elif metric.additivity is Additivity.RATIO:
            # Only the not-stored half. The other half of `_check_non_additive`
            # asks whether anything additive exists to recompute the metric
            # from, and for a ratio the shape guard has already answered it:
            # `additivity: ratio` without a `ratio:` block is refused there
            # (S-0053/D-2), so operands are guaranteed by the time this runs.
            violations.extend(_check_not_stored(metric, draft, path))
        elif metric.additivity is Additivity.SEMI_ADDITIVE:
            violations.extend(_check_semi_additive(metric, path))
        elif metric.additivity is Additivity.ADDITIVE:
            violations.extend(_check_additive(metric, draft, path))
        elif metric.additivity is Additivity.DISTINCT_COUNT:
            violations.extend(_check_distinct_count(metric, path))
        else:  # pragma: no cover — `RESOLVABLE` is what keeps this unreachable
            # S-0053/D-1 closed the enum at six while resolution mints five;
            # SNAPSHOT is declared as `semi_additive` and has no word of its
            # own (logs/T-0028.md). Raising rather than falling through is the
            # whole point (logs/T-0019.md, D-105): a silent `else` would hand
            # a SNAPSHOT metric the additive checks, which are written for a
            # different meaning, and nothing would say so.
            msg = (
                f"metric {metric.name!r} resolved to additivity "
                f"{metric.additivity.value!r}, which no project can declare — "
                "bloomery.ir.RESOLVABLE names the five that can, and the guard that "
                "asserts it should have failed before this did (S-0053/D-1)"
            )
            raise InvariantViolated(msg)

    return violations
