# Spec 0017 — Semantic grain model and functional dependencies

- **Status:** ✅ Complete
- **Scope:** design; change feat(semantic). Moved from torve's `S-0017`.
- **Related:** informed by Spec 0001

---

## 1. Summary

Grain is structural identity rather than a display string, and rollup safety is proved
from functional dependencies that each carry the basis justifying them instead of being
inferred from string equality. The vocabulary sits below request planning and above
target lowering: entity keys, declared `many_to_one` and `one_to_one` relationships, and
as-of-qualified historical hops are the only facts admitted into a closure, every member
of which carries a derivation rather than a boolean. `can_roll_up(source, target,
context)` is directional and answers with a proof or with a refusal that names the hop
that stopped it. Refinement — moving a coarser measure onto a finer grain because a join
exists — is refused outright and has no implicit form.

## 2. Motivation

bloomery already knew the facts that imply grain relationships — entity keys,
relationship cardinalities, measure origins, SCD validity — and reduced each of them to
a separate local check. The mart rule compared grain strings; the fan-out guardrails
compared cardinalities; the planner had its own unreachable-at-grain refusal; additivity
was modelled at the metric level. None of them shared a vocabulary, so the same
underlying fact was re-derived, differently, in four places.

A measure at `order` grain cannot be copied into an `order_item` mart without
duplication, and that refusal is correct. But shipping at `order` grain can be safely
aggregated by a customer's country when the model can prove that each order determines
one customer, that country is determined by that customer, and that shipping is additive
across orders. String inequality between `order` and `country` cannot express that
proof; a grain model can. The invariant the whole sequence preserves is that bloomery
expands the set of accepted queries only by adding explicit proof rules, and weakens no
existing refusal to make room.

## 3. Current state

**Every phase of this design has landed, and this document is a backfill of what is
already in the tree.** It carries the rows and no phasing: the source document was one
unit of vocabulary with no phases of its own, and both changes that executed it are on
`main`.

The package is `src/bloomery/semantic/`. Three of its files are this document's:
`nodes.py` (428 lines) holds `GrainRef`, `ColumnRef`, `DependencyBasis`,
`FunctionalDependency`, `Derivation`, `Determined`, `RefusalReason`, `BlockedEdge`,
`DependencySet`, `RollupContext`, `RollupProof` and `RollupRefusal`; `closure.py` (794
lines) holds `dependencies`, `closure`, `can_roll_up` and `prove_rollup` with the
diagnosis that words a refusal; `historical.py` (96 lines) holds `AsOfState` and
`qualify_as_of`, the one reading of SCD2 validity. `proof.py` holds the rule registry
and the two tables keyed by basis, which row 20 trimmed. `src/bloomery/marts/flatten.py`
reads `AsOfState` and `qualify_as_of` from the package and holds its own grain-string
comparison, unmoved, which is row 13.

The boundary is a gate rather than a docstring: two import contracts in `pyproject.toml`
place `semantic` directly above `ir` and below `marts`, and forbid it from reaching
`bloomery.dialects` or `bloomery.spec` by direct import.

`DependencyBasis` has four members — `ENTITY_KEY`, `MANY_TO_ONE`, `ONE_TO_ONE`, `AS_OF`
— and `RefusalReason` has eight, the last two of which execution added. Nothing in the
compile pipeline consults the closure yet: every test drives it directly, so the whole
surface is proved against hand-built and generated IR and against nothing a real spec
produced.

## 4. Goals / Non-goals

**Goals**

Structural grain identity rather than a display string. Functional dependencies
represented explicitly, each with a stated basis. A deterministic closure that returns
derivations rather than booleans. Directional rollup reachability answerable without
generating SQL.

**Non-goals**

Relaxing any mart rule: the mart contract is unchanged, and a wide mart still refuses a
measure whose origin grain is not the mart grain when embedding it would make ordinary
aggregation unsafe. Generating query plans, which is the planner design's job on top of
this. Inferring cardinality from warehouse data. A general-purpose relational theorem
prover.

## 5. Design

### 5.1 Grain-is-structural-identity

A grain is an immutable value whose identity is derived from entity determinants, not
a name. Human-readable names remain available for diagnostics — `GrainRef.label`
renders one — but nothing compares them. The first implementation restricts authored
entity grains to the existing entity grain declaration while representing the
normalized determinant internally.

