"""The total ``BloomeryError`` hierarchy (S-0019/error-hierarchy).

Every failure the package can raise derives from :class:`BloomeryError` and
carries a human message plus an optional ``source_path`` — a dotted/bracketed
address into the authored spec document (S-0019/source-paths). All leaf classes are
declared here, in one module importable without pulling in any pipeline stage,
so callers can write a single ``except BloomeryError`` (S-0019/D-3).

Batched stages (parse — S-0019/D-6; resolution — S-0022/D-7; guardrails —
S-0023/D-2) collect their individual failures and raise one aggregate error
listing every path: authors fix a spec in one round-trip, not one error at a
time. The aggregation surface is :attr:`BloomeryError.collected` plus the
:meth:`BloomeryError.from_collected` constructor.

**Fix suggestions** (S-0037/fix-suggestions-on-refusals, S-0037/D-7). Five refusals carry a structured next
action beside the prose, because a human reads a message and a proposal loop
reads a *structure*. Each field exposes a value bloomery already computed on
its way to writing the message, and until now threw away there —
:attr:`UnknownMember.did_you_mean`, :attr:`UnreachableAtGrain.covering_marts`,
:attr:`GrainViolation.offending_measures`,
:attr:`UnknownStep.available_versions`,
:attr:`UnsupportedFilter.nearest_supported`. Every one is always present and
carries a default (``()`` or ``None``): absence has one representation per
surface, and "the attribute is missing" is not it. An empty suggestion is a
*fact* — genuinely nothing covers the request — never a search that was
skipped, and nothing is discoverable only through a suggestion (D8): the
primary contract stays the message and, for :class:`UnsupportedFilter`, the
``reason`` code.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, Self

if TYPE_CHECKING:
    from collections.abc import Iterable

# ----------------------- #

__all__ = [
    "BloomeryError",
    "BloomeryDeprecationWarning",
    "warn_deprecated",
    "MartCoverage",
    "MeasureRef",
    "SpecParseError",
    "UnknownTransformError",
    "TypeCheckError",
    "TransformRegistrationError",
    "ResolutionError",
    "CircularDerivation",
    "MissingReference",
    "UntypedRecipeOperand",
    "GuardrailError",
    "InvariantViolated",
    "UnitMismatch",
    "TaxBasisMismatch",
    "CurrencyMismatch",
    "GrainMismatch",
    "AdditivityViolation",
    "AssertLoweringError",
    "AudienceWidened",
    "GrainViolation",
    "guaranteed",
    "FanoutRisk",
    "HistoricalFanout",
    "InvalidMetricShape",
    "MetricFilterInvalid",
    "NonAdditiveWithoutComponents",
    "FalseAdditivityClaim",
    "MartMissingTimeDimension",
    "DanglingExport",
    "ImportCollision",
    "ImportCycle",
    "NamelessImporter",
    "DanglingExposure",
    "InsufficientEvidence",
    "ReservedEntityName",
    "QuarantineRetentionMissing",
    "DedupeTieBreakMissing",
    "DedupeDispositionConflict",
    "IngestionMetadataMissing",
    "RedactionConflict",
    "SecretPublished",
    "StepError",
    "UnexportedImport",
    "UnknownStep",
    "UnknownUpstream",
    "RatioOperandsDisagree",
    "UndeclaredRatioRows",
    "UndeclaredZone",
    "UnprovableRollup",
    "StepDeterminismError",
    "StepContractViolation",
    "PlanError",
    "ContractViolation",
    "RenameTargetMissing",
    "EmitError",
    "UnsupportedByTarget",
    "ArtifactImportError",
    "PlannerError",
    "UnknownMember",
    "UnreachableAtGrain",
    "AmbiguousDimension",
    "InvalidRequest",
    "FilterTypeMismatch",
    "UnsupportedFilter",
    "UnsupportedSetRelation",
    "UnsupportedHierarchy",
    "UnsupportedTextOperator",
    "FilterTooComplex",
    "UnsupportedNegation",
    "InvalidLiteral",
    "UnsupportedSortNulls",
    "UnsupportedPagination",
    "UnsupportedFieldCompare",
    "UnsupportedQuantifier",
]


# ....................... #
# Suggestion payloads — S-0037/fix-suggestions-on-refusals, S-0037/D-11.
#
# Typed values rather than encoded strings. A ``tuple[str, ...]`` could name
# the marts but not say which metric each covers at which grain, which is the
# entire content of the conflict; encoding the triple into
# ``"orders_daily:revenue:day"`` would put a parse step and an undocumented
# format between bloomery and its caller — exactly the machine-readability
# these fields exist to add, so shipping it inside the fix would be
# self-defeating.
#
# They live here, in the bottom layer, because that is where the errors that
# carry them live: nothing under ``src/bloomery/`` may import upward. S-0037
# §5.4's table typed both grains as ``TimeGrain``, which cannot be right for
# either — ``TimeGrain`` is the planner's *time bucket* vocabulary
# (``day``/``month``/…), while a mart's and a metric's grain is an **entity**
# name (``order_item``). The field is the entity grain, spelled as the IR
# spells it.


@dataclass(frozen=True, slots=True)
class MartCoverage:
    """One mart's offer of one metric, at the entity grain it serves it at.

    Carried by :attr:`UnreachableAtGrain.covering_marts`. ``mart`` is the
    logical mart name — the spec-level identity a caller acts on, the same one
    :attr:`bloomery.QueryPlan.mart` reports — not the rendered gold relation
    the message quotes.
    """

    mart: str
    metric: str
    grain: str


# ....................... #


@dataclass(frozen=True, slots=True)
class MeasureRef:
    """A mart measure and its own entity grain.

    Carried by :attr:`GrainViolation.offending_measures`: the measure whose
    grain is at odds with the mart's, so a caller can act on the pair without
    parsing the sentence that describes it.
    """

    measure: str
    grain: str


# ....................... #


class BloomeryError(Exception):
    """Base of every error bloomery raises (S-0019/error-hierarchy).

    Carries the human message (``str(exc)``), the ``source_path`` into the
    authored document that caused the failure (always set by the parse stage,
    best-effort elsewhere), and — for the batched stages — the ``collected``
    tuple of individual failures this aggregate reports.
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
    ) -> None:
        super().__init__(message)
        self.source_path = source_path
        self.collected = collected

    # ....................... #

    @classmethod
    def from_collected(cls, errors: tuple[BloomeryError, ...]) -> Self:
        """Build one aggregate error whose message lists every collected path.

        Used by the batched stages (S-0019/D-6): the individual failures stay
        machine-readable on :attr:`collected`; the message enumerates each one
        in collection order (callers pre-sort where determinism demands it).
        """
        lines = [f"{len(errors)} error(s):"]

        for err in errors:
            prefix = f"{err.source_path}: " if err.source_path else ""
            lines.append(f"  - {prefix}{err}")

        return cls("\n".join(lines), collected=errors)


