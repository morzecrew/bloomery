"""The proof vocabulary (S-0005): a positive derivation, not the absence of
a complaint.

Every guardrail in this compiler answers by raising or staying silent, so the
whole of the evidence that a project is safe is *that nothing objected*. That
is enough to refuse wrongly-shaped specs and not enough to say why a plan is
correct, which is the gap this closes: an accepted semantic operation carries a
finite derivation from facts that were declared or mechanically implied.

**Unknown is not safe** (D1, `LOCKED`). A proof obligation closes on a
:class:`Provenance` of ``DECLARED``, ``DERIVED`` or ``IMPORTED_VERIFIED`` and
never on ``INFERRED_HEURISTIC`` or ``UNKNOWN``. Those two exist so a diagnostic
can say "there is a fact here, and it is not one I may use" — a distinction
worth more than their absence, and worth nothing at all if either can close an
obligation. :meth:`Provenance.closes` is the single place that decision is
made; nothing else compares provenance values.

Nothing here is stored on :class:`~bloomery.ir.ProjectIR`. A proof is the
answer to a question — :func:`~bloomery.semantic.can_roll_up` builds one when
asked — so a compile that asks nothing pays nothing (D7, see logs/T-0020.md
D-111).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:
    from collections.abc import Mapping

# ----------------------- #

__all__ = [
    "BASIS_PROVENANCE",
    "BASIS_RULES",
    "RULES",
    "SUPERSEDED",
    "EvidenceGrade",
    "Obligation",
    "Proof",
    "Provenance",
    "Refutation",
    "Rule",
    "SemanticFact",
    "SemanticJudgement",
    "prove_comparable",
]


class Provenance(StrEnum):
    """Where a fact came from, and therefore whether it may close an
    obligation (S-0005 (§4), S-0005/D-1 `LOCKED`).

    The ordering of the members is the ordering of trust, and
    :meth:`closes` is the line drawn through it. It is drawn once here rather
    than at each call site, because a proof is only ever as strong as the
    weakest fact any of its leaves admitted, and a second copy of this test
    that drifted would not look like a safety change in review.
    """

    #: Authored directly in a bloomery spec. The strongest thing there is: a
    #: human wrote it down and owns it.
    DECLARED = "declared"
    #: Mechanically implied by declared facts — an entity's key determining
    #: its own columns, a `many_to_one` read in its declared direction.
    DERIVED = "derived"
    #: Read from a machine-readable external artifact under a documented exact
    #: rule (S-0057). Admitted because the rule is exact, not because the
    #: artifact is trusted.
    IMPORTED_VERIFIED = "imported_verified"
    #: A guess, however good. Never closes an obligation, and is carried so a
    #: refutation can say what it found rather than only what it lacked.
    INFERRED_HEURISTIC = "inferred_heuristic"
    #: No fact at all. Never closes an obligation.
    UNKNOWN = "unknown"

    # ....................... #

    @property
    def closes(self) -> bool:
        """Whether a fact of this provenance may close a proof obligation."""

        return self in _CLOSING

    # ....................... #

    @property
    def grade(self) -> EvidenceGrade:
        """This provenance as the grade a consumer reads (S-0070/the-grades-and-what-they-project-from).

        A projection, never a second scale: five members collapse to three,
        and the question the three answer is "did a human *here* write this
        down". :attr:`closes` draws a different line through the same members
        — soundness, not authorship — and the two are deliberately not the
        same line: ``DERIVED`` closes an obligation and is not ``LOCKED``.
        """

        return _GRADES[self]


class EvidenceGrade(StrEnum):
    """How a semantic fact was obtained, as a consumer weighs it
    (S-0070/the-grades-and-what-they-project-from, S-0070/D-5 `ASSUMED`).

    Three states, not five, because the finer distinctions :class:`Provenance`
    draws do not change a consumer's answer. Ordered strongest first, and
    ordered is all they are: there is no arithmetic here, nothing is summed or
    averaged, and a project does not have a score.

    **Never written, only derived** (D1, `LOCKED`). Nothing accepts a grade as
    input — it is computed from the provenance of a fact the compiler already
    holds. A grade an author could assert would be an unchecked claim about a
    claim, which is the failure the whole idea exists to remove. That is also
    why this is not a field on :class:`SemanticFact`: a field is settable by
    every constructor caller, which is the letter of D1 and not its point.

    ``ASSUMED`` is not a criticism (§9). A mechanically derived fact is sound
    under S-0005's floor and this says nothing about whether it is right —
    only that nobody here wrote it down. Wording that implied doubt would push
    authors to declare things they have not thought about, and a ``LOCKED``
    fact nobody considered is worse than the default it replaced.
    """

    #: Authored in a spec, by a person who owns it.
    LOCKED = "locked"
    #: Obtained mechanically and soundly — a default, an inference from a
    #: type, a propagation through a proof rule, or an exact read of an
    #: external artifact.
    ASSUMED = "assumed"
    #: Closes nothing, so under S-0005's floor a project resting on it does
    #: not compile at all. Present so the three states are total rather than
    #: because a consumer will ever be handed one.
    OPEN = "open"


#: The three that close, named positively. An allowlist rather than a test
#: against the two that do not: a member added to this enum without a decision
#: would otherwise default to closing obligations, which is the failure this
#: whole document exists to prevent.
_CLOSING: Final = frozenset({Provenance.DECLARED, Provenance.DERIVED, Provenance.IMPORTED_VERIFIED})

#: The projection, written out member by member (S-0070/D-7, `LOCKED`).
#:
#: A mapping and not a chain of tests, for the reason ``_CLOSING`` is an
#: allowlist: a member added to :class:`Provenance` without a decision here
#: raises a ``KeyError`` at the first fact that carries it, where a fallback
#: would silently grade it — and the grade it would silently take is the one
#: nobody argued for. ``test_every_provenance_has_a_grade`` is what turns that
#: into a failure at the commit rather than at a call site.
#:
#: ``IMPORTED_VERIFIED`` is the one placement worth arguing about and D8 leaves
#: it open. It grades ``ASSUMED`` here: it was authored, and not authored
#: *here*, and the second is what a strict consumer is asking about
#: (logs/T-0031.md, D8).
_GRADES: Final[dict[Provenance, EvidenceGrade]] = {
    Provenance.DECLARED: EvidenceGrade.LOCKED,
    Provenance.DERIVED: EvidenceGrade.ASSUMED,
    Provenance.IMPORTED_VERIFIED: EvidenceGrade.ASSUMED,
    Provenance.INFERRED_HEURISTIC: EvidenceGrade.OPEN,
    Provenance.UNKNOWN: EvidenceGrade.OPEN,
}


# ....................... #


@dataclass(frozen=True, slots=True, order=True)
class SemanticFact:
    """One leaf of a proof: a statement, and where it came from.

    ``statement`` is rendered text and is *not* the identity of anything —
    ``source`` is. Two facts saying the same thing about different columns are
    two facts, and a renderer changing its wording must not change what a proof
    serializes to.
    """

    #: A stable machine identity, e.g. ``"entity:order.shipping"`` or
    #: ``"relationship:order_customer"``. Sorted on, so it decides canonical
    #: order (D6).
    source: str
    provenance: Provenance
    statement: str

    # ....................... #

    @property
    def closes(self) -> bool:
        return self.provenance.closes


# ....................... #


@dataclass(frozen=True, slots=True, order=True)
class SemanticJudgement:
    """What a proof concludes, as a value rather than a sentence.

    ``AdditiveRollup(measure=shipping, from=Order, to=CustomerCountry)`` in
    S-0005 (§3)'s example is this: a ``kind`` and its named operands. Operands
    are sorted pairs so that two judgements about the same thing compare equal
    however they were built (D6).
    """

    kind: str
    operands: tuple[tuple[str, str], ...] = ()

    # ....................... #

    def __post_init__(self) -> None:
        canonical = tuple(sorted(self.operands))
        if canonical != self.operands:
            object.__setattr__(self, "operands", canonical)

    # ....................... #

    def render(self) -> str:
        inner = ", ".join(f"{name}={value}" for name, value in self.operands)

        return f"{self.kind}({inner})" if inner else self.kind


# ....................... #


@dataclass(frozen=True, slots=True)
class Rule:
    """One named proof rule (D5).

    Documented individually and testable on its own, because the question
    S-0056 asks of every corpus case — *which rule admitted this?* — has no
    answer from a monolithic checker that returns a tree.
    """

    #: Stable, public the moment CI asserts on it. Append-only: never reused,
    #: never repointed (D8, see logs/T-0020.md D-112).
    id: str
    summary: str
    #: The ids that replaced this one, for a rule that was split or subsumed.
    #: Empty for a live rule. A superseded rule keeps its entry in
    #: :data:`RULES` so a citation written against it still resolves.
    superseded_by: tuple[str, ...] = ()

    # ....................... #

    @property
    def live(self) -> bool:
        return not self.superseded_by


# ....................... #

#: Every rule this compiler can cite, by id. The registry is the public
#: contract D8 governs, and it is a module constant rather than a docstring so
#: that a test can assert an id never leaves it — the half of "append-only" a
#: convention cannot enforce on its own.
#:
#: R001-R004 are the four bases S-0017 closed — nothing here invents a way to
#: believe a dependency, it names the ones that existed. R005 is their
#: composition and is the one rule no basis names: a composition is recognised
#: by a derivation having more than one step (T-0041). R006 is the rollup those
#: compose into, and R007 the axiom they start from.
#:
#: R009 is not a grain rule either: it is the *denomination* contract. A
#: conversion asserts what currency its input holds, and S-0066 gives that
#: assertion a fact to be checked against — a `currency_in:` declaration, or
#: the output of the conversion before it in the same chain. The rule decides
#: rather than describes: `resolve.build` refuses on its refutation, so a
#: citation of R009 is what the acceptance rests on rather than a label
#: applied afterwards (logs/T-0025.md, D-157).
#:
#: R010 is the branch join's authorization (S-0055/D-2, S-0055/D-14). It is the one
#: rule here that rests on *structure* rather than on a declaration: the node
#: beneath each branch is an aggregate to the result grain, so one row per key
#: is a property of the plan rather than a fact about the warehouse. Stated as
#: a rule anyway, because the alternative — a join node that needs no proof
#: because its inputs "obviously" cannot fan out — is how the fan-out returns
#: the first time a branch stops ending in an aggregate.
#:
#: R011 and R012 are the second question a rollup asks. R006 answers whether
#: values may travel from one grain to another and says nothing about what to
#: do with them on arrival; R011 adds the one fact that answer never reads, and
#: R012 says a ratio is rebuilt from operands that each satisfy R011 rather
#: than summed like one. They compose rather than nest, because a measure whose
#: grain proof is perfect can still be wrong to add up — which is corpus case
#: 002, and would be unsayable if one rule answered both (logs/T-0029.md).
#:
#: R008 is not a grain rule at all: it is the *mart contract* — a measure may
#: be embedded in a mart only at that mart's grain (S-0027/D-2), checked by
#: `check_grain` when the project compiles. S-0054's P1 plans within one
#: pre-joined mart, so that contract is the whole of what authorizes its
#: aggregate, and citing it is what keeps P1 a re-expression rather than a new
#: claim (S-0054/D-5).
#:
#: R017 is the offset obligation (S-0071/making-the-field-non-optional). Its content is the second
#: clause rather than the first: that a shifted read is the *same measure* is
#: the declaration restating itself, and what needs proving is what happens
#: where the shifted range has no rows. A missing prior period and a prior
#: period that really summed to nothing are different answers, and only one of
#: them is a defensible denominator — so the rule closes on `absent`, and a
#: target that renders the shift as an inner join has silently chosen the
#: other.
#:
#: R016 is the window obligation (S-0071/window-accumulation-across-rows-at-query-time), and it is the one rule here
#: whose conclusion is *terminal*: a cumulative metric's result may not be
#: rolled further, because a trailing 7-day total summed across weeks counts
#: each day up to seven times. It authorizes the accumulation and forbids what
#: comes after, which is why the frame is recorded on the node rather than left
#: to the metric definition — a later transformation needs something to refuse
#: against.
#:
#: R015 is the semi-additive obligation (S-0071/reduce-one-named-dimension-collapsed-by-a-declared-rule). It authorizes exactly
#: one thing and is worth reading for what it does *not* say: a measure declared
#: `semi_additive` with `over: d` may be reduced along `d` by the declared rule,
#: and the result aggregated across dimensions other than `d`. Aggregating along
#: `d` itself stays refused — that is the whole content of the declaration, and
#: a rule that granted it would make `semi_additive` mean `additive`.
#:
#: R014 is the ordering obligation on a computed metric (S-0071/compute-arithmetic-above-an-aggregate). It
#: reaches the same conclusion R012 does and could not borrow its premise: R012
#: asks whether each operand may be rolled between *entity* grains, and a metric
#: computed over one mart rolls nothing — its inputs are aggregated inside the
#: mart and the expression is evaluated over the result, so `prove_ratio_
#: reconstruction`'s `GrainRef` source and target have nothing to name. This is
#: R013's shape one level up: where the natural rule cannot state the target,
#: because a mart's columns are not entity key columns, the obligation premises
#: on R008 instead (logs/T-0037.md). What is left to prove is the *ordering* —
#: that evaluating the expression after the aggregate is the declared number
#: rather than a row-level one aggregated afterwards.
#:
#: R019 is the row-set obligation on a ratio (S-0077/the-refusal-is-the-product). It stands beside
#: R012 rather than inside it: R012 is about *how* a ratio is rebuilt — from
#: operands that each roll up, never from a summed quotient — and is silent
#: about which rows belong in it. Corpus case 009 satisfies R012 exactly and
#: still answers `4.00` where the answer is `3.00`, because a shipment that
#: moved nothing contributes cost to the numerator and no parcels to the
#: denominator. The rule refuses and never chooses: both readings are metrics
#: somebody wants, and the defect is that they are spelled identically.

#: R018 is the zone obligation (S-0076/r018-and-where-it-fires). It is the only rule here that
#: fires on a *use* rather than on an operation: nothing is wrong with parsing
#: a wall clock, and nothing is wrong with carrying one — what needs an
#: argument is reading its absolute position, because a bucket boundary, a
#: comparison against a literal instant and an as-of anchor are the three
#: places five hours change the answer. Scoped to the use rather than to the
#: time dimension deliberately: corpus case 011 fails at the comparison, and
#: its mart's date role is incidental.

#: R013 is the rollup mart's obligation (S-0065/the-obligation, S-0065/D-12). It stands beside
#: R011 rather than under it: R011 asks whether an additive measure may be
#: summed across a rollup *its grain proof permits*, and a rollup mart has no
#: such proof to permit it — R006's vocabulary cannot state the target, because
#: a mart's dimensions are not entity key columns. What stands in for the grain
#: proof is R008, which is stronger here and already discharged: a mart carries
#: measures only at its own grain, so grouping its rows on a subset of its
#: columns partitions a relation the mart has already proved. So R013 premises
#: on R008 and asks only the class question, which is the one thing left.
#:
#: R020 is the coarsening obligation (S-0007/what-each-fact-buys), and it is the only rule
#: here that reads a relation *between two dimensions*. It stands beside R013
#: rather than under it: R013 grades the measure over whatever a rollup drops
#: and says nothing about the dropped columns' own structure, so a rollup
#: keeping `state` while dropping `city` and one keeping `sku` while dropping
#: `city` are the same question to it. They are not the same question. Where
#: every dropped dimension determines a kept one, the dropped column's groups
#: each sit inside one kept group, so the rollup's groups are unions of them —
#: and where none does, a `city` group is split across the kept columns and no
#: union holds.
#:
#: **Stated in the direction the declaration runs.** S-0007's worked example
#: declares `city: {determines: [state]}` and calls the `state`/`city` rollup
#: the one that gains a proof, so what fires this rule is the *dropped*
#: dimension determining a kept one. The design's one-line summary of R020
#: reads "keeps a determinant of every dropped dimension", which is the other
#: direction and is a lossless drop rather than a coarsening; the summary here
#: follows the example, and the divergence is logged against the phase that
#: built it.
#:
#: R021 is the role obligation (S-0007/what-each-fact-buys). Two prefixed
#: column families that a project declares `role_of:` the same dimension draw
#: from one value set, so a filter, a join predicate or an assertion across
#: `billing_region` and `shipping_region` has a warrant where a prefix alone
#: left two strings. It reads a *declaration* and nothing else — two columns
#: that happen to be named alike, or to hold string values of the same width,
#: earn nothing here, which is the whole difference between this rule and the
#: name-matching nobody wants.
RULES: Final[dict[str, Rule]] = {
    rule.id: rule
    for rule in (
        Rule("R001", "an entity's own key determines every column of that entity"),
        Rule("R002", "a declared many_to_one, read in the preserving direction"),
        Rule("R003", "a declared one_to_one, which is symmetric"),
        Rule("R004", "a qualified as-of join against a historical entity"),
        Rule("R005", "a functional dependency composed from two or more others"),
        Rule("R006", "every determinant of the target grain is determined by the source"),
        Rule("R007", "a determinant of the origin grain, which is determined by nothing"),
        Rule("R008", "a measure embedded in a mart originates at that mart's grain"),
        Rule(
            "R009", "a conversion's input currency is declared, or produced by the step before it"
        ),
        Rule("R010", "a branch's rows are unique at the result grain by its own aggregate"),
        Rule("R011", "an additive measure may be summed across a rollup its grain proof permits"),
        Rule("R012", "a ratio is recomputed from operands that each roll up, never summed"),
        Rule(
            "R013",
            "a mart's measure is re-aggregable over the dimensions a rollup of it drops",
        ),
        Rule(
            "R014",
            "a metric with no measure of its own is computed after its inputs are aggregated",
        ),
        Rule(
            "R015",
            "a semi-additive measure is reduced along its own dimension by the declared rule",
        ),
        Rule(
            "R016",
            "a cumulative metric accumulates over its declared frame and is not rolled further",
        ),
        Rule(
            "R017",
            "a declared offset reads the same measure at a shifted range, absent where it has no rows",
        ),
        Rule(
            "R018",
            "a timestamp whose absolute position is consumed was parsed from a declared zone",
        ),
        Rule(
            "R019",
            "a ratio is over one row set, and every row in it has a non-zero denominator",
        ),
        Rule(
            "R020",
            "every dimension a rollup drops determines one it keeps, so its groups are unions",
        ),
        Rule(
            "R021",
            "two columns declared roles of one dimension draw from one value set and compare",
        ),
        Rule(
            "R022",
            "a relation unique at a historical entity's key keeps its rows when it is "
            "left-joined to that entity read at one instant",
        ),
    )
}

#: Ids that have been superseded, kept so a citation against one still
#: resolves. Empty until the first rule is split; present from the first commit
#: so that splitting one is an edit to a structure that exists rather than an
#: invention under time pressure.
SUPERSEDED: Final[tuple[str, ...]] = ()


# ....................... #


@dataclass(frozen=True, slots=True)
class Proof:
    """A finite derivation of one judgement (S-0005 (§3)).

    Recursive: ``premises`` are the proofs this one rests on, ``facts`` the
    leaves it reads directly. A proof with neither is an axiom, which here
    means a determinant of the origin grain — determined by nothing, and
    needing no argument.

    Canonical by construction (D6, `LOCKED`). Premises and facts are sorted on
    construction rather than trusted to arrive in order, because the graph walk
    that produces them is where every determinism failure in this codebase has
    entered.
    """

    rule: str
    conclusion: SemanticJudgement
    premises: tuple[Proof, ...] = ()
    facts: tuple[SemanticFact, ...] = ()

    # ....................... #

    def __post_init__(self) -> None:
        if self.rule not in RULES:
            msg = (
                f"proof cites rule {self.rule!r}, which is not in the registry — a rule id "
                "is a public contract and is never minted at a call site (S-0005/D-8)"
            )
            raise ValueError(msg)

        premises = tuple(sorted(self.premises, key=lambda proof: proof.sort_key))
        if premises != self.premises:
            object.__setattr__(self, "premises", premises)

        # By `source`, which the docstring calls the identity — deduplicating
        # on the whole value instead would keep two facts about one source
        # whenever their wording differed, so a renderer changing a sentence
        # would change what a proof serializes to. Two facts that disagree
        # about a source's provenance are not a duplicate to be dropped: one of
        # them is wrong, and picking silently is how the weaker one closes an
        # obligation.
        by_source: dict[str, SemanticFact] = {}
        for fact in self.facts:
            held = by_source.get(fact.source, fact)
            if held.provenance is not fact.provenance:
                msg = (
                    f"fact {fact.source!r} is claimed both {held.provenance.value} and "
                    f"{fact.provenance.value} in one proof — a source has one provenance, "
                    "and the weaker of two would decide whether this closes (S-0005/D-1)"
                )
                raise ValueError(msg)

            # Two wordings of one fact are not an error — `statement` is
            # rendered text and the docstring says so — but keeping whichever
            # arrived first makes the bytes depend on construction order, which
            # is the thing this whole class exists to prevent. The lower
            # statement wins: arbitrary, and stable, which is the entire
            # requirement.
            by_source[fact.source] = min((held, fact), key=lambda candidate: candidate.statement)

        facts = tuple(sorted(by_source.values()))
        if facts != self.facts:
            object.__setattr__(self, "facts", facts)

    # ....................... #

    @property
    def sort_key(self) -> tuple[str, ...]:
        """Total over the node's **whole** value, including what hangs below it.

        A key stopping at ``rule`` leaves two premises of one rule tied, and a
        tie among equal keys is resolved by whatever order the walk happened to
        produce — `sorted` is stable, so the traversal wins. The first version
        of this stopped at ``(rule, conclusion)``, which two proofs differing
        only in their facts share: they sorted by construction order and the
        parent serialized differently for the same set of premises.

        So the key descends. ``serialize`` is the canonical form of everything
        a proof is, which makes it the one value that cannot tie for two proofs
        that differ — and premises are already canonical by the time a parent
        sorts them, since each was built before it.
        """

        return (self.rule, self.conclusion.render(), self.serialize())

    # ....................... #

    @property
    def leaves(self) -> tuple[SemanticFact, ...]:
        """Every fact this proof rests on, its premises' included, sorted."""

        gathered = set(self.facts)
        for premise in self.premises:
            gathered.update(premise.leaves)

        return tuple(sorted(gathered))

    # ....................... #

    @property
    def closed(self) -> bool:
        """Whether every leaf may close an obligation (D1, `LOCKED`).

        A proof standing on one heuristic is not a weaker proof, it is not a
        proof: the conclusion is exactly as good as the worst fact underneath
        it. Read rather than checked on construction so a caller may build a
        candidate derivation and ask.

        **A proof resting on nothing is not closed.** ``all(())`` is ``True``,
        so the empty case has to be decided rather than inherited from the
        reduction: a node with no facts and no premises asserts its conclusion
        out of thin air, which is the one thing a closed-world checker may
        never report as proven. Nothing in :func:`prove_rollup` can build one —
        an empty grain is refused as ``unknown_grain`` — and the predicate is
        the public expression of D1, so it answers for itself rather than for
        its current callers.
        """

        return bool(self.leaves) and all(fact.closes for fact in self.leaves)

    # ....................... #

    def document(self) -> dict[str, object]:
        """The serializable form — deterministic, and free of anything that
        varies between processes (§9). No addresses, no timestamps, no
        traversal order."""

        return {
            "rule": self.rule,
            "conclusion": self.conclusion.render(),
            "facts": [
                {
                    "source": fact.source,
                    "provenance": fact.provenance.value,
                    "statement": fact.statement,
                }
                for fact in self.facts
            ],
            "premises": [premise.document() for premise in self.premises],
        }

    # ....................... #

    def serialize(self) -> str:
        """The canonical JSON encoding, for a golden test or a CI assertion."""

        return _encode(self.document())

    # ....................... #

    def render(self, *, indent: int = 0) -> str:
        """The numbered prose form S-0005 (§7) shows, deepest premise first.

        Premises before their conclusion, because that is the order the
        argument is read in — a reader meets ``revenue originates at Order``
        before ``therefore Order -> CustomerCountry is a safe rollup``.
        """

        lines = [
            line for premise in self.premises for line in premise.render(indent=indent).split("\n")
        ]
        pad = " " * indent
        lines.append(f"{pad}{self.conclusion.render()}  [{self.rule}: {RULES[self.rule].summary}]")

        return "\n".join(lines)