The representation supports composite grains whether or not the authored syntax
exposes every form: an order and its line, a product and warehouse and day, an account
and a snapshot day. A composite grain is not a concatenated string; determinants are
canonicalized and compared structurally, which is why order-independence of composite
equality is a test rather than an assumption.

### 5.2 What-contributes-a-dependency

A declared `many_to_one` or `one_to_one` from `A` to `B` establishes that an `A` row
determines the referenced `B` identity, subject to the historical qualifications
below. A `one_to_many` does not establish preservation of the left grain for
flattening or rollup, and neither does any heuristic. The closure admits exactly four
bases — an entity's own key, a declared `many_to_one` (including a `one_to_many` read
inversely, which *is* a `many_to_one`), a declared `one_to_one`, and an as-of-qualified
historical hop — and composition over them, which is carried as a derivation of more
than one step rather than as a basis of its own (row 20).

The value of every proof built on top is exactly the weakest fact admitted here, which
is why row 3 is locked over the admission rule rather than over any one member.

### 5.3 History-is-a-conditional-hop

An SCD2 target is not functionally determined by an equality key alone. A valid as-of
anchor plus validity semantics establishes a time-qualified dependency, and the grain
system consumes the same semantic fact the historical-fanout guardrail uses rather
than inventing a second interpretation (row 4, row 10).

Execution found the fact stated about a relationship *target* and not about the entity
itself, which left a versioned entity's own key claiming to determine every historical
column it carries — a false proof with an empty derivation. row 16 closes that: a
versioned entity contributes no entity-key dependency, an anchored hop determines the
whole target row rather than only the joined key, and a rollup *out of* a versioned
grain is refused. That is why `AS_OF` is a basis of its own rather than a
`many_to_one` carrying an anchor: it determines strictly more.

### 5.4 Rollup-is-directional

The question is `can_roll_up(source_grain, target_grain, context)`, and the direction
means that values originating at the source grain may be aggregated to the target
grain under the supplied semantic context. It is not arbitrary graph reachability:
undirected reachability would accept an order rolling up to an order item on the
strength of an edge existing, which row 2 refuses (row 5).

Refinement is never implicit. Moving a measure from a coarser grain to a finer one is
not a rollup, and no implicit operation may duplicate a measure merely because SQL can
perform the join. Shipping at order grain therefore remains unsafe on an order item
unless a future explicit semantic operation defines a different meaning; this document
defines no such operation.

### 5.5 Closure-and-derivations

The closure is a deterministic operation from a grain and a project to the semantic
references that grain determines, each with the derivation that reached it. It answers
whether a customer's country may be grouped from an order-grain source without
fan-out, whether a requested dimension preserves the source row identity, and which
relationships are required to reach a dimension.

Every member carries a derivation, not only a boolean (row 6): a proof tree needs the
derivation to build itself, and a case needs it to pin itself to a rule. Producing
booleans now would mean re-deriving the reason later, from the answer.

A derivation carries the whole hop it crossed — the joined column pairs and the
instant it read them at — and an ambiguous path is defined over those (row 19). One
column of the hop cannot tell two relationships joining on overlapping pairs apart,
and columns without the instant collapse two hops that join identically and are read
as of different dates: a tier as of the order date and a tier as of the ship date are
two numbers, and the collapse returned a proof where an ambiguity refusal was owed.

Nothing is cached (row 12). The dependency set is exposed separately from the closure so
a caller with many questions builds the set once without the model holding state.

### 5.6 Refusals

Structured refusals distinguish, at minimum: an unknown grain; no functional path; a
cardinality-expanding path; an unqualified historical path; an ambiguous path whose
alternatives imply different semantics; and an attempted refinement of a measure to a
finer grain. Execution added two more (row 17): an anchor supplied for a relation that
keeps no versions, which is not a history question at all and whose repair is to drop
the anchor, and a source grain that names a versioned entity.

A cardinality-expanding refusal is classified by undirected connectivity over the
relationship graph, run only after the closure has already refused (row 14). The obvious
implementation — re-closing with `one_to_many` admitted in its declared direction — is
near-dead code, because such a relationship's join lands on the target's foreign key
rather than its own, so the target never unfolds.