# ....................... #
# Parse stage — S-0019


# ....................... #


class InvariantViolated(BloomeryError):
    """A guarantee an earlier stage was supposed to have established did not
    hold (S-0020/D-11).

    Never an authored spec's fault. Every lookup that raises this is total
    *because a guardrail already refused the case that would break it*, so
    reaching here means the guardrail and the lookup have drifted apart — and
    the message names which guardrail was relied on, because that is the thing
    a reader needs and the traceback cannot supply.
    """


# ....................... #


def guaranteed[T](candidates: Iterable[T], *, expected: str, by: str) -> T:
    """The first candidate, or :class:`InvariantViolated` naming its guarantor.

    ``next(x for x in xs if …)`` over a set an earlier stage validated is the
    idiom this replaces. It is correct and it fails terribly: a bare
    ``StopIteration`` carries no message, no source path and no hint about
    which stage was supposed to prevent it — one escaped from a coverage check
    on an unmapped entity and read as a crash rather than as a missing
    refusal.

    Writing the guarantor at each call site is the point. The invariant was
    real and held everywhere but one, and what it never had was a place to be
    stated where drift would be visible.
    """

    for candidate in candidates:
        return candidate

    msg = (
        f"expected {expected}, which {by} is supposed to guarantee — reaching here means "
        "that check and this lookup disagree. This is a bug in bloomery, not in the spec"
    )
    raise InvariantViolated(msg)


# ....................... #


class SpecParseError(BloomeryError):
    """Raised by the parse stage (loaders, S-0019): YAML failures, duplicate
    keys, shape/unknown-key validation failures — batched per document (D6)."""


# ....................... #
# Typing and transforms — S-0021


# ....................... #


class UnknownTransformError(BloomeryError):
    """Raised by the typecheck stage (S-0021) when a transform chain names a
    transform absent from the registry; the message names the closest match."""


# ....................... #


class TypeCheckError(BloomeryError):
    """Raised by the type layer (S-0021): unparsable type strings and
    transform chains whose terminal type is not assignable to the declared."""


# ....................... #


class TransformRegistrationError(BloomeryError):
    """Raised by ``register_transform`` (S-0021) when a transform spec is
    invalid or collides with an already-registered name."""


# ....................... #
# Resolution — S-0022


# ....................... #


class ResolutionError(BloomeryError):
    """Raised by the resolution stage (S-0022): cross-spec reference and
    recipe failures over the dependency DAG — batched per stage (D7)."""


# ....................... #


class CircularDerivation(ResolutionError):
    """Raised by the resolution stage (S-0022/D-4) on any cycle in the
    dependency DAG; the message names the full cycle path."""


# ....................... #


class MissingReference(ResolutionError):
    """Raised by the resolution stage (S-0022/D-7) when a spec references a
    nonexistent entity, field, canonical field, template, or relationship end."""


# ....................... #


class UntypedRecipeOperand(ResolutionError):
    """Raised by the resolution stage (S-0091/D-3) when a recipe's ``expr:``
    applies ``+``, ``-``, ``*`` or ``/`` to an operand typed neither by the
    recipe's ``types:`` nor by a canonical field of the same name. The message
    names the recipe, the operand, and the ``types:`` entry that fixes it."""


# ....................... #
# Guardrails — S-0023 (mart-level leaves: S-0027; MetricFlow: S-0030)


# ....................... #


class GuardrailError(BloomeryError):
    """Raised by the guardrail stage (S-0023): the aggregate whose
    ``collected`` violations are sorted by ``(source_path, type name)``."""


# ....................... #


class UnitMismatch(GuardrailError):
    """Guardrail stage (S-0023/metadata-provenance-unit-tax-basis-currency): operands of ``+``/``-`` with differing
    *declared* ``unit`` metadata (currency + count is the bug)."""


# ....................... #


class TaxBasisMismatch(GuardrailError):
    """Guardrail stage (S-0023/metadata-provenance-unit-tax-basis-currency, worked example §5.7): ``net`` and
    ``gross`` — or an unknown basis alongside a monetary operand — meeting in
    additive arithmetic (unknown poisons, D3)."""