def _encode(document: dict[str, object]) -> str:
    """One encoder for both halves, so their bytes cannot drift apart.

    ``sort_keys=False`` on purpose: every mapping here is built in a fixed
    literal order, and sorting would silently repair a future one that was not
    — hiding exactly the nondeterminism §9 forbids instead of failing on it.
    """

    return json.dumps(document, sort_keys=False, separators=(",", ":"), ensure_ascii=False)


# ....................... #


@dataclass(frozen=True, slots=True, order=True)
class Obligation:
    """One thing that had to be shown and was not (S-0005 (§6)).

    ``required`` is what the caller asked for; ``found`` is what the compiler
    has instead. Both are rendered text: a refutation is read, and the
    machine-readable half of a refusal is its reason code, not this.
    """

    required: str
    found: str = ""


# ....................... #


@dataclass(frozen=True, slots=True)
class Refutation:
    """No permitted derivation exists under the current rule set — which is
    **not** a proof that none could (S-0005 (§6)).

    The distinction is the whole of this docstring's reason for existing.
    "bloomery cannot prove this" and "this is impossible" differ, the second is
    what a reader hears if the wording is careless, and only the first is true:
    the rule set grows, and a request refused today may be provable in the next
    release without anything about the data having changed. Wording that claims
    more than the first is a defect, not a style preference.
    """

    #: The reason code, which is the stable half. Text moves; this does not.
    reason: str
    judgement: SemanticJudgement
    #: The smallest failed obligations available, sorted.
    obligations: tuple[Obligation, ...] = ()
    #: What to do about it, where the compiler knows. Empty rather than
    #: guessed: a wrong remediation costs more than a missing one, because an
    #: author acts on it.
    remediation: str = ""
    #: Facts the compiler holds that did not close this obligation, with the
    #: provenance they actually have. A declared relationship that is blocked
    #: belongs here as ``DECLARED``: it exists and the author wrote it, and
    #: what is missing is a *qualification* of it, not the fact. Reporting one
    #: as ``UNKNOWN`` would say no such relationship exists, sending an author
    #: to declare a second copy of the one already there.
    rejected: tuple[SemanticFact, ...] = field(default=())

    # ....................... #

    def __post_init__(self) -> None:
        for name in ("obligations", "rejected"):
            value = tuple(sorted(getattr(self, name)))
            if value != getattr(self, name):
                object.__setattr__(self, name, value)

    # ....................... #

    def document(self) -> dict[str, object]:
        return {
            "reason": self.reason,
            "judgement": self.judgement.render(),
            "obligations": [
                {"required": obligation.required, "found": obligation.found}
                for obligation in self.obligations
            ],
            "remediation": self.remediation,
            "rejected": [
                {"source": fact.source, "provenance": fact.provenance.value}
                for fact in self.rejected
            ],
        }

    # ....................... #

    def serialize(self) -> str:
        """The canonical JSON encoding.

        Present because ``Proven | Refused`` is one vocabulary with two halves
        (D2), and a caller holding the union should not have to ask which half
        it has before it can write the answer down. An asymmetric surface makes
        the refusal the second-class one, which is backwards: a refusal is the
        answer this compiler gives most often and the one an author reads.
        """

        return _encode(self.document())

    # ....................... #

    def render(self) -> str:
        lines = [f"Cannot prove {self.judgement.render()}."]

        for obligation in self.obligations:
            lines.append(f"  required: {obligation.required}")
            if obligation.found:
                lines.append(f"  found:    {obligation.found}")

        lines.append(f"  reason:   {self.reason}")

        if self.remediation:
            lines.append(f"  fix:      {self.remediation}")

        return "\n".join(lines)