A refusal names only the edges holding *this* question (row 18). The blocked-edge set is
project-wide by design, so passing it through a refusal reports a relationship from an
unrelated part of the graph as the blocker; a historical refusal is narrowed to the
hops the relaxed closure walked, and a fan-out refusal to the edges whose removal
disconnects the two grains.

### 5.7 The-api-boundary

The grain engine sits below request planning and above raw target lowering. It must
not depend on SQLMesh, dbt, Cube, MetricFlow or SQL syntax. Target-specific planners
may consume proven grain facts; they may not manufacture them.

The placement is the enforcement: the layered import contract puts `bloomery.semantic`
directly above `bloomery.ir` and below `bloomery.marts`, which is the lowest placement
admitting both of its eventual consumers, and a second contract forbids it from
importing `bloomery.dialects` or `bloomery.spec` directly. The one edge that already
exists is `marts -> semantic`, which is row 4 working.

### 5.8 Interaction-with-marts

This document does not change the mart contract. A wide mart still refuses a measure
whose origin grain is not the mart grain when embedding it would make ordinary
aggregation unsafe. The grain model should eventually become the implementation
substrate for that refusal, but replacing the implementation must preserve observable
behaviour and golden diagnostics unless a later design amends them explicitly.

row 9 is what turns that from an argument into a diff: the grain model is derived from
the IR and never stored in it, so no IR node gains a field, the IR version does not
move, no project fingerprint moves and no golden moves. row 13 answers the sequencing
question row 8 left open — the substrate has no consumer yet, so moving a shipped
refusal onto it now carries the whole risk for none of the benefit.

## 6. Tests

`tests/unit/test_semantic/test_closure.py` is the unit tier for the whole vocabulary — 41
tests covering direct and transitive `many_to_one` closure, the asymmetry that keeps a
`one_to_many` out of the closure in the preserving direction, an SCD2 target with and
without a valid anchor, order-independent composite determinant equality, both directions
of the ambiguity question (two names for one route, and one dependent column reached two
ways), the refusal vocabulary, and the fact that the mart's grain refusal has *not* moved
onto this substrate.

`tests/property/test_grain_properties.py` generates small relationship graphs and checks
that an accepted dependency never crosses a cardinality-expanding edge without an
explicit rule.

`tests/unit/test_determinism_guard.py` walks the closure, the dependency set and the
rollup question across hash seeds and compares bytes; `tests/support/grain_model.py` is
the hand-built project it and the unit tier drive, shapes rather than YAML, and it
carries the `one_to_one` case that is the only way one relationship blocks twice in one
call.

`tests/unit/test_semantic/test_proof.py` pins the asymmetry row 20 leaves behind: R005 is
registered and named by no basis.

The existing mart and guardrail suites are the pin that the as-of extraction was a
refactor — `tests/unit/test_marts` and `tests/unit/test_guardrails` passed unchanged
across it, and sabotaging `qualify_as_of` turns three of them red.

## 7. Docs

`pages/docs/concepts/what-bloomery-proves.md` carries the worked refusal whose basis name
row 20 removed; the example was rewritten against the emitted template and is now held by a
docs-floor test rather than by a hand copy.

## 8. Out of scope

Stated once for the whole semantic-correctness sequence this document roots: multi-measure
planning before the multi-grain query design, derived metric rewrites, query SQL
generation, inferring cardinality from warehouse data, accepting unsafe marts, and a
general-purpose relational theorem prover.

## 9. Risks

**The closure's termination is argued, not proven.** Each member holds at most two
derivations and the merge keeps the two smallest by signature, so the held pair is
monotone and the fixpoint settles — but that is an argument about a graph walk. The
evidence is a hundred generated graphs per property, cycles included, plus a corpus that
declares a relationship both ways. No case has failed to terminate and no malicious graph
shape has been searched for.

**The derivation ceiling has no consumer yet.** `MAX_DERIVATIONS` is two. It is safe in
the direction that matters — a member with three routes still reports as ambiguous, so
the cap can only cause a refusal and never a proof — but a caller that wants to
*enumerate* routes will find two of them.

**Nothing consults this package on the compile path.** The first real fixture to reach it
is the planner's, and that is where a mismatch between an entity's declared key as the
grain and what a mart means by grain would first show up.