# ....................... #


class CurrencyMismatch(GuardrailError):
    """Guardrail stage (S-0023/metadata-provenance-unit-tax-basis-currency): two operands with distinct declared
    ISO-4217 currency codes.

    Unconditional, and no token waives it. A ``convert`` marker in the chain
    used to satisfy the rule and no longer does (S-0040/D-5): it bought a
    compile-time pass that asserted nothing about the value.

    What ``convert`` offers since S-0040/phase-2-currency-as-a-declared-relation is an *answer* rather than an
    escape — it converts an operand into a column the catalog declares in the
    target currency, and two operands in one currency were never a violation.
    The rule did not move; the remediation the message names does, depending on
    whether the catalog declares an ``fx_rates:`` relation to convert against.
    """


# ....................... #


class GrainMismatch(GuardrailError):
    """Guardrail stage (S-0023/grain-the-fan-out-guard): expression combining columns of
    different grains without an explicit aggregation."""


# ....................... #


class AdditivityViolation(GuardrailError):
    """Guardrail stage (S-0023/additivity): an aggregation that contradicts the
    metric's declared additivity."""


# ....................... #


class FalseAdditivityClaim(GuardrailError):
    """Guardrail stage (S-0053/D-1, S-0053/D-2): a measure declared ``additive`` whose
    aggregation or origin grain says it is not.

    Distinct from :class:`AdditivityViolation`, which polices a metric against
    the additivity it *declared*. This one polices the declaration itself:
    ``additivity: additive`` is a claim, and until S-0053 nothing checked it,
    so the two shapes it names — an average re-averaged, and a snapshot summed
    across the axis its grain is taken along — compiled clean and answered
    wrongly. A plausible wrong number is the failure this compiler exists to
    refuse, so the claim is now checked rather than trusted.
    """


# ....................... #


class AssertLoweringError(GuardrailError):
    """Guardrail stage (S-0023/D-8): an ``assert:`` clause ill-typed against
    the field's logical type."""


# ....................... #


class GrainViolation(GuardrailError):
    """Guardrail stage, mart-level (S-0027/D-2): a mart measure whose grain
    does not strictly equal the mart grain.

    ``offending_measures`` names the measure and its own grain (S-0037
    §5.4). It is empty for the sibling violation this class also carries — a
    mart whose *declared* grain differs from its base entity — where no
    measure is at fault and the mart header is.
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        offending_measures: tuple[MeasureRef, ...] = (),
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.offending_measures = offending_measures


# ....................... #


class FanoutRisk(GuardrailError):
    """Guardrail stage, mart-level (S-0027/D-3): a mart ``via:`` flatten step
    over a ``one_to_many`` relationship."""


# ....................... #


class HistoricalFanout(GuardrailError):
    """Guardrail stage, mart-level (S-0040/D-1, S-0040/D-2): a mart that flattens — or
    is based on — an entity declared ``scd: type2``.

    Distinct from :class:`FanoutRisk` on purpose. That one reports a *declared
    cardinality* the author can go and correct; here the cardinality is
    typically right and the relation is the thing that holds more rows than it
    claims, one per version per key. Pointing one error at both would send the
    reader to a ``cardinality:`` that is already correct.
    """


# ....................... #


class NonAdditiveWithoutComponents(GuardrailError):
    """Guardrail stage (S-0023/additivity, S-0028/D-5): a non-additive metric
    with no ``derived:`` block to recompute it from. An ``expr:`` is not one:
    it aggregates mart columns, not the metrics it depends on (S-0053/D-14)."""


# ....................... #


class InvalidMetricShape(GuardrailError):
    """Guardrail stage (S-0050/D-5–S-0050/D-7): a metric whose declaration contradicts
    itself — ``derived:`` beside ``cumulative:``, ``agg:`` or ``expr:`` beside
    ``derived:`` or on a ratio (S-0053/D-13), a derived metric declared
    additive, a cumulative one with no measure to accumulate, or a derived
    expression referencing an alias its ``inputs:`` do not declare. A measure
    whose ``expr`` names a column a mart carrying it lacks (S-0050/D-16) is the
    same defect against the mart: an expression naming something not there.

    This is the narrower successor to the blanket ``cumulative:`` refusal that
    stood while nothing lowered it (S-0019/D-10). That refusal named reserved
    surface; these name a metric that cannot mean what it says.
    """


# ....................... #


class MetricFilterInvalid(GuardrailError):
    """Guardrail stage (S-0050/D-9): a metric ``filter:`` naming a dimension
    the carrying mart does not flatten, a date-role dimension (a metric pinned
    to one period is a constant), or a value that does not fit the column's
    declared type.

    Compile time rather than emit time: a filter is part of the *model*, and
    every fact needed to check it — the marts, their columns, the declared
    types — is in the draft IR. Left to the emitter it would surface as an
    invalid manifest naming MetricFlow's vocabulary rather than the spec's.
    """


# ....................... #


class MartMissingTimeDimension(GuardrailError):
    """Guardrail stage (S-0027/validation-compile-errors-batched-with-guardrails rule 6, S-0030 R1): a measure-carrying
    mart that declares no date role — or, for a semi-additive metric it lists,
    none over the column the metric's ``over:`` names (S-0023/D-13)."""


# ....................... #