# ----------------------- #
# Comparing two roles of one dimension (S-0007/what-each-fact-buys)


def prove_comparable(
    left: str, right: str, roles: Mapping[str, tuple[str, str]]
) -> Proof | Refutation:
    """R021 — whether two mart columns may be compared to each other.

    ``roles`` maps a column to the ``(dimension, member)`` pair it plays a
    role of: ``billing_region -> ("address", "region")``. A column with no
    declared role is absent from it, which is the ordinary case and the reason
    the answer is a refutation rather than a raise — nothing is wrong with a
    project that declares no roles, it has simply not said the thing this rule
    reads.

    Comparable means *the same member of the same dimension*. Two roles of one
    dimension that keep different members — ``billing_region`` against
    ``shipping_city`` — share a value set no more than two unrelated columns
    do, so the pair is what this checks and the dimension alone is not.

    Kept free of the IR node types, like every other function in this module:
    a caller with a :class:`~bloomery.ir.MartIR` builds the mapping from its
    columns' ``role_of`` and ``source_column``, and a caller without one can
    still ask the question.
    """

    judgement = SemanticJudgement("Comparable", (("left", left), ("right", right)))
    pair, other = roles.get(left), roles.get(right)

    if pair is None or pair != other:
        # Both sides are described, never only the side that failed: which of
        # the two is undeclared is the whole of what a reader needs next.
        found = "; ".join(
            f"{column} is a role of {role[0]}.{role[1]}"
            if role is not None
            else f"{column} plays no declared role"
            for column, role in ((left, pair), (right, other))
        )
        return Refutation(
            reason="unrelated_dimensions",
            judgement=judgement,
            obligations=(
                Obligation(
                    required=f"{left} and {right} are roles of one dimension",
                    found=found,
                ),
            ),
            remediation=(
                "declare role_of: on both flatten steps, naming the dimension the two "
                "prefixed column families are roles of"
            ),
        )

    dimension, member = pair

    return Proof(
        rule="R021",
        conclusion=judgement,
        facts=tuple(
            SemanticFact(
                source=f"role_of:{column}->{dimension}.{member}",
                provenance=Provenance.DECLARED,
                statement=f"{column} is a role of {dimension}.{member}",
            )
            for column in (left, right)
        ),
    )