**A documented refusal is a copy of a string that lives in source.** Two of the entries
in `logs/T-0041.md` are that class, both past a self-audit and a review round; the
docs-floor gate that closes it landed with them, for one message.

## 10. Provenance

This document is a backfill. Its source is `rfcs/0037-semantic-grain-model.md`,
numbered 0037 in bloomery's own corpus, where it is recorded as complete and retained
rather than retired: two live documents there still argue in its vocabulary, and the
rule in `rfcs/INDEX.md` is that such a root leaves the directory with the last of its
dependants. It is the root of that corpus's semantic-correctness sequence.

Every row below is carried across with the grade the source gives it. Rows 1 through 8
were authored; rows 9 through 19 were proposed by execution and accepted by the owner;
row 20 was added by a later execution. Nothing has been re-graded here, and no row has
been added that the source does not hold.

**What landed, and where.** The vocabulary landed whole in `#78`, commit `37718666`:
the package, the as-of extraction out of the mart guard, the two import contracts, the
unit and property tiers, and the determinism guard's grain cases. The one later change
is `#103`, commit `074a5718`, which removed the composition member from the basis
vocabulary — that is row 20. The source document declares no phases of its own: it is
vocabulary, and what it unblocks is phased in the documents built on it.

**The execution record.** `logs/T-0017.md` holds the first execution's ten entries at
a declared drift of zero, and its self-audit, which found a hash-seed-ordered sort key
on a blocked edge, a `match` over a shared enum ending in a catch-all, an unfailable
assertion in the test for row 8, and two unreachable branches. `logs/T-0041.md` holds
the second at a declared drift of three. `tasks/T-0041.json` is the contract the second
executed under, declaring row 3 over three files of the package.

## 11. Alternatives

- Keep grain comparison as string equality and let each consumer widen it Rejected because Four consumers compare grains — the planner's rollup proof, the measure's origin, the branch join key, the mart's refusal — so one identity re-derived four times is four chances to disagree, and disagreement here is a plausible wrong number rather than a crash
- Answer the rollup question by graph reachability over the relationship graph Rejected because Undirected reachability accepts a coarser grain rolling up to a finer one on the strength of an edge existing, which is exactly the refinement row 2 forbids; reachability survives only as a diagnosis, run after the closure has already refused
- Store the grain on an IR node Rejected because Adding a field moves the IR version, every project fingerprint and every golden, which spends the corpus's fingerprints for a derived view that costs nothing to compute; it is also the constraint the documents downstream are next tempted to break
- Infer cardinality from warehouse data Rejected because A heuristic is the weakest fact admitted into the closure, and the value of every proof built on top is exactly that fact; a dependency this compiler believes is one a person declared or the compiler composed from declarations
- Read SCD2 validity a second time inside the grain model Rejected because One body with two readings of the same semantic fact is the divergence this project has paid for before; the shared half moved down into the package and the mart guard now dispatches on it, keeping only the wording
- Compare routes by the names of the relationships they crossed Rejected because Names get both directions wrong at once — one relationship declared in both directions reads as two meanings and refuses falsely, and two routes onto one dependent column read as one meaning and prove falsely
- Return booleans from the closure and reconstruct the reason when a consumer needs it Rejected because Reconstructing a derivation from an answer is deriving it again, differently, in the place least able to check it; the proof tree and the case pinning both need the route, not the verdict
- Cache the closure Rejected because A memo keyed on a graph walk is where a deterministic walk stops being deterministic, and row 7 makes that a correctness question rather than a performance one; there is still no measurement to argue from
- Re-implement the mart's grain refusal on this substrate immediately Rejected because The substrate has no consumer until a planner exercises it, so moving a shipped refusal onto it now carries the whole of the observable-behaviour risk for none of the benefit; the first phase with a reason to touch the mart path is where the question is asked again

## 12. Questions torve recorded

- **Q-1.** Whether the grain representation can be reached without an IR version bump — whether the determinant representation rides existing nodes or adds one, which decides how much of the preserve-observable-behaviour requirement is mechanical. (settled by row 9)
- **Q-2.** Where the closure is cached, if anywhere. (settled by row 12)