class UnprovableRollup(GuardrailError):
    """Guardrail stage, rollup-level (S-0065/D-5, `LOCKED`): a declared rollup
    whose obligation R013 does not discharge.

    **Refused, never warned about.** A rollup is read *instead of* the detail
    table, so a wrong one does not error at run time — it answers, and it
    answers quickly, which is the plausible-but-wrong class this compiler
    exists to refuse. A warning here would leave the number in production with
    a line in a log nobody reads.

    Its own class rather than a bare :class:`GuardrailError` for the reason
    :class:`HistoricalFanout` is its own: the repair differs. A
    :class:`GrainViolation` sends an author to the mart's base; this sends them
    to the measure's aggregation class, or to the dimensions the rollup drops,
    and the message carries which.
    """


# ....................... #


class ReservedEntityName(GuardrailError):
    """Guardrail stage (S-0059/the-node-id-collision-refused-at-its-cause, S-0059/D-6, S-0059/D-7): an entity named after one of the
    lineage node-id prefixes. Every node id but an entity field's carries
    a kind prefix, so an entity named ``metric`` makes ``<entity>.<field>``
    indistinguishable from ``metric.<name>`` — and the ids are published."""


# ....................... #


class ImportCollision(GuardrailError):
    """Guardrail stage (S-0002 (§5.4)): a name this project declares is also a
    name it imports.

    Two things of one kind answering to one name, and every reference to that
    name afterwards is ambiguous — which is the refusal S-0002 (§2) names as
    composition's payoff. Today a domain project declaring its own `customer`
    beside the platform's is two entities that happen to share a spelling and
    nothing notices; the collision is only visible once a boundary exists to
    make the two meet.

    Refused rather than shadowed. A precedence rule — local wins, or imported
    wins — is a rule every reader has to know before they can read a
    reference, and whichever way it points, the other project's author cannot
    see it from their own file.
    """


class UndeclaredRatioRows(GuardrailError):
    """Guardrail stage (S-0077/the-refusal-is-the-product, S-0077 R019): a ratio whose denominator can be
    zero on a row, with nothing saying whether that row belongs in it.

    A shipment cancelled after the carrier charged for it contributes cost to
    the numerator and no parcels to the denominator, so sum-over-sum charges
    its cost to the parcels somebody else moved. Every check a ratio normally
    gets still passes: the operands are additive, each rolls up, nothing is
    null and the total denominator is not zero.

    **Two readings are legitimate and this refuses rather than choosing.**
    "Cost per parcel, over the parcels that exist" and "total carrier spend per
    parcel moved, overheads included" are both metrics somebody wants, and
    today they are spelled identically. Excluding the rows silently is the
    fastest fix and the wrong one: it drops cost somebody is accountable for
    and the report is silent about what it dropped.

    The message carries both fixes, in that order, because a refusal that names
    one of two legitimate readings pushes every author toward the same answer.
    """


class RatioOperandsDisagree(GuardrailError):
    """Guardrail stage (S-0077/operand-restrictions-must-agree-whether-or-not-zero-is-invol, S-0077 R019): a ratio whose operands are
    restricted to different row sets.

    Its own class rather than a second message on
    :class:`UndeclaredRatioRows`, for the reason R009's two refusal reasons are
    two: the repair differs. That one asks an author which rows the ratio is
    about; this one tells them the question has already been answered twice,
    differently, and the quotient is of two quantities about different things.

    Cheaper to check than the row question and sharper as a bug, and the two
    fail on different projects — corpus case 009 passes this leg with both
    operands unrestricted and fails the other.
    """


class UndeclaredZone(GuardrailError):
    """Guardrail stage (S-0076/r018-and-where-it-fires, S-0076 R018): a timestamp parsed from a wall
    clock nothing declares, whose absolute position is then read.

    ``parse_ts`` reads a wall clock and cannot know which clock; the type
    system then calls the result UTC. Where the value is only carried that
    costs nothing, and where its position decides an answer — a bucket
    boundary, a comparison against a literal instant, an as-of anchor — it is
    a wrong number with every check passing: an order placed at 21:30 in New
    York lands in the wrong month, and no row is null, duplicated or lost.

    Its own class rather than a reuse of the undeclared-currency refusal, whose
    shape it copies. That one refuses a *conversion*; this refuses a
    *consumption*, and the repair names ``zone_in:`` or ``to_utc`` rather than
    a currency — an author who is handed one message for both learns that the
    compiler has an opinion about denominations in general and not what to type.

    **What it does not check:** that the declared zone is the right one. A
    ``Europe/London`` on a New York feed shifts every row by five hours with
    full compiler blessing. The check is that the assertion exists and is
    well-formed, never that it is true.
    """


class DanglingExport(GuardrailError):
    """Guardrail stage (S-0002/D-1, `LOCKED`): an export naming an entity,
    mart or metric the project does not declare.

    An export list is the boundary another project reads through, so a name on
    it that resolves to nothing publishes nothing while looking published. The
    failure surfaces one project away and one compile later — downstream asks
    for the name, is told it is not exported, and the author of the *upstream*
    is the only person who can see that it is right there in the list. Refused
    where it is written, which is the only place both halves are visible.

    A **rollup** named under ``marts:`` gets its own message rather than "not
    declared": an author can disprove "not declared" by opening the marts
    document, and what is true is narrower — this list names marts.
    """


class UnexportedImport(GuardrailError):
    """Guardrail stage (S-0002/D-1, `LOCKED`): a project imports a name the
    upstream does not export.

    The boundary read from the other side. An export list is explicit
    precisely so that what is not on it is unavailable, and this is the
    refusal that makes the list mean something — without it, "exported" would
    be a label with no consequence.

    The message names the upstream's export list, because the fix is either a
    corrected name here or an added name there, and only the list tells an
    author which. That is the same reason the dangling-export guard prints
    what a project declares.
    """