# ----------------------- #
# Expressing the rollup answer as a proof (S-0005 (§8))


#: The rule that admits each way of believing a dependency. The mapping is the
#: whole of the translation: S-0017 already closed the vocabulary of *why*
#: the compiler believes an edge, so nothing here invents a way to believe one.
#:
#: Keyed by the ``DependencyBasis`` value rather than the member, so this
#: module stays free of the node types it describes — the proof vocabulary is
#: read by consumers that never touch a `GrainRef`.
BASIS_RULES: Final[dict[str, str]] = {
    "entity_key": "R001",
    "many_to_one": "R002",
    "one_to_one": "R003",
    "as_of": "R004",
}

#: What a dependency of each basis *rests on*. A relationship and an as-of
#: anchor are `DECLARED`, because an author put them in a spec and owns them.
#:
#: **So is an entity key**, and that is the placement worth arguing about.
#: :class:`Provenance` draws two lines through these members and they are not
#: the same line: :attr:`~Provenance.closes` asks whether a fact is *sound*,
#: and :attr:`~Provenance.grade` asks whether a human *here* wrote it down. An
#: entity's key determining its own columns is reached mechanically, which is
#: what `DERIVED` means to the first question — and it is entailed by a key the
#: author declared, which is what `DECLARED` means to the second. It was
#: `DERIVED` until S-0070/phasing (P-2) needed the second answer, and the deciding
#: argument is that there is nothing an author could write *instead* of a
#: declared key: a consumer requirement that refused it would be a refusal with
#: no remedy, which is the one thing S-0070/D-4 forbids (logs/T-0040.md).
#:
#: There is no ``transitive`` row, because there is no such basis to key it by
#: (T-0041). Composition is carried as several :attr:`Derivation.steps`, each
#: with its own basis, so the provenance of a composed dependency is the
#: provenance of the hops it composed — which is the right answer and the one
#: a table row would have had to duplicate.
#:
#: **Two consumers read this, and they no longer agree.** :func:`weak_bases`
#: reads it for the grade a strict consumer asks about, and since S-0075 it
#: consults a per-relationship map first — so an imported edge reads `ASSUMED`
#: there while every row below still says `DECLARED`. :func:`_dependency_proof`
#: reads it to mint a `SemanticFact`, and that leaf reports `DECLARED` for an
#: imported relationship.
#:
#: The split is deliberate and unclosed. Closing it needs either a provenance
#: field on an IR node — which moves every fingerprint in the corpus for
#: projects that import nothing, the hazard S-0070 row 17 and S-0075/D-3
#: both refuse — or a `Project` inside the planner, and the chain from
#: `resolve_request` down to `prove_rollup` carries none by design. It
#: mislabels an account without changing a verdict: `IMPORTED_VERIFIED` closes
#: an obligation, so no proof succeeds or fails differently for it. Written
#: here rather than left in a decision row, because the row retired with its
#: document and this is where the next reader of the two consumers will be
#: (`logs/T-0056.md`).
BASIS_PROVENANCE: Final[dict[str, Provenance]] = {
    "entity_key": Provenance.DECLARED,
    "many_to_one": Provenance.DECLARED,
    "one_to_one": Provenance.DECLARED,
    "as_of": Provenance.DECLARED,
}