## 13. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Reversing this after the documents built on it land invalidates their comparisons rather than merely changing this one.
- **Row 2.** This is the guarantee the whole sequence rests on and the one a planner is most tempted to break: SQL will happily produce the row, and the number is plausible and wrong.
- **Row 3.** The value of every proof built on top is exactly the weakest fact admitted here.
- **Row 4.** Not locked because the guardrail's fact may prove to be shaped for a mart question specifically, in which case execution extracts the shared half and logs the departure; that is the branch that happened, and row 10 records it.
- **Row 5.** Departing means finding a direction-carrying formulation that is not a relation over those three; the row forbids answering the question by reachability, which is why row 14's diagnosis on the refusal path does not weaken it.
- **Row 6.** Producing booleans now would mean re-deriving the reason later, from the answer.
- **Row 7.** The closure is a graph walk, which is where nondeterminism enters this codebase most easily, and its output is destined for evidence artifacts.
- **Row 8.** Decide it with the first phase that has a reason to touch the mart path, and log the decision.
- **Row 9.** Every document downstream inherits the constraint, and the first one to put itself on a node spends the whole corpus's fingerprints; proposed by execution, see `logs/T-0017.md`, entry 086.
- **Row 10.** row 4's second branch is the one that happened: the guardrail's version was shaped for a mart question — it took a via step and a step path and returned guardrail leaves — so the shared half moved down and the mart's historical leaf now dispatches on the anchor state, keeping only the wording; proposed by execution, see `logs/T-0017.md`, entry 087.
- **Row 11.** The proof tree and the case pinning both ask whether this is the same route, and the answer has to be one answer; proposed by execution, see `logs/T-0017.md`, entry 088.
- **Row 12.** row 7 makes a memo keyed on a graph walk a correctness question rather than a performance one, and there is still no measurement to argue from; proposed by execution, see `logs/T-0017.md`, entry 090.
- **Row 13.** Supersedes row 8. The substrate has no consumer until the planner design, so moving a shipped refusal onto it now carries the whole of the observable-behaviour risk for none of its benefit. Assumed rather than open because the question has been answered once and re-answering it needs a reason; proposed by execution, see `logs/T-0017.md`, entry 089. Cites row 8.
- **Row 14.** The obvious implementation — re-closing while admitting `one_to_many` in its declared direction — is near-dead code, because such a relationship joins on the target's foreign key rather than its own, so the target never unfolds. row 5 is unchanged: it forbids *answering* the rollup question by reachability. Proposed by execution, see `logs/T-0017.md`, entry 091.
- **Row 15.** The match over admitted directions is exhaustive with no fallthrough, so adding a member fails the type check at the one place that has to decide about it — the prose's claim enforced rather than restated; proposed by execution, see `logs/T-0017.md`, entry 092.
- **Row 16.** The relation holds one row per version per key, so the business key selects a set — the fact the historical-fanout guardrail already refuses on a mart's base entity, read about the entity rather than about a join onto it, which is what row 4 asks for. Locked for row 2's reason: it is a false proof, and a plausible wrong number is the failure this sequence exists to prevent. Proposed by execution, see `logs/T-0017.md`, entry 094.
- **Row 17.** The refusal section lists what refusals must *at minimum* distinguish, so adding to it is within the section rather than against it; proposed by execution, see `logs/T-0017.md`, entries 094 and 095.
- **Row 18.** The blocked-edge set is project-wide by design, so passing it through a refusal reports a relationship from an unrelated part of the graph as the blocker; and two anchors for one relationship are two readings of one join with no rule for choosing between them, so the context refuses rather than sorting and taking the first. Proposed by execution, see `logs/T-0017.md`, entry 095.
- **Row 19.** Supersedes row 11, whose narrower form is why it was wrong twice. Locked for row 11's reason, unchanged: the proof tree and the case pinning both ask whether this is the same route, and the answer has to be one answer. Proposed by execution, see `logs/T-0017.md`, entry 093. Cites row 11.
- **Row 20.** The composition rule stays registered and is now the one rule no basis names; a test pins that asymmetry so it does not read as a stale entry. Added by a later execution on 2026-09-10, see `logs/T-0041.md`.

This spec was moved from torve's `S-0017` at commit 2356858e; its amendments and execution landings stay in git there.