class UnknownUpstream(GuardrailError):
    """Guardrail stage (S-0002/D-8): a project declares an import from an
    upstream the compile was not given.

    The shape :class:`UnknownStep` already has, one input over: a spec
    references something the caller supplies, the caller did not supply it,
    and there is no discovery path to fall back on — how the upstream artifact
    reaches the compile is the caller's (D8), so what was passed is the whole
    world. The message names the aliases that *were* supplied, since an empty
    set is a different repair from a misspelled one.

    ``supplied`` is that same list as data, sorted (S-0037/fix-suggestions-on-refusals).
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        supplied: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.supplied = supplied


class NamelessImporter(GuardrailError):
    """Guardrail stage (S-0002/D-4, `LOCKED`): a project that both imports and
    exports declares no export ``name``.

    The identity a cycle check needs. A fingerprint is not one — it moves the
    moment the project imports anything, so a project would never recognise
    itself in a chain by it — and an alias is the *downstream's* spelling, so
    it says nothing about who the upstream is. That leaves the export name,
    which is why a project in the middle of a chain must declare one.

    A project that exports without a name may still be imported: nothing above
    it has to recognise it. It may not import, because nothing below it ever
    could.
    """


class ImportCycle(GuardrailError):
    """Guardrail stage (S-0002/D-4, `LOCKED`): an upstream whose own chain of
    upstreams reaches back to this project.

    Refused, never resolved. Two projects that each name the other's export
    never compile — neither can be built first — and no order is invented for
    them, because what a cycle needs is an author's decision about which
    project owns the shared concept.

    One compile cannot form a cycle on its own: an upstream arrives already
    compiled. What forms one is a sequence of compiles, so the chain has to
    cross the boundary with the upstream — :attr:`~bloomery.ir.UpstreamIR.ancestry`
    is where it rides, and the message names it link by link.
    """


class DanglingExposure(GuardrailError):
    """Guardrail stage (S-0063/D-2, `LOCKED`): an exposure naming a metric or
    a mart the project does not declare.

    Refused rather than dropped, and that is the whole point of the check. An
    exposure exists to answer "who does this change reach", so one whose
    dependency resolves to nothing answers *nobody* — it does not fail, it
    reports clean, which is the failure mode this feature was added to remove.
    A dropped dependency would do the same thing more quietly.
    """


class InsufficientEvidence(GuardrailError):
    """Guardrail stage (S-0070/D-4, `LOCKED`): a consumer declaring
    ``requires_evidence: locked`` reads a measure resting on a fact nobody
    wrote down.

    Strictly above S-0005's floor (D2): every fact named here already
    *closes* its obligation, so the project is sound and would compile without
    the annotation. What the consumer asked is a different question — whether a
    human here wrote the premise, rather than whether the compiler reached it
    soundly — and this is the only place the two answers are allowed to differ.

    The message names four things, because a refusal that only says
    "insufficient evidence" is one a team works around by deleting the
    requirement: the consumer, the measure, the fact, and how the fact was
    obtained.
    """


# ....................... #
# Guardrails, data-quality leaves — S-0033/the-disposition-model (§5.9.) A guardrail says the
# *model* is wrong (compile time, decidable from the spec alone); a quality
# rule says the *data* is wrong (run time, a disposition per row). Everything
# this RFC can decide without data is therefore a ``GuardrailError``.


# ....................... #


class QuarantineRetentionMissing(GuardrailError):
    """Guardrail stage (S-0033/quarantine-one-reject-table-per-entity, S-0033/D-10): an entity with a ``quarantine``
    disposition and no ``quarantine.retention`` — reject tables hold raw
    payloads, so retention is required, never defaulted."""


# ....................... #


class DedupeTieBreakMissing(GuardrailError):
    """Guardrail stage (S-0033/spec-schema, S-0033/D-6): ``dedupe.keep: latest_by`` without
    ``tie_break`` — rows sharing a timestamp would make the winner arbitrary,
    and a nondeterministic model violates the core invariant (S-0020)."""


# ....................... #


class DedupeDispositionConflict(GuardrailError):
    """Guardrail stage (S-0033/fixed-pipeline-order-and-lowering, S-0033/D-6): a weaker declared ``coercible``
    disposition on a field named by ``dedupe.field``/``tie_break``, where the
    fixed pipeline order forces ``fail`` — an uncastable recency field leaves
    dedupe ordering undefined."""


# ....................... #


class IngestionMetadataMissing(GuardrailError):
    """Guardrail stage (S-0033/quarantine-one-reject-table-per-entity, S-0033/D-21): an entity using ``quarantine`` or
    ``dedupe`` whose bronze source lacks ``_load_id``/``_ingested_at``/
    ``_source_row_id``. Their NOT NULL/uniqueness properties are data facts no
    compiler can check — those become a generated blocking audit; *absence* is
    decidable from the spec, so it is this guardrail."""


# ....................... #


class RedactionConflict(GuardrailError):
    """Guardrail stage (S-0033/quarantine-one-reject-table-per-entity, S-0033/D-10): a ``quarantine.redact`` JSONPath
    intersecting a path the entity's mappings read (``from`` paths, recipe
    aliases included) — you cannot both require a field and destroy it at
    write time; the message names both sides."""


# ....................... #


class SecretPublished(GuardrailError):
    """Guardrail stage (S-0062/D-10): a column classified ``secret`` carried
    by a **published relation** — a mart or a rollup.

    A published relation is exactly the thing ``secret`` says this column is
    not part of, so the two authored statements cannot both hold. Refused
    unconditionally: it does not depend on redaction, on quarantine, or on
    anything being granted, because none of those change what a mart is."""


# ....................... #


class AudienceWidened(GuardrailError):
    """Guardrail stage (S-0062/D-11): a ``pii``/``secret`` column reaching a
    relation that admits a role the entity it came from does not.

    A set difference, not a superset test — disjoint grant sets are refused
    too, because a role that can read the mart and not the entity is the leak
    whether or not the mart also admits the entity's roles.

    The leak this exists for is the ordinary one — a customer table flattened
    into a wide mart, and the mart granted to everyone. Both sides must
    *declare* their grants for this to fire: an undeclared audience is unknown
    rather than wider, and it is an advisory instead (S-0004), because
    refusing the unknown case would refuse every project that manages its gold
    grants outside bloomery."""


# ....................... #
# Steps — S-0034. Two compile-time refusals and one raised only by
# generated code, at target runtime, which is why it is a sibling of the
# compile hierarchy rather than a GuardrailError: nothing in bloomery ever
# raises it, and nothing in bloomery ever catches it.


# ....................... #


class StepError(BloomeryError):
    """Raised for the referenced-implementation escape hatch (S-0034)."""


# ....................... #


class UnknownStep(StepError):
    """Compile stage (S-0034/purity-the-registry-is-a-compile-input, S-0034/D-3): a spec references a ``ref@version``
    the :class:`~bloomery.steps.StepRegistry` does not hold. The message names
    the versions that *are* available — there is no dynamic loading path to
    fall back on, by design, so the registry is the whole world.

    ``available_versions`` is that same list as data, ascending (S-0037
    §5.4). Empty means the registry holds no version of this ``ref`` at all,
    which is a different repair from pinning a different one.
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        available_versions: tuple[int, ...] = (),
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.available_versions = available_versions


