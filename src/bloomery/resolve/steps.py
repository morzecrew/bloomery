"""Step lowering: manifest × wiring → :class:`StepIR` (S-0034/runtime-pinning).

This is where the platform's declaration and the authored spec's wiring meet,
and where every compile-time refusal about a step is decided. It lives in
``resolve`` rather than in ``bloomery.steps`` for a layering reason worth
stating: ``bloomery.steps`` sits *below* the IR so that
:mod:`bloomery.steps.contract` can be imported by generated code without
dragging the compile pipeline behind it, and a module that builds
:class:`StepIR` cannot sit below the IR it builds.

**Refusals are batched** (S-0023/D-2): every step is validated, then the
whole crop is raised as one aggregate. An author fixing a wiring should see
all of it in one round-trip, not discover the next problem on the next run.

They are :class:`StepError` leaves rather than :class:`GuardrailError` ones,
and that is not an oversight. A guardrail says *the model is wrong* — an
arithmetic, grain or additivity claim about specs that all parsed. These say
the step *reference* does not resolve, or that the step itself is disqualified
from a pipeline that must be able to restate. Different question, different
stage, different aggregate.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, cast

import sqlglot
from sqlglot import exp

from bloomery.errors import BloomeryError, StepDeterminismError, StepError, UnknownStep
from bloomery.ir import (
    ColumnIR,
    Determinism,
    EntityIR,
    Lineage,
    Materialization,
    OnFail,
    QualityRuleIR,
    SCDKind,
    SourceColumnIR,
    SourceIR,
    StepColumnIR,
    StepIR,
    StepKind,
    StepOutputIR,
    StepParameterIR,
    canon,
    step_sort_key,
)
from bloomery.resolve.refs import carried_fields, relationship_column_errors, step_written
from bloomery.spec.common import (
    MAX_SQL_DEPTH,
    RESERVED_MEMBER_REASONS,
    SQLGLOT_PARSE_FAILURES,
    reads_back,
    sql_depth,
)
from bloomery.spec.project import produced_fields
from bloomery.steps import EMPTY_REGISTRY
from bloomery.transforms.registry import neutral_type
from bloomery.typing import assignable, parse_type

if TYPE_CHECKING:
    from sqlglot.expressions.core import Expression

    from bloomery.spec.project import Project
    from bloomery.spec.steps import StepWiring
    from bloomery.steps import StepManifest, StepParameter, StepRegistry

# ----------------------- #

__all__ = [
    "lower_steps",
    "output_canonicals",
    "step_entities",
]


def _path(wiring: StepWiring) -> str:
    return f"steps: steps.{wiring.use}"


# ....................... #


def _check_determinism(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """§5.5, D5 — both arms.

    ``nondeterministic`` is refused outright: a step that reads a clock, the
    network or unseeded randomness makes a backfill disagree with the original
    run, which destroys the ability to restate. That is the capability the
    whole architecture is organized around, so this refusal is load-bearing
    rather than cautious.

    ``seeded`` without a seed is the same failure wearing a different hat —
    the step *can* be deterministic and this wiring has not made it so. A seed
    on a ``pure`` step is refused too: it is either a lie about the step or a
    misunderstanding of the tier, and silently ignoring the value would leave
    an author believing something is pinned that is not.
    """
    errors: list[BloomeryError] = []

    if manifest.determinism == "nondeterministic":
        msg = (
            f"step {wiring.use!r} declares determinism: nondeterministic (S-0034/determinism-tiers). "
            "A backfill of a nondeterministic step disagrees with the original run, which "
            "destroys restatement — the capability this architecture exists to provide. "
            "Fix: make the step deterministic and declare pure, or seed it and declare "
            "seeded"
        )
        errors.append(StepDeterminismError(msg, source_path=_path(wiring)))
    elif manifest.determinism == "seeded" and wiring.seed is None:
        msg = (
            f"step {wiring.use!r} declares determinism: seeded but the wiring sets no "
            "seed, so two runs may disagree and a backfill cannot be trusted "
            "(S-0034/determinism-tiers). Fix: add seed: <int>"
        )
        errors.append(StepDeterminismError(msg, source_path=_path(wiring)))
    elif manifest.determinism == "pure" and wiring.seed is not None:
        msg = (
            f"step {wiring.use!r} sets a seed, but the step declares determinism: pure — "
            "a pure step reads no randomness, so nothing would consume it. Fix: drop the "
            "seed, or have the step declare seeded if it does draw from a generator"
        )
        errors.append(StepDeterminismError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _check_bindings(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """Inputs and outputs must name what the manifest declares, and every
    declared output must be bound.

    An unbound output is refused rather than defaulted: each output gets its
    own generated wrapper model (D16), so an unbound one is a relation nobody
    named and nothing would write to — the compiler would have to invent a
    name, which is exactly the guessing this project refuses.
    """
    errors: list[BloomeryError] = []

    for label, bound, declared in (
        ("input", set(wiring.inputs), set(manifest.inputs)),
        ("output", set(wiring.outputs), set(manifest.outputs)),
    ):
        unknown = sorted(bound - declared)
        if unknown:
            msg = (
                f"step {wiring.use!r} binds {label}(s) {', '.join(unknown)}, which the "
                f"manifest does not declare; declared {label}s: "
                f"{', '.join(sorted(declared)) or '(none)'}"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    unbound = sorted(set(manifest.outputs) - set(wiring.outputs))

    if unbound:
        msg = (
            f"step {wiring.use!r} leaves output(s) {', '.join(unbound)} unbound; every "
            "declared output becomes its own model (S-0034/D-16), so each needs a "
            "relation to write to. Fix: bind them under outputs:"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    required = {name for name, declared in manifest.inputs.items() if not declared.optional}
    missing_inputs = sorted(required - set(wiring.inputs))

    if missing_inputs:
        msg = (
            f"step {wiring.use!r} does not bind input(s) {', '.join(missing_inputs)} the "
            "manifest declares; the step reads them, so there is nothing to read from. "
            "Only an input the manifest declares optional may be left out (S-0034/D-61)"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _check_parameters(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """Parameters must be declared, within their declared bounds (§5.2), and
    one of their declared values where the manifest lists them (D-60).

    This is the enforcement half of "parameterize, never fork" (§5.7): bounds
    are only a contract if setting a value outside them is an error, and a
    parameter checked at compile is one that cannot surprise somebody's Python
    halfway through a run.
    """
    errors: list[BloomeryError] = []
    unknown = sorted(set(wiring.parameters) - set(manifest.parameters))

    if unknown:
        msg = (
            f"step {wiring.use!r} sets parameter(s) {', '.join(unknown)} the manifest does "
            f"not declare; declared: {', '.join(sorted(manifest.parameters)) or '(none)'}"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    for name in sorted(set(wiring.parameters) & set(manifest.parameters)):
        spec, value = manifest.parameters[name], wiring.parameters[name]
        if (unlisted := unlisted_value(wiring.use, name, spec, value)) is not None:
            errors.append(StepError(unlisted, source_path=_path(wiring)))
        if spec.min is None and spec.max is None:
            continue
        try:
            numeric = Decimal(str(value))
            # Inside the guard on purpose: Decimal("NaN") *constructs* fine and
            # raises on comparison, so a guard around construction alone let
            # InvalidOperation escape compile_project — a non-BloomeryError
            # crossing the boundary, which S-0019's contract forbids.
            out_of_range = (spec.min is not None and numeric < spec.min) or (
                spec.max is not None and numeric > spec.max
            )
        except InvalidOperation:
            msg = (
                f"step {wiring.use!r} sets parameter {name!r} to {value!r}, which is not "
                f"numeric, but the manifest bounds it (min {spec.min}, max {spec.max})"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))
            continue
        if out_of_range:
            msg = (
                f"step {wiring.use!r} sets parameter {name!r} to {value}, outside the "
                f"declared bounds (min {spec.min}, max {spec.max})"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def unlisted_value(use: str, name: str, spec: StepParameter, value: object) -> str | None:
    """The refusal of a value its parameter's ``values`` do not list, or
    ``None`` (D-60).

    One message for every place a value is set: a step wiring, and a macro's
    call site in a field mapping or a repair recipe. The value is compared as
    the text the IR records.
    """
    text = str(value)

    if spec.values is None or text in spec.values:
        return None

    return (
        f"step {use!r} sets parameter {name!r} to {text!r}, which is not one of "
        f"{', '.join(spec.values)}, the values the manifest declares"
    )


# ....................... #


def _claims(wiring: StepWiring) -> list[tuple[str, str]]:
    """What a step would write, for the collision check to see even when the
    step itself failed validation — otherwise the author fixes one error,
    re-runs, and only then learns two steps claim one relation."""

    return [
        (relation.rsplit(".", 1)[-1], f"{wiring.ref}@{wiring.version}.{name}")
        for name, relation in sorted(wiring.outputs.items())
    ]


# ....................... #


def _check_parameter_types(
    wiring: StepWiring, manifest: StepManifest, resolved: dict[str, str]
) -> list[BloomeryError]:
    """Every resolved value must parse as its declared type.

    The emitter rebuilds a real ``int``/``Decimal``/``date`` from this text
    (§5.8), so a value that will not parse used to surface as a bare
    ``ValueError`` out of ``int()`` — a non-``BloomeryError`` crossing the
    compile boundary, which S-0019 forbids — or, for the temporal and
    decimal constructors, as an exception at *model import* in somebody's
    warehouse. Checked here, where it is a spec error with the step's name on
    it. Manifest **defaults** are checked too: they resolve into the IR
    exactly like an authored value and were the path that crashed.
    """
    errors: list[BloomeryError] = []

    for name in sorted(resolved):
        declared = manifest.parameters[name].type.split("(", 1)[0].strip()
        value = resolved[name]
        problem: str | None = None
        if declared == "int":
            try:
                int(value)
            except ValueError:
                problem = "an integer"
        elif declared == "decimal":
            try:
                if not Decimal(value).is_finite():
                    problem = "a finite decimal"
            except InvalidOperation:
                problem = "a decimal"
        elif declared == "date":
            # `date`, not `datetime`: the emitter renders
            # `_blm_date.fromisoformat(...)`, which rejects a time component.
            # Checking with the wider constructor let `2024-01-01T10:00:00`
            # pass compile and fail at model import — the failure this whole
            # function exists to move to compile time (D34).
            try:
                date.fromisoformat(value)
            except ValueError:
                problem = "an ISO date"
        elif declared == "timestamp":
            try:
                datetime.fromisoformat(value)
            except ValueError:
                problem = "an ISO timestamp"
        if problem is not None:
            msg = (
                f"step {wiring.use!r} resolves parameter {name!r} to {value!r}, which is "
                f"not {problem} as the manifest declares (S-0034/step-manifest). The generated "
                "wrapper builds the real value from this text, so an unparseable one "
                "fails at model import rather than here"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _resolved_parameters(wiring: StepWiring, manifest: StepManifest) -> tuple[StepParameterIR, ...]:
    """Every parameter the step will run with — the wiring's values over the
    manifest's defaults — sorted by name.

    Defaults are *resolved* rather than left implicit because the IR is what
    the fingerprint covers (D15): a step whose behaviour depends on a default
    must restate when that default changes, and it can only do that if the
    value is recorded. Values are stringified so the canonical encoding never
    meets a float (S-0020/D-5); the declared type travels beside each one so
    the generated wrapper can rebuild the real value (§5.8).
    """

    return tuple(
        StepParameterIR(name=name, value=value, type=manifest.parameters[name].type)
        for name, value in sorted(_resolved_values(wiring, manifest).items())
    )


# ....................... #


def _resolved_values(wiring: StepWiring, manifest: StepManifest) -> dict[str, str]:
    """The wiring's values over the manifest's defaults, as text. Only the
    parameters the manifest declares — an undeclared one is
    :func:`_check_parameters`' refusal, and including it here would make this
    function crash on the lookup before that refusal could be reported."""
    resolved: dict[str, str] = {
        name: str(spec.default)
        for name, spec in manifest.parameters.items()
        if spec.default is not None
    }
    resolved.update(
        {
            name: str(value)
            for name, value in wiring.parameters.items()
            if name in manifest.parameters
        }
    )

    return resolved


# ....................... #


def _outputs(wiring: StepWiring, manifest: StepManifest) -> tuple[StepOutputIR, ...]:
    path = _path(wiring)
    outputs: list[StepOutputIR] = []

    for name in sorted(set(wiring.outputs) & set(manifest.outputs)):
        declared = manifest.outputs[name]
        outputs.append(
            StepOutputIR(
                name=name,
                relation=wiring.outputs[name],
                grain=declared.grain,
                key=declared.key,
                references=tuple(sorted(declared.references.items())),
                columns=tuple(
                    StepColumnIR(
                        name=column,
                        type=parse_type(produces.type, source_path=path),
                        required=produces.required,
                        label=produces.label,
                    )
                    for column, produces in sorted(declared.produces.items())
                ),
            )
        )

    return tuple(outputs)


# ....................... #


def _emitted_name(relation: str) -> str:
    """The bare relation an output actually emits to.

    Compared instead of the authored binding because the naming policy owns
    the namespace: ``a.customer`` and ``b.customer`` are different strings and
    the *same* emitted model. Comparing the bindings let both through and
    produced two files at one path, the last of which won.
    """

    return relation.rsplit(".", 1)[-1]


# ....................... #


def _check_duplicate_relations(
    steps: tuple[StepIR, ...],
    entity_names: frozenset[str],
    also_claimed: tuple[tuple[str, str], ...] = (),
) -> list[BloomeryError]:
    """Two writers for one emitted relation is a compile error (§5.8, D8 —
    settling Document 5 §11.5 explicitly rather than assuming it away).

    Refused rather than merged or ordered: each output is its own model, so
    two claims on one relation is two models at one path, and whichever ran
    last would silently win. Caught three ways — between two steps, within one
    step's ``outputs:`` block, and against an **entity** of the same name,
    which collides just as hard and was the case nothing checked at all.
    """
    seen: dict[str, str] = {name: f"entity {name!r}" for name in entity_names}
    errors: list[BloomeryError] = []
    claims: list[tuple[str, str]] = [
        (_emitted_name(output.relation), f"{step.ref}@{step.version}.{output.name}")
        for step in steps
        for output in step.outputs
    ]
    claims.extend(also_claimed)

    for emitted, claimant in sorted(claims):
        if emitted in seen and seen[emitted] != f"step output {claimant}":
            msg = (
                f"relation {emitted!r} is written by two things: {seen[emitted]} and "
                f"step output {claimant} (S-0034/emission-and-the-dag, S-0034/D-8). Each becomes its own "
                "model, so one relation with two writers is two models at one path "
                "and the last run wins. Fix: bind one of them to a different relation"
            )
            errors.append(StepError(msg, source_path=f"steps: steps.{claimant}"))
            continue
        seen[emitted] = f"step output {claimant}"

    return errors


# ....................... #


#: The way out of ``quarantine``, by whether the tier has a SELECT to project
#: into. ``flag`` is a real remedy on a ``sql_model`` and is refused by the very
#: next branch on every other kind, so offering it unconditionally sent a Tier 3
#: author from one error straight to the next one — a remedy an author follows
#: has to compile.
_ROUTED_REMEDY = {
    True: "use on_fail: fail or on_fail: flag",
    False: "use on_fail: fail, express the step at Tier 2 and use on_fail: flag",
}


# ....................... #


def _check_scope(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """Refuse what M13 does not implement, rather than accepting it silently.

    Two gaps, both of which used to compile clean and produce nothing:

    **Tier 1.** A ``sql_macro`` writes no relation — its body is spliced into
    the consuming SELECT — so a wiring that binds it an output relation is
    describing something that cannot happen, and used to compile clean and
    emit nothing at all. The refusal is permanent, not a placeholder: a macro
    is referenced from the *mapping* that uses it, as a field's ``step:``/
    ``from:`` pair or as a chain link (S-0034/D-50, S-0034/D-51), and both of those
    surfaces ship (``spec.mapping.MacroFieldMapping``,
    ``spec.mapping.TransformStep.step``).

    **Quality rules on outputs.** §5.2 permits them and §1 makes them the
    reason S-0033 and 0017 ship as a pair. What is refusable is narrower
    than "any disposition but ``fail``" (S-0059/onfail-flag-on-a-tier-2-output):

    - ``fail`` lowers on both SQL-writing tiers, as a blocking audit over the
      finished relation. It needs no SELECT.
    - ``flag`` lowers on a ``sql_model`` only, where the model's SELECT is the
      step body and the ``_quality_flags`` projection wraps it. A
      ``python_model`` writes its rows in Python and has no SELECT to project
      into, so it stays refused — naming the tier, not the disposition.
    - ``quarantine`` is refused on **both** tiers, permanently rather than
      pending. The reject table is keyed on the three ingestion-metadata
      columns a bronze extract carries and a step output has none; and
      ``QuarantineIR.retention`` is mandatory wherever a quarantine
      disposition exists, with nowhere in a ``steps:`` wiring to declare it.
    - ``repair`` never reaches here — ``ExpressionRule`` is the only rule shape
      a wiring can carry and a row rule is not ``repairable``.
    """
    errors: list[BloomeryError] = []

    if manifest.kind == "sql_macro":
        msg = (
            f"step {wiring.use!r} is a sql_macro, which is not wired here: Tier 1 splices "
            "into the consuming model's query (S-0034/the-four-tier-ladder), so it writes no relation "
            "and has no output to bind. A macro is referenced from the mapping that uses "
            "it, as a field's step:/from: pair (D50) — which is also what lets one macro "
            "serve several call sites with different arguments"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    quarantined = sorted(rule.name for rule in wiring.quality if rule.on_fail == "quarantine")
    sql = manifest.kind == "sql_model"

    if quarantined:
        msg = (
            f"step {wiring.use!r} declares quality rule(s) {', '.join(quarantined)} on its "
            "outputs with on_fail: quarantine, which no step tier can lower (S-0059/D-10). "
            "Two things are missing, not one: the <output>__reject table is keyed on the "
            "ingestion metadata a bronze extract carries (_load_id, _ingested_at, "
            "_source_row_id) and a step wrote these rows itself, so there is none; and "
            "quarantine.retention is mandatory wherever the disposition appears, with no "
            f"quarantine: block in a steps: wiring to declare it. Fix: {_ROUTED_REMEDY[sql]}, "
            "or route the rows in a downstream mapped entity"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    flagged = sorted(rule.name for rule in wiring.quality if rule.on_fail == "flag")

    if flagged and manifest.kind == "python_model":
        msg = (
            f"step {wiring.use!r} declares quality rule(s) {', '.join(flagged)} on its "
            "outputs with on_fail: flag, which a python_model cannot carry (S-0059/D-9). "
            "flag compiles into the model's SELECT as the _quality_flags projection, and a "
            "Tier 3 wrapper writes its rows in Python — there is no SELECT to project into. "
            "A sql_model is a SELECT and does carry it. Fix: use on_fail: fail, express the "
            "step at Tier 2, or move the rule to a downstream mapped entity"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _relation_columns(project: Project, registry: StepRegistry) -> dict[str, dict[str, str]]:
    """The columns of every relation a step input can bind, with their declared
    types, by the bare name the naming policy reads (S-0034/D-57): a declared
    entity's fields, and a step output's ``produces``. A relation the project
    does not declare is absent — a silver table kept outside bloomery is legal,
    and its columns are nobody's to know here.

    A mapped entity's are the ones its silver model carries
    (:func:`~bloomery.resolve.refs.carried_fields`, #404): a step reading a
    field left out would compile and fail at run time.
    """

    produced = produced_fields(project)
    columns: dict[str, dict[str, str]] = {}

    for name, entity in project.entity_model.entities.items():
        carried = (
            carried_fields(name, entity, produced[name]) if name in produced else entity.fields
        )
        columns[name] = {
            field_name: field.type
            for field_name, field in entity.fields.items()
            if field_name in carried
        }

    for wiring in project.steps.steps if project.steps is not None else ():
        try:
            manifest = registry.resolve(wiring.ref, wiring.version, source_path=_path(wiring))
        except UnknownStep:
            continue  # refused where the step itself is lowered

        for name, relation in wiring.outputs.items():
            output = manifest.outputs.get(name)

            if output is not None:
                columns[_emitted_name(relation)] = {
                    column: produced.type for column, produced in output.produces.items()
                }

    return columns


# ....................... #


def _check_input_columns(
    wiring: StepWiring, manifest: StepManifest, relations: dict[str, dict[str, str]]
) -> list[BloomeryError]:
    """Every column a step input ``requires`` is on the relation the wiring
    binds, where the project knows that relation (S-0034/D-57).

    ``requires`` is a lower bound: more columns pass, and a missing one is the
    step reading a column that is not there, which the engine would find at
    run time and this finds at compile. A reserved name is not checked: the
    generated and ingestion columns a silver relation carries depend on its
    quality configuration, which the lowering decides.

    An optional input's ``columns`` are what it requires, and their types too
    (S-0034/D-61): the body is one text for the bound relation and for the
    empty one, so each bound column has to be assignable to the declared type
    the empty relation is cast to.
    """
    errors: list[BloomeryError] = []

    for name, bound in sorted(wiring.inputs.items()):
        declared = manifest.inputs.get(name)
        columns = relations.get(_emitted_name(bound))

        if declared is None or columns is None:
            continue  # an undeclared input is `_check_bindings`'s; an unknown relation passes

        errors.extend(_check_input_types(wiring, name, bound, declared.columns, columns))
        required = set(declared.requires) | set(declared.columns)
        missing = sorted(required - columns.keys() - set(RESERVED_MEMBER_REASONS))

        if missing:
            msg = (
                f"step {wiring.use!r} input {name!r} requires {', '.join(missing)}, which "
                f"{bound!r} does not carry; its columns: {', '.join(sorted(columns)) or '(none)'}. "
                "Fix: bind a relation that carries them, or declare them on it; a required "
                "entity field is carried only where a mapping produces it"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _check_input_types(
    wiring: StepWiring,
    name: str,
    bound: str,
    declared: dict[str, str],
    columns: dict[str, str],
) -> list[BloomeryError]:
    """Each column an optional input declares, against the type the bound
    relation gives it, where it has the column at all."""
    errors: list[BloomeryError] = []
    where = _path(wiring)

    for column, text in sorted(declared.items()):
        actual = columns.get(column)
        if actual is None:
            continue  # missing, which the caller reports
        bound_type, declared_type = (parse_type(t, source_path=where) for t in (actual, text))
        if not assignable(bound_type, declared_type):
            msg = (
                f"step {wiring.use!r} input {name!r} declares column {column} as {text}, but "
                f"column {column} is {actual} on {bound!r}. The body reads the bound relation "
                "and the empty one an unbound input reads as alike, so the column has to "
                f"take the declared type (S-0034/D-61). Fix: bind a relation whose {column} "
                f"is {text}, or widen the declared type"
            )
            errors.append(StepError(msg, source_path=where))

    return errors


# ....................... #


def _check_relationship_columns(
    project: Project, relations: dict[str, dict[str, str]]
) -> list[BloomeryError]:
    """A relationship naming a step output has its ``via`` columns checked
    here, on both sides (S-0034/D-59).

    The reference stage checks the name and leaves the columns, because only
    the manifest says what an output produces: :func:`_check_canonical`'s
    split, for the same reason. One whose step is unknown or unbound is
    skipped, since the step itself is refused for that.
    """
    written = step_written(project)

    return [
        error
        for index, rel in enumerate(project.entity_model.relationships)
        if {rel.from_, rel.to} & written and {rel.from_, rel.to} <= relations.keys()
        for error in relationship_column_errors(index, rel, relations)
    ]


# ....................... #


def _check_reserved_columns(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """No output may produce a column whose name the spec layer reserves.

    A step manifest lives in the platform repo and is validated by
    :class:`~bloomery.steps.StepManifest`, which never saw
    :data:`~bloomery.spec.RESERVED_MEMBER_NAMES` — so a mapped entity could not
    declare a field called ``_quality_flags`` and a step output could.

    The break it caused is concrete rather than hypothetical. The flag lowering
    projects every declared column of the output and then aliases its own
    ``_quality_flags`` beside them (S-0059/onfail-flag-on-a-tier-2-output), so such an output emitted a
    model carrying the column twice, with an ambiguous reference at the level
    above: a model that compiles, matches its golden, and fails on the engine.

    **Every reserved name, on every tier, whether or not a rule is declared.**
    The trap is the one ``_source`` is reserved unconditionally to avoid
    (S-0041/D-18): a step column called ``_quality_ok`` is legal right up
    until someone adds the rule that generates it, and the author who adds the
    rule is not the author who has to move the column. Reusing the spec layer's
    own tuple rather than listing the three the lowering happens to project
    today is the same choice for the same reason — a second list is a list that
    stops agreeing.
    """
    errors: list[BloomeryError] = []

    for name, output in sorted(manifest.outputs.items()):
        clashing = sorted(set(RESERVED_MEMBER_REASONS).intersection(output.produces))
        if not clashing:
            continue
        # Each name's own reason, read from the spec layer rather than
        # summarised: they differ, and one sentence covering all nine would be
        # false of most of them. `_quality_flags` is generated on a silver
        # relation; `metric_time` is generated nowhere and is reserved because
        # the planner owns the word.
        reasons = "; ".join(
            f"{spelling} ({RESERVED_MEMBER_REASONS[spelling]})" for spelling in clashing
        )
        msg = (
            f"step {wiring.use!r} output {name!r} produces {reasons} — reserved names, on "
            "every surface that names a column. A step output is one such surface: it "
            "becomes an entity, and an entity may not declare these either. Fix: rename "
            "the column in the step's manifest and body"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _check_canonical(wiring: StepWiring, manifest: StepManifest) -> list[BloomeryError]:
    """Each ``canonical:`` link names a column the bound output actually
    produces (D49).

    The output name is the spec layer's business and already checked there;
    the *column* is not, because only the manifest says what an output
    produces and the spec layer has never seen one. A link naming a column
    that does not exist would draw a DAG edge from a field nothing writes, so
    a metric would read as reachable and its mart would then fail to build —
    the kind of late failure this stage exists to pull forward.
    """
    errors: list[BloomeryError] = []

    for output, links in sorted(wiring.canonical.items()):
        declared = manifest.outputs.get(output)
        if declared is None:  # pragma: no cover — _check_bindings refuses this first
            continue
        missing = sorted(set(links) - set(declared.produces))
        if missing:
            msg = (
                f"step {wiring.use!r} links canonical field(s) to column(s) "
                f"{', '.join(missing)} of output {output!r}, which it does not produce; "
                f"produced: {', '.join(sorted(declared.produces))}"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _check_body(
    wiring: StepWiring, manifest: StepManifest, body: str | None
) -> list[BloomeryError]:
    """A Tier 2 step needs a body in the registry.

    Without one the emitter rendered a MODEL with an empty SELECT — a
    syntactically fine artifact that no engine can run. D19's whole point is
    that a bad body is a compile error naming the step, not something an
    engine discovers later, and a *missing* body is the same statement.
    """

    if manifest.kind in {"sql_macro", "sql_model"} and body is None:
        msg = (
            f"step {wiring.use!r} is a {manifest.kind} but the registry carries no body "
            "for it (S-0034/purity-the-registry-is-a-compile-input). bloomery parses Tier 1 and Tier 2 bodies at compile; "
            "with none there it would emit a model with no query at all. Fix: add the "
            "body to the registry's macro_bodies/sql_bodies"
        )
        return [StepError(msg, source_path=_path(wiring))]

    return []


# ....................... #


def _check_placeholders(
    wiring: StepWiring,
    manifest: StepManifest,
    node: Expression,
    resolved: dict[str, str],
) -> list[BloomeryError]:
    """A Tier 2 body's ``:name`` placeholders and its *resolved* parameters
    name exactly the same set (§10, settled).

    Resolved, not declared: a manifest parameter with no default that the
    wiring never sets is declared and has no value, so checking against
    ``manifest.parameters`` let it through to emit as an unsubstituted
    ``$p`` — the same hole this check exists to close, one path over.

    Both directions are refusals, and each closes a silent hole:

    - a placeholder nothing declares emitted **unsubstituted**, so the engine
      met an unknown macro variable — the author wrote a parameter, got no
      parameter, and got no error;
    - a declared parameter the body never mentions changes the step's
      fingerprint and no SQL, so bumping it restates the outputs and
      reproduces byte-identical data. That is the same "believing something is
      pinned that is not" D18(c) refused for a seed on a ``pure`` step.

    Tier 1 is deliberately excluded: a ``sql_macro``'s placeholders are the
    *columns* its call site supplies, which is why :func:`macro_expression`
    ignores an unused argument rather than refusing it.
    """

    if manifest.kind != "sql_model":
        return []

    used = {
        placeholder.this
        for placeholder in node.find_all(exp.Placeholder)
        if isinstance(placeholder.this, str)
    }
    declared = set(manifest.parameters)
    available = set(resolved)
    errors: list[BloomeryError] = []

    # Split so the message names the actual fault: a typo in the body, versus
    # a parameter that is declared but was never given a value.
    if undeclared := sorted(used - declared):
        msg = (
            f"step {wiring.use!r} has a body referencing :{', :'.join(undeclared)}, which "
            f"the manifest does not declare as a parameter (declared: "
            f"{', '.join(sorted(declared)) or 'none'}). An unsubstituted placeholder "
            "reaches the engine as an unknown variable"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    if unresolved := sorted((used & declared) - available):
        msg = (
            f"step {wiring.use!r} has a body referencing :{', :'.join(unresolved)}, which "
            "the manifest declares with no value: it has no default and the wiring does "
            "not set it, so the placeholder would be emitted unsubstituted. Fix: set it "
            "in the step's parameters:, or give the manifest a default"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    variants = sorted(
        name
        for name in used & available
        if manifest.parameters[name].type.split("(", 1)[0].strip() == "variant"
    )

    if variants:
        msg = (
            f"step {wiring.use!r} substitutes parameter(s) {', '.join(variants)} of type "
            "variant into its body, which bloomery cannot spell portably: DuckDB, "
            "Postgres and Trino do not write a semi-structured literal the same way, and "
            "emitting one of the three would compile everywhere and compare correctly in "
            "one. Fix: pass the value as a string/int/decimal parameter and cast in the "
            "body, or keep the structure in a relation the body joins"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    if unused := sorted(available - used):
        msg = (
            f"step {wiring.use!r} resolves parameter(s) {', '.join(unused)} that its body "
            "never uses (S-0034/emission-and-the-dag). The value is part of the step's identity, so "
            "changing it would restate the outputs and recompute the same rows. Fix: "
            f"reference :{unused[0]} in the body, or drop it from the manifest"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    return errors


# ....................... #


def _fold(identifier: exp.Identifier) -> str:
    """An identifier as SQL compares it: a quoted one exactly, an unquoted one
    folded."""
    return identifier.name if identifier.quoted else identifier.name.lower()


def _ctes_in_scope(node: Expression) -> set[str]:
    """The CTE names ``node`` can see, folded: each CTE of an enclosing query's
    ``WITH``, and inside a CTE's own definition only those before it, unless
    the ``WITH`` is recursive. A CTE in a nested query is not in scope outside
    it."""
    visible: set[str] = set()
    child: object = node  # compared by identity alone
    parent = node.parent

    while parent is not None:
        if isinstance(parent, exp.With):
            ctes = parent.expressions
            # Its `search` clause sees every CTE, as the query after it does.
            index = next((i for i, cte in enumerate(ctes) if cte is child), len(ctes))
            seen = ctes if parent.args.get("recursive") else ctes[:index]
        elif isinstance(with_ := parent.args.get("with_"), exp.With) and child is not with_:
            seen = with_.expressions
        else:
            seen = []
        visible |= {_fold(cte.args["alias"].this) for cte in seen}
        child, parent = parent, parent.parent

    return visible


# ....................... #


def _read_optional_inputs(
    wiring: StepWiring, manifest: StepManifest, tree: Expression
) -> tuple[Expression, list[BloomeryError]]:
    """A Tier 2 body with each table naming an optional input by the input's
    name replaced by what it reads (S-0034/D-61): the relation the wiring binds,
    or, unbound, an empty relation of the declared columns.

    By its name, because nothing else marks a table as the input once no
    wiring binds it: a required input is found by the relation it is bound to,
    and an unbound one has none. A bare name that a CTE in scope defines is the
    CTE (:func:`_ctes_in_scope`). The read keeps its alias, or takes the
    input's name as one, so a column qualified by either still resolves.

    A body that never reads the input by name is refused, bound or not, so a
    body that works only while bound is found by the project that binds it. So
    is a read whose alias renames the columns by position: the bound relation's
    columns are in its own order and the empty relation's in the declared one.

    The empty relation is cast to the declared types, which the dialect spells
    at emit, and it has a ``FROM`` so the ``WHERE`` is legal on an engine that
    refuses one without.
    """
    optional = {name: declared for name, declared in manifest.inputs.items() if declared.optional}

    if not optional:
        return tree, []

    def named(node: exp.Table) -> str | None:
        """The optional input a bare table names, if it names one. An unquoted
        name folds, as SQL folds it."""
        identifier = node.this
        if node.db or node.catalog or not isinstance(identifier, exp.Identifier):
            return None
        spelled = _fold(identifier)
        if spelled in _ctes_in_scope(node):
            return None
        return next(
            (
                name
                for name in sorted(optional)
                if (name if identifier.quoted else name.lower()) == spelled
            ),
            None,
        )

    reads = [(name, node) for node in tree.find_all(exp.Table) if (name := named(node)) is not None]
    errors: list[BloomeryError] = []

    if unread := sorted(set(optional) - {name for name, _node in reads}):
        msg = (
            f"step {wiring.use!r} declares input(s) {', '.join(unread)} optional, but its body "
            f"never reads a table named {', '.join(unread)}. An optional input is read where "
            "the body names it, and unbound it reads as an empty relation there, so a body "
            "naming the relation a wiring binds instead would read a table that may not "
            f"exist (S-0034/D-61). Fix: read it as FROM {unread[0]}"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    if renamed := sorted(
        {name for name, node in reads if node.args.get("alias") and node.args["alias"].columns}
    ):
        msg = (
            f"step {wiring.use!r} renames the columns of optional input {', '.join(renamed)} by "
            "position, in its alias's column list. The bound relation's columns are in its own "
            "order and the empty relation's in the declared one, so the list would rename "
            "different columns bound and unbound (S-0034/D-61). Fix: alias the columns in the "
            "select list instead"
        )
        errors.append(StepError(msg, source_path=_path(wiring)))

    # The read becomes the binding's own spelling, which emit routes through the
    # naming policy unless it is a bare name one of the body's CTEs defines
    # (`emit.steps._with_bound_inputs`): such a read would take the CTE's rows.
    ctes = {cte.alias.lower() for cte in tree.find_all(exp.CTE)}
    for name in sorted(optional):
        bound = wiring.inputs.get(name)
        if bound is not None and "." not in bound and bound.lower() in ctes:
            msg = (
                f"step {wiring.use!r} binds optional input {name} to {bound}, which the body "
                "also defines as a CTE. The read is replaced by the bare name the wiring "
                "binds, and a bare name a CTE defines is the CTE, so it would read the CTE's "
                f"rows (S-0034/D-61). Fix: bind the input to a qualified relation, such as "
                f"silver.{bound}, or rename the CTE"
            )
            errors.append(StepError(msg, source_path=_path(wiring)))

    if errors:
        return tree, errors

    def replaced(node: Expression) -> Expression:
        name = named(node) if isinstance(node, exp.Table) else None
        if name is None:
            return node
        alias = node.args["alias"].copy() if node.alias else exp.TableAlias(this=node.this.copy())
        bound = wiring.inputs.get(name)
        if bound is not None:
            relation = exp.to_table(bound)
            relation.set("alias", alias)
            return relation
        where = _path(wiring)
        empty = exp.select(
            *(
                exp.alias_(
                    exp.cast(exp.null(), neutral_type(parse_type(text, source_path=where))), column
                )
                for column, text in sorted(optional[name].columns.items())
            )
        )
        return exp.Subquery(
            this=exp.select("*").from_(empty.subquery("_blm_empty")).where(exp.false()),
            alias=alias,
        )

    return tree.transform(replaced), []


# ....................... #


def _parse_body(wiring: StepWiring, body: str) -> tuple[object | None, list[BloomeryError]]:
    """A Tier 1/2 body, parsed at compile (§5.8).

    Parsing is the whole of what bloomery does with step SQL — text in, AST
    out, never execution — and doing it here rather than at emit means an
    unparseable body is a compile error naming the step, not a broken artifact
    discovered by an engine. It is also what makes a ``sql_macro`` splice
    possible at all: an expression has to be an AST before it can be
    substituted into a SELECT.
    """

    try:
        parsed = sqlglot.parse_one(body)
    # The base class, not `ParseError`: `TokenError` is its *sibling* under
    # `SqlglotError`, so an unterminated string (`SELECT 'abc`) bypassed a
    # `ParseError`-only handler and crossed the compile boundary as a
    # non-`BloomeryError` — which S-0019 forbids.
    #
    # `RecursionError` beside it, because SQLGlot recurses on nesting depth and
    # a deep body exhausts the stack instead of raising a SQLGlot class at all.
    # This door has no upstream validator to lean on: a registry body is
    # assembled in Python and never passes `SqlText`, so unlike an authored
    # `expr:` there is nowhere else the guard could live. A depth limit raising
    # a class of its own would say what `StepError` already says here — the
    # body does not parse — so the catch widens instead (S-0008/D-7). Safe: the
    # frames have unwound by the time the handler runs, and the only call
    # inside the `try` is the parse itself.
    except SQLGLOT_PARSE_FAILURES as exc:
        msg = (
            f"step {wiring.use!r} has a body that does not parse as SQL: {exc}. Bloomery "
            "parses Tier 1 and Tier 2 bodies at compile (S-0034/emission-and-the-dag), so this is a "
            "registry error rather than something an engine discovers later"
        )
        return None, [StepError(msg, source_path=_path(wiring))]

    # The cap `SqlText` holds authored expressions to, through the same measure
    # (S-0088/D-3): a body parsed here is parsed again at emit, deeper in the
    # stack, so a body that only just parses here overflows there.
    depth = sql_depth(parsed)
    if depth > MAX_SQL_DEPTH:
        msg = (
            f"step {wiring.use!r} has a body that nests {depth} levels deep, past the "
            f"{MAX_SQL_DEPTH} authored SQL may nest. Every later stage parses it again, "
            "deeper in the stack"
        )
        return None, [StepError(msg, source_path=_path(wiring))]

    # The IR holds the body as the text SQLGlot writes for it, and emit parses
    # that text, not this one. They can differ: `OVER (w) OVER (...)` is written
    # without the parentheses and no longer parses (S-0102/D-1, #438).
    if not reads_back(parsed):
        msg = (
            f"step {wiring.use!r} has a body SQLGlot parses but writes back as text it "
            f"cannot parse: {parsed.sql()!s:.120}. Bloomery parses that text again at emit, "
            "so the body is refused here rather than crashing the compile"
        )
        return None, [StepError(msg, source_path=_path(wiring))]

    return parsed, []


# ....................... #


def step_entities(
    steps: tuple[StepIR, ...], project: Project | None = None
) -> tuple[EntityIR, ...]:
    """One :class:`EntityIR` per step output (S-0034/emission-and-the-dag).

    This is what §5.8 means by "step outputs are entities in the DAG:
    downstream mappings, marts, and metrics reference them like any silver
    entity". Without it a step's outputs existed only inside ``StepIR``, so a
    mart over one was refused with "no mapping lowers it" and §5.4's promise
    that downstream models typecheck against ``produces`` was not true.

    Three fields have no natural value and are chosen rather than derived, so
    they are stated here instead of being discovered later:

    - ``source`` is mandatory on an entity and a step has no bronze relation.
      It names the relation the step itself writes — the honest reading, since
      that *is* where the rows come from as far as anything downstream can
      tell.
    - ``materialization`` is ``FULL`` and ``scd`` is ``TYPE1``, matching what
      the generated wrapper already declares (``kind="FULL"``). Deriving
      something else would put the IR and the artifact into disagreement.
    - ``produced_by`` marks it so the emitter's entity loop skips it; the
      wrapper owns emission.
    - each column's ``expr`` is the column referring to itself. A step column
      has no lowering — the wrapper wrote it — and an identity is what a
      downstream model selecting from the relation would emit anyway.

    ``quality`` carries the wiring's ``on_fail: fail`` rules, routed by
    ``applies_to`` (D39). They live on the *entity* rather than on a new
    ``StepOutputIR`` field for a reason worth stating: ``EntityIR.quality``
    already exists, so nothing about the IR's shape changes and no fingerprint
    moves for a project that declares no rule — where a new IR field would
    move every fingerprint in the corpus, the type-driven encoder covering
    field names and count rather than values (S-0020).

    ``quarantine`` stays refused in :func:`_check_scope` on both tiers, and
    ``flag`` on ``python_model`` alone: the routing ``WHERE`` needs a reject
    table this entity has no key for, and the ``_quality_flags`` projection
    needs a SELECT, which a Tier 3 wrapper writing rows in Python does not
    have. A ``sql_model`` **is** a SELECT, so its ``flag`` rules lower
    (S-0059/onfail-flag-on-a-tier-2-output) — through this same ``quality`` tuple, which is why nothing
    here changes to carry them.
    """
    rules = _output_rules(project)
    links = output_canonicals(project)
    entities: list[EntityIR] = []

    for step in steps:
        for output in step.outputs:
            entities.append(
                EntityIR(
                    name=output.relation.rsplit(".", 1)[-1],
                    grain=output.grain,
                    key=output.key,
                    scd=SCDKind.TYPE1,
                    materialization=Materialization.FULL,
                    partition_by=(),
                    columns=tuple(
                        ColumnIR(
                            name=column.name,
                            type=column.type,
                            canonical=links.get((step.ref, step.version, output.name), {}).get(
                                column.name
                            ),
                            unit=None,
                            tax_basis=None,
                            renamed_from=None,
                            required=column.required,
                            label=column.label,
                        )
                        for column in output.columns
                    ),
                    # One source, and always exactly one (S-0041/D-21): a step
                    # output is not a mapping, so there is nothing for a union
                    # to order it by, and mixing it with a mapped source is
                    # refused rather than left to fail downstream.
                    sources=(
                        SourceIR(
                            relation=output.relation,
                            # A step column has no lowering: the wrapper wrote
                            # it. The expression is the column referring to
                            # itself, which is exactly what a downstream model
                            # selecting from this relation would emit — an
                            # honest identity rather than a fabricated
                            # derivation. It lives here with every other
                            # per-source projection (S-0041/D-26).
                            columns=tuple(
                                SourceColumnIR(
                                    name=column.name, expr=canon(exp.column(column.name))
                                )
                                for column in sorted(output.columns, key=lambda c: c.name)
                            ),
                        ),
                    ),
                    quality=rules.get((step.ref, step.version, output.name), ()),
                    produced_by=f"{step.ref}@{step.version}",
                )
            )

    return tuple(sorted(entities, key=lambda entity: entity.name))


# ....................... #


def output_canonicals(
    project: Project | None,
) -> dict[tuple[str, int, str], dict[str, str]]:
    """Authored ``canonical:`` links, keyed by ``(ref, version, output)``.

    Shared by :func:`step_entities` and the DAG builder on purpose: the IR's
    ``ColumnIR.canonical`` and the graph's ``canonical`` edge are two readings
    of one declaration, and deriving them separately is how they drift — a
    column claiming a link the graph never drew reads as reachable and then
    has no derivation path.
    """

    if project is None or project.steps is None:
        return {}

    return {
        (wiring.ref, wiring.version, output): dict(links)
        for wiring in project.steps.steps
        for output, links in wiring.canonical.items()
    }


# ....................... #


def _output_rules(
    project: Project | None,
) -> dict[tuple[str, int, str], tuple[QualityRuleIR, ...]]:
    """Authored ``on_fail: fail`` rules, keyed by ``(ref, version, output)``.

    ``applies_to`` is what makes this addressable: an entity's ``quality:`` has
    one relation to mean, a step has several, so a rule names the output it
    judges (§5.2). Rules of one output are sorted by name so the entity's
    ``quality`` tuple is canonical whatever order they were authored in.
    """

    if project is None or project.steps is None:
        return {}

    rules: dict[tuple[str, int, str], list[QualityRuleIR]] = {}

    for wiring in project.steps.steps:
        for rule in wiring.quality:
            output = wiring.applies_to.get(rule.name)
            if output is None:  # pragma: no cover — the spec model requires it
                continue
            rules.setdefault((wiring.ref, wiring.version, output), []).append(
                QualityRuleIR(
                    name=rule.name,
                    kind="expression",
                    column=None,
                    on_fail=OnFail(rule.on_fail),
                    params=(("expr", rule.expr),),
                )
            )

    return {key: tuple(sorted(value, key=lambda rule: rule.name)) for key, value in rules.items()}


# ....................... #


def lower_steps(project: Project, registry: StepRegistry = EMPTY_REGISTRY) -> tuple[StepIR, ...]:
    """Every wired step as a :class:`StepIR`, sorted by ``(ref, version)``.

    Raises a batched :class:`~bloomery.errors.StepError` if any step fails to
    resolve or is disqualified; returns ``()`` for a project that wires none,
    which is every project that has never heard of steps.
    """

    if project.steps is None or not project.steps.steps:
        return ()

    errors: list[BloomeryError] = []
    steps: list[StepIR] = []
    claimed: list[tuple[str, str]] = []
    relations = _relation_columns(project, registry)

    for wiring in project.steps.steps:
        try:
            manifest = registry.resolve(wiring.ref, wiring.version, source_path=_path(wiring))
        except UnknownStep as exc:
            errors.append(exc)
            continue
        body = registry.macro_body(wiring.ref, wiring.version) or registry.sql_body(
            wiring.ref, wiring.version
        )
        step_errors = [
            *_check_scope(wiring, manifest),
            *_check_determinism(wiring, manifest),
            *_check_bindings(wiring, manifest),
            *_check_input_columns(wiring, manifest, relations),
            *_check_parameters(wiring, manifest),
            *_check_body(wiring, manifest, body),
            *_check_canonical(wiring, manifest),
            *_check_reserved_columns(wiring, manifest),
        ]
        resolved = _resolved_values(wiring, manifest)
        step_errors.extend(_check_parameter_types(wiring, manifest, resolved))
        errors.extend(step_errors)
        if step_errors:
            # Its relations still enter the collision check below: skipping a
            # failing step there meant an author fixed a determinism error,
            # re-ran, and only then learned two steps claim one relation —
            # the second round-trip this module exists to prevent.
            claimed.extend(_claims(wiring))
            continue
        parsed = None
        if body is not None:
            node, body_errors = _parse_body(wiring, body)
            errors.extend(body_errors)
            if body_errors:
                claimed.extend(_claims(wiring))
                continue
            tree = cast("Expression", node)
            placeholder_errors = _check_placeholders(wiring, manifest, tree, resolved)
            errors.extend(placeholder_errors)
            if placeholder_errors:
                claimed.extend(_claims(wiring))
                continue
            tree, read_errors = _read_optional_inputs(wiring, manifest, tree)
            errors.extend(read_errors)
            if read_errors:
                claimed.extend(_claims(wiring))
                continue
            parsed = canon(tree)
        steps.append(
            StepIR(
                ref=manifest.ref,
                version=manifest.version,
                kind=StepKind(manifest.kind),
                determinism=Determinism(manifest.determinism),
                runtime_lock=manifest.runtime_lock,
                lineage=Lineage(manifest.lineage),
                outputs=_outputs(wiring, manifest),
                inputs=tuple(sorted(wiring.inputs.items())),
                parameters=_resolved_parameters(wiring, manifest),
                seed=wiring.seed,
                entrypoint=manifest.entrypoint,
                body=parsed,
            )
        )

    ordered = tuple(sorted(steps, key=step_sort_key))
    errors.extend(
        _check_duplicate_relations(
            ordered, frozenset(project.entity_model.entities), tuple(claimed)
        )
    )
    errors.extend(_check_relationship_columns(project, relations))

    if errors:
        batched = tuple(sorted(errors, key=lambda e: (e.source_path or "", str(e))))
        if len(batched) == 1:
            raise batched[0]
        raise StepError.from_collected(batched)

    return ordered