# ....................... #


class StepDeterminismError(StepError):
    """Compile stage (S-0034/determinism-tiers, S-0034/D-5): a step declaring
    ``determinism: nondeterministic``, or a ``seeded`` step wired without a
    seed. A nondeterministic step makes a backfill disagree with the original
    run, which destroys restatement — the capability the architecture is
    organized around, so this is the load-bearing refusal, not caution."""


# ....................... #


class StepContractViolation(StepError):
    """**Run time**, raised only by generated wrapper code (S-0034/trust-the-declaration-verify-at-runtime,
    D4): the step's actual output contradicts its manifest — a missing or
    undeclared output, a column set that differs, an unassignable type, a null
    in a ``required`` column, or a duplicated grain key. Non-optional and
    non-configurable by construction: a claim that is checked is a commitment,
    a claim that is not is a comment."""


# ....................... #
# Plan — S-0024


# ....................... #


class PlanError(BloomeryError):
    """Raised by the plan stage (S-0024) when a spec diff cannot produce a
    safe migration plan."""


# ....................... #


class ContractViolation(PlanError):
    """Plan stage (S-0024/D-5): dropping or narrowing a field still
    referenced by a reachable metric — expand/contract enforced."""


# ....................... #


class RenameTargetMissing(PlanError):
    """Plan stage (S-0024/D-3): a ``renamed_from`` annotation whose old name
    is absent from the old IR (stale one-shot annotation)."""


# ....................... #
# Emit — S-0025


# ....................... #


class EmitError(BloomeryError):
    """Raised by the emit stage (S-0025) when the IR cannot be lowered to a
    target artifact."""


# ....................... #


class UnsupportedByTarget(EmitError):
    """Emit stage (S-0025/D-3): an IR construct the selected target or
    dialect cannot express — fail loud, never approximate."""


# ....................... #
# Planner — S-0028 (backend: S-0030). Deliberately NOT batched (0011 D9).


# ....................... #


class ArtifactImportError(BloomeryError):
    """Raised by :mod:`bloomery.imports` when an external semantic artifact
    cannot be read into bloomery relationships exactly (S-0075/the-mapping-field-by-field).

    ``ArtifactImportError`` rather than ``ImportError``, which is a builtin and
    means something else entirely to every reader and every ``except`` clause.

    **Every refusal here is a refusal to guess.** The mapping table names one
    condition per row and each of them is a place where the artifact is silent
    about something the bloomery fact requires — a ``foreign`` element nothing
    declares as unique, an ``expr`` that is absent, two models claiming one
    target. There is no weaker relationship to emit instead (S-0057/D-3), so
    the alternatives are the exact edge and none.
    """


# ....................... #


class PlannerError(BloomeryError):
    """Raised by the query planner (S-0028) on malformed or unanswerable
    requests; planner errors are not batched (D9)."""


# ....................... #


class UnknownMember(PlannerError):
    """Planner stage (S-0028/D-3): a request names a metric or dimension that
    does not exist.

    ``did_you_mean`` is the closest known name, or ``None`` when nothing is
    close enough (the message then lists what *is* known). The docstring has
    promised this field since S-0028 while the match was computed and
    rendered into prose; S-0037/fix-suggestions-on-refusals makes the sentence true.
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        did_you_mean: str | None = None,
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.did_you_mean = did_you_mean


# ....................... #


class UnreachableAtGrain(PlannerError):
    """Planner stage (S-0028/D-3): no single mart can answer the request at
    the requested grain — refuse, never join at plan time.

    ``covering_marts`` is the conflict as data (S-0037/fix-suggestions-on-refusals): one
    :class:`MartCoverage` per required measure, naming the mart that *does*
    serve it and the grain it serves it at. Empty means genuinely no mart
    lists the metric as a measure — a different repair (define a mart) from a
    split across grains (request them separately).

    ``refusal_reason`` is the stable code for the *dimension* case this class
    also covers (S-0054/phasing (a) S-0054/phasing (P-2)): a request naming a dimension another mart
    carries, which this mart does not. It answers the only question an author
    acts on differently —

    - ``"not_flattened"``: the rollup to that dimension's grain is **provable**,
      and the mart simply does not carry the column. One line of spec fixes it.
    - a :class:`~bloomery.semantic.RefusalReason` value: the rollup is not
      provable, and that member names which repair applies.
    - ``"unverified"``: a proof exists and does not close — it rests on a
      heuristic or an unverified import — so it authorizes nothing. Unreachable
      until S-0057's imported provenance lands; the repair is to verify the
      fact, not to edit a mart.
    - ``""``: not a dimension refusal at all — the measure-coverage cases
      above, whose shape is ``covering_marts``.

    The value and not the member, because this module is the bottom layer and
    the semantic vocabulary sits above it — ``RefusalReason`` is a ``StrEnum``,
    so ``RefusalReason(err.refusal_reason)`` round-trips for the second case.
    ``"not_flattened"`` is deliberately *not* a ``RefusalReason``: nothing was
    refused there, the rollup succeeded, and adding a member for it would put a
    planner's answer inside S-0017's vocabulary for rollup failures.
    """

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        covering_marts: tuple[MartCoverage, ...] = (),
        refusal_reason: str = "",
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.covering_marts = covering_marts
        self.refusal_reason = refusal_reason


# ....................... #


class AmbiguousDimension(PlannerError):
    """Planner stage (S-0028/D-6): an unqualified reference to a dimension
    with multiple roles; the message names the available roles."""


# ....................... #


class InvalidRequest(PlannerError):
    """Planner stage (S-0028/D-9): bad filter/order/limit shapes or raw SQL
    where a structured request member is required."""


# ....................... #


class FilterTypeMismatch(PlannerError):
    """Planner stage (S-0030/D-8): a filter value whose type contradicts the
    dimension's logical type — refused before any SQL is rendered."""


# ....................... #
# Query vocabulary — S-0032/the-closed-list-what-cannot-cross: the closed refusal list. Every leaf
# carries a stable ``reason`` code; the union of codes the three parse
# functions can raise is exported as ``bloomery.planner.KNOWN_UNSUPPORTED``.


# ....................... #


class UnsupportedFilter(PlannerError):
    """Planner stage (S-0032/the-closed-list-what-cannot-cross): a query-vocabulary construct bloomery
    deliberately refuses — a *reviewed* gap, never drift.

    Carries ``reason`` (the stable string code adapters key refusal handling
    on), the inherited ``source_path``, and — where the refusal happened
    after normalization — ``normalized``, the post-normalization form, so the
    error is actionable rather than merely correct.

    ``nearest_supported`` (S-0037/fix-suggestions-on-refusals) names the operator that would have
    worked, where one exists: ``$regex`` refuses with ``"like"``. It is the
    :class:`~bloomery.Op` *value*, not the member, because this module is the
    bottom layer and the planner's vocabulary sits at the top —
    :class:`~bloomery.Op` is a ``StrEnum``, so ``Op(err.nearest_supported)``
    round-trips and ``err.nearest_supported == Op.LIKE`` holds. ``None`` is
    the common case and is a fact rather than a gap: a set relation has no
    scalar counterpart at all, and ``$empty`` refuses *because* ``eq ""`` and
    ``is_null true`` are different questions — naming one of them here would
    fabricate the choice the refusal exists to make the author state.
    """

    reason: str = "unsupported_filter"

    # ....................... #

    def __init__(
        self,
        message: str,
        *,
        source_path: str | None = None,
        collected: tuple[BloomeryError, ...] = (),
        normalized: str | None = None,
        nearest_supported: str | None = None,
    ) -> None:
        super().__init__(message, source_path=source_path, collected=collected)
        self.normalized = normalized
        self.nearest_supported = nearest_supported


# ....................... #


class UnsupportedSetRelation(UnsupportedFilter):
    """S-0032/the-closed-list-what-cannot-cross: ``$superset``/``$subset``/``$disjoint``/``$overlaps`` —
    marts are flattened and scalar by construction; no array columns exist
    to relate."""

    reason = "unsupported_set_relation"


# ....................... #


class UnsupportedHierarchy(UnsupportedFilter):
    """S-0032/the-closed-list-what-cannot-cross: ``$descendant_of``/``$ancestor_of`` — backend-specific
    (``ltree``), capability-gated even upstream; model hierarchy as
    flattened level columns on the mart."""

    reason = "unsupported_hierarchy"


# ....................... #


class UnsupportedTextOperator(UnsupportedFilter):
    """S-0032/the-closed-list-what-cannot-cross: ``$regex`` (dialect-divergent, unbounded cost) and
    ``$empty`` (ambiguous across types) — express as ``like``/``ilike``,
    ``eq ""``, or ``is_null true`` explicitly."""

    reason = "unsupported_text_operator"


# ....................... #


class FilterTooComplex(UnsupportedFilter):
    """S-0032/normalize-before-refusing-planner-parse-py-new-public step 3: CNF expansion exceeded the clause cap — refused
    *during* distribution, before the expansion is ever materialized."""

    reason = "filter_too_complex"


# ....................... #


class UnsupportedNegation(UnsupportedFilter):
    """S-0032/normalize-before-refusing-planner-parse-py-new-public step 2: a negated leaf with no complement operator
    (e.g. ``$not $like``) — ``not_like`` is added only on demonstrated
    need."""

    reason = "unsupported_negation"


# ....................... #


class InvalidLiteral(UnsupportedFilter):
    """S-0032/D-5: a non-finite numeric operand (``NaN``/``Infinity``/
    ``-Infinity``, float or string form) or an invalid ``like`` pattern
    (unpaired trailing ``\\``, NUL) — fails open if permitted."""

    reason = "invalid_literal"


# ....................... #


class UnsupportedSortNulls(UnsupportedFilter):
    """S-0032/D-7: a ``nulls`` placement other than the canonical default
    (``first`` for asc, ``last`` for desc) — accepting-and-dropping would be
    worse than refusing."""

    reason = "unsupported_sort_nulls"


# ....................... #


class UnsupportedPagination(UnsupportedFilter):
    """S-0032/D-8: a non-zero ``offset`` or cursor pagination — paging
    aggregates belongs to the serving layer (materialize, then page)."""

    reason = "unsupported_pagination"


# ....................... #


class UnsupportedFieldCompare(UnsupportedFilter):
    """Adapter-owned (S-0032/the-closed-list-what-cannot-cross): ``$fields`` field-to-field compare.
    Declared here so adapters can raise it; **never raised by bloomery** and
    its code is not part of ``KNOWN_UNSUPPORTED`` — it belongs to the
    adapter's ``APP_UNSUPPORTED`` set."""

    reason = "unsupported_field_compare"


# ....................... #


class UnsupportedQuantifier(UnsupportedFilter):
    """Adapter-owned (S-0032/the-closed-list-what-cannot-cross): ``$any``/``$all``/``$none`` element
    quantifiers. Declared here so adapters can raise it; **never raised by
    bloomery** and its code is not part of ``KNOWN_UNSUPPORTED`` — it
    belongs to the adapter's ``APP_UNSUPPORTED`` set."""

    reason = "unsupported_quantifier"


# ....................... #
# Deprecation — S-0004/D-8. Not an error: the one use of Python's `warnings`
# module in `src/`, kept apart from the advisory channel (a compile-time
# finding, carried on `SpecEvidence`) and from log records (telemetry). The
# three channels do not blur, and this is the only one aimed at an
# interpreter-level filter.


class BloomeryDeprecationWarning(DeprecationWarning):
    """A bloomery spelling that still works and will not, with the release
    that removes it named in the message (S-0004/D-8).

    Its own category so ``filterwarnings`` can target bloomery precisely — a
    suite that wants bloomery's deprecations as errors while leaving its other
    dependencies' alone cannot express that against bare
    :class:`DeprecationWarning`.

    ``pages/docs/reference/stability.md`` is the policy this implements: a
    removal below 1.0 uses the changelog always, and this warning whenever the
    old spelling can survive one more minor release.
    """


#: Spellings already warned about in this process (S-0004/D-8). Module-level
#: and unsynchronized, deliberately — see :func:`warn_deprecated`.
_WARNED: Final[set[str]] = set()


def warn_deprecated(spelling: str, *, replacement: str, removed_in: str) -> None:
    """Emit :class:`BloomeryDeprecationWarning` for ``spelling``, best-effort
    once per process (S-0004/D-8).

    **Why an explicit guard rather than the warnings machinery's default
    filter.** That filter deduplicates on ``(message, category, lineno)``,
    scoped per emitting module by where its registry lives, and a caller can
    override it in *both* directions: an ``always`` filter would repeat this
    warning on every call. The guard bounds how often bloomery emits, which is
    the only half bloomery controls.

    **"Best-effort" is the whole contract**, stated rather than implied. The
    guard is an unsynchronized ``set``, so two threads reaching a spelling's
    *first* use concurrently may both emit — tolerated and pinned by test, the
    way the hydrator's duplicate fetch on a cold key already is, rather than
    locked against. The cost of the race is one extra warning; the cost of a
    lock is a lock on a path that exists to be cheap.

    And it cannot *show* a warning a caller's ``ignore`` filter hides. A suite
    needing a hard once gets it from its own filter configuration, which
    deduplicates delivery regardless of how often bloomery emits.

    ``stacklevel=3`` so the warning points at the caller of the deprecated
    surface rather than at this function or at its immediate caller inside
    bloomery — the line a reader has to edit.

    **The spelling is recorded after the warning, not before**, and the order
    is load-bearing under ``-W error``. There, :func:`warnings.warn` raises;
    recording first meant the guard counted a warning that was *converted into
    an exception* as delivered, so a suite whose second test hit the same
    spelling got silence instead of a second failure — one failing test
    pointing at one call site, where ten call sites are deprecated. Recording
    after makes a raised warning not count, which is what a ``-W error`` suite
    is asking for (PR #110 review).
    """

    if spelling in _WARNED:
        return

    warnings.warn(
        f"{spelling} is deprecated and will be removed in {removed_in}; use {replacement}",
        BloomeryDeprecationWarning,
        stacklevel=3,
    )
    _WARNED.add(spelling)
