# Spec 0005 — Semantic proof IR and closed-world checking

- **Status:** ✅ Complete
- **Scope:** design; change feat(semantic). Moved from torve's `S-0005`.
- **Related:** informed by Spec 0001

---

## 1. Summary

Acceptance is a positive derivation rather than the absence of a violation: unknown is
not safe, and capability grows by adding proof rules instead of weakening guardrails.

A semantic operation is admitted only when the compiler can construct a finite derivation
from facts that were declared or mechanically implied, and that derivation is a value the
planner holds and a consumer can read — not a side effect of nothing having objected.
Every leaf names where its fact came from, and two of the five provenances may never
close an obligation however good the guess behind them. A refusal names the smallest
obligation it could not close and claims nothing about impossibility. Two of the design's
three phases have landed; what is left is the explain surface rendering the derivations
the planner already holds.

## 2. Motivation

A guardrail answers by raising or staying silent, so the whole of the evidence that a
project is safe is that nothing objected. That is enough to refuse a wrongly shaped spec
and not enough to say why an accepted plan is correct, and the difference shows up in
three places at once: an author asking why a metric was refused gets a message rather
than a derivation, a release that widens capability cannot state what it widened, and a
fact read from a foreign artifact has no grade, so a guess and a declaration close an
obligation identically. Stating acceptance positively fixes all three in one move,
because a derivation names its rule, its premises and its leaves, and a leaf that may
not close anything is visible as such.

## 3. Current state

Measured against `main` at f0434979 (2026-09-24, after #170 and #176). All three phases have
landed.

**The vocabulary and the proofs** were there before this document was accepted:
`src/bloomery/semantic/proof.py` carries `Provenance` (whose `closes` property is the one place
the safety line is drawn), `Proof`, `Refutation`, `Obligation`, `SemanticFact`,
`SemanticJudgement`, `EvidenceGrade` and the `RULES` registry, R001 through R019;
`closure.py`, `additivity.py` and `denomination.py` express the rollup, additivity and
conversion answers as proofs; `planner/semantic_plan.py` builds them and `planner/coverage.py`
reads them, so every answered request carries its derivation.

**The reading surface landed in #170** (T-0033 on its second attempt — the review tier caught a
second `query.semantic` read against the one-read guard in `tests/unit/test_semantic/test_plan.py`,
and the revision bound the plan once — and T-0034 on its first). `bloomery explain` renders the
derivation beside the evidence in the text output (`render.render_derivation`, deepest premise
first, each step naming its rule) and carries it as `derivation` in the JSON output, one
document per proof against stable rule identifiers. `pages/docs/concepts/what-bloomery-proves.md`
says what a closed derivation is and which provenances may never close one;
`pages/docs/how-to/use-the-cli.md` shows the rendered block, which reproduces the command byte
for byte. The two rounds the review leg minted (T-0050, T-0052) changed nothing and recorded
why; T-0052 left the one thing open: no test pins that block against the command, and the pin
belongs in `tests/unit/test_docs_snippets.py`, a file no phase of this document names.

Of the seven rules the design names, six are minted; explicit unit conversion is not, because
nothing in the spec language declares a unit. The corpus is twelve cases under
`tests/fixtures/semantic_corpus/`.

## 4. Goals / Non-goals

**Goals**

Finish the reading half of the design: the derivation a plan already carries becomes
something an author and a continuous-integration run can both read, in the numbered form
this document shows and in the canonical encoding, against rule identifiers that are a
contract rather than a label. Carry every decision the source document graded into a form
a minted contract inherits, with the area each one governs read from the tree.

**Non-goals**

Deleting a guardrail. Widening what the compiler accepts — the explain surface changes no
request's outcome, which is what keeps the parity assertions meaningful. Minting the
seventh rule, which has no premise and no case and therefore nothing to convert; the
question of whether it is ever minted is left open rather than answered by building it.
Re-grading what the source document graded: every row below carries the grade it was
given.

## 5. Design

### 5.1 The-closed-world-contract

The semantic checker returns a proof or a refusal, never a boolean. A proof carries
the semantic result and the derivation that admitted it:

```python
@dataclass(frozen=True, slots=True)
class Proof:
    rule: RuleId
    premises: tuple["Proof", ...]
    facts: tuple[SemanticFactRef, ...]
    conclusion: SemanticJudgement
```

A judgement reads like `AdditiveRollup(measure=shipping, from=Order,
to=CustomerCountry)`. A refusal carries structured failed obligations and
remediation where it is known.

The rules the design names are entity-key determination, relationship preservation,
transitive functional dependency, additive rollup, explicit unit conversion,
qualified as-of join, and derived ratio reconstruction. Each is named, documented,
deterministic and independently testable, which is what makes "which rule admitted
this?" a question with an answer.

### 5.2 Provenance-of-facts

Every leaf identifies where its fact came from, and the vocabulary is closed at five
members:

- `Declared` — authored directly in a spec;
- `Derived` — mechanically implied by declared facts;
- `ImportedVerified` — read from a machine-readable external artifact under a
  documented exact rule;
- `InferredHeuristic` — never sufficient for a correctness proof;
- `Unknown` — never sufficient.

The last two exist so a diagnostic can say there is a fact here and it is not one I
may use. That distinction is worth more than their absence and worth nothing at all
if either can close an obligation, which is why the line is drawn in one place rather
than at each call site.

### 5.3 Closed-world-monotonicity

The release property, when specs are unchanged and no prior rule is found unsound:

```text
SafeQueries(N) ⊆ SafeQueries(N+1)
```

Capability grows by adding sound derivations, and a new rule ships with positive and
adversarial tests showing the boundary it admits. If a rule already accepted is
discovered unsound, correctness wins: the change is breaking and is documented
explicitly rather than narrowed quietly.

### 5.4 Refutations

A refusal identifies the smallest failed obligation available, and says what it found
instead of what it required:

```text
Cannot prove shipping by item_sku.

Required:
  preserve shipping@Order while grouping by Item.sku

Found:
  Order -> OrderItem is one_to_many

Reason:
  the path refines the measure grain and may duplicate shipping
```

A refutation is not a formal proof of impossibility. It states that there is no
permitted derivation under the current rule set, and the wording must not claim more.

### 5.5 The-explain-surface

`bloomery explain` renders the same proof objects the planner consumes. No separate
prose-only explanation engine reconstructs the reasoning from the final SQL, because
a reconstruction can be wrong in exactly the way the derivation exists to prevent:
it agrees with the answer without resting on it.

```text
PROVEN revenue by customer.country

1. revenue originates at Order
2. Order.customer_id -> Customer is many_to_one
3. Customer -> country is functionally determined
4. revenue is additive across Order
5. therefore Order -> CustomerCountry is a safe rollup
```

Machine-readable output is available for continuous integration and tooling, against
stable rule identifiers.

This is the half still outstanding, and the reason it waited is recorded rather than
inferred: when the vocabulary landed, the planner consulted the semantic package
nowhere, so there was no proof for the surface to render and the first phase said so
in `logs/T-0020.md`. The planner holds proofs now, which removes the reason.

### 5.6 Guardrails-are-kept

Existing guardrails remain valid, and migration proceeds by expressing current safety
decisions as proof obligations and refutations where practical — **not by deleting
guardrails first**. A guardrail deleted in favour of a rule that turns out narrower is
a silently accepted unsafe project, and the parity assertions are what make the two
comparable at all.

The mart compiler keeps its aggregate error mechanism throughout while internally
consuming shared semantic facts. The additive obligation is the shape this asks for,
built and kept: it expresses a decision a guardrail already makes, converts no corpus
case by construction, and the guardrail stayed.

### 5.7 Determinism-of-proofs

A proof tree is a compiler output held for evidence, so the determinism contract
applies without exception: canonical premise order, stable rule identifiers, no memory
addresses, no timestamps, no arbitrary graph traversal order. Equivalent authored
ordering produces equivalent proof serialization. Premises and facts are sorted on
construction rather than trusted in arrival order, because a graph walk is what
produces them and this codebase's determinism failures have always entered through
iteration order.

## 6. Tests

`tests/unit/test_semantic/test_proof.py` is the vocabulary's test and the largest single
piece of evidence for the rows below: provenance closure, a proof resting on nothing,
canonical premise order, serialization that carries nothing process-dependent, the
registry's uniqueness and append-only discipline, and the parity between the proof and
the boolean answer it expresses. `tests/unit/test_semantic/test_closure.py` and
`test_additivity.py` cover the rollup's two questions;
`tests/unit/test_semantic/test_denomination.py` covers the conversion obligation.
`tests/unit/test_determinism_guard.py` runs the proof and the semantic plan across hash
seeds. `tests/execution/test_semantic_corpus.py` runs the twelve cases and pins each
outcome against the rule identifier that produced it.

What the remaining phase owes: a test that the rendered derivation is the proof the plan
holds rather than a second account of it, a test that the machine-readable form names
stable rule identifiers, and the assertion that no request changes outcome because the
surface was added.

## 7. Docs

`pages/docs/concepts/what-bloomery-proves.md` is where the derivation belongs as a
concept, and `pages/docs/how-to/use-the-cli.md` is where the new section of `explain`
output is shown. Both are snippet-checked, so a rendered example in either is executed
rather than transcribed.

## 8. Out of scope

The planner's own prose safety notes, which belong to the documents that specified the
explanation surface and its fixed strings; this design adds a derivation beside them
rather than replacing them. The import path that reads facts from a foreign artifact,
which was built against row 1 and retired. The plan optimization pass row 9 governs, which
does not exist and which no phase here builds.

## 9. Risks

A rendered derivation is a surface, and a surface is pinned by tests and by documentation
snippets the moment it ships; getting the shape wrong is expensive to correct afterwards.
The mitigation is that the shape is already written down and already tested — `Proof.render`
and `Proof.serialize` exist and are exercised — so the phase is a wiring change against a
settled form rather than a design of one.

row 4 is a release discipline nothing in the code can enforce, so it is graded `ASSUMED` and
will stay unmeasured until a release-time comparison exists. row 9 governs an area with no
implementation, so it is a lock over an empty pass: it convicts the first optimization that
merges aggregate branches, and until one is written it measures nothing.

## 10. Provenance

Carried across from `rfcs/0039-semantic-proof-ir.md`, corpus number 0039, third in
the semantic-correctness sequence, status *in progress* in `rfcs/INDEX.md`. The rows
row 1 through row 9 below are rows 1 through 9 of that document's decision table, each
with the grade it was given there; the `paths` on every row are read from the working
tree on 2026-09-18 and were not part of the source document, which declared areas in
task files rather than in the table.

Two phases have landed:

- the vocabulary, provenance, and the rollup answer expressed in them, in #81
  (`8c2eee45`), with the execution record in `logs/T-0020.md`;
- the two measure rules R011 and R012 with four corpus cases as their evidence, in
  #92 (`654d93e6`), with the execution record in `logs/T-0029.md`. The task file for
  that landing, `tasks/T-0029.json`, is where the source document's rows first
  declared areas, and those declarations are the starting point for the `paths` below.

What execution proposed and the source table never accepted is deliberately not folded
in. Row 7 was proposed closed — a proof is built on demand and never retained — and row
8 was proposed closed as append-only, by the discipline the decision tables themselves
use; both rows are carried at `OPEN`, because the grade is the author's to change and an
unaccepted proposal recorded as settled would launder it. The proposals are named in
each row's rationale so a reader meets the evidence rather than re-deriving it.

The seventh rule of the core contract is unbuilt and has no phase. The document that
owned the bug corpus has retired, so no new case can name the rule; that leaves the
question open rather than answered, which is Q-1.

## 11. Alternatives

- A boolean `is_safe` as the primary internal representation Rejected because It discards the derivation, so every consumer downstream — the explain surface, the per-case rule pinning the bug corpus needs, a refusal's smallest failed obligation — has to reconstruct it from the answer. Reconstruction after the fact is how a prose-only explanation engine gets written, which the explain surface refuses by name.
- Deleting a guardrail once a proof rule covers the same ground Rejected because A guardrail deleted in favour of a rule that turns out narrower is a silently accepted unsafe project. The order is fixed instead: express the decision as an obligation first, keep the guardrail, and let the parity assertions make the two comparable.
- One monolithic checker that returns a proof tree Rejected because It passes the same tests and cannot answer which rule admitted a given acceptance, which the bug corpus requires of every case it pins.
- A prose-only explanation engine that reconstructs the reasoning from the final SQL Rejected because The reasoning would agree with the answer without resting on it, which is precisely the failure a positive derivation exists to prevent; the explanation and the admission would drift with nothing able to notice.

## 12. Questions torve recorded

- **Q-1.** Whether explicit unit conversion is ever minted as a rule. It is the last of the seven the core contract names and the only one unbuilt: nothing in the spec language declares a unit, no case in the bug corpus names the rule, and the document that owned the corpus has retired, so no new case will. A rule with no premise and nothing to convert is the monolithic-checker failure row 5 exists to catch, so building it to complete the list would be a fixture written for a rule rather than a rule written for a failure. Either the spec language gains units and the rule follows, or the core contract names six rules and says why. (settled by row 10)

## 13. Invariants

- **I-1.** The same specs produce byte-identical proof and semantic-plan serializations across processes and hash seeds Governs `src/bloomery/semantic/proof.py`, `src/bloomery/planner/semantic_plan.py`. Checked by `uv run pytest tests/unit/test_determinism_guard.py -q`.

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** This is the sequence's whole safety posture stated as a rule, and the retired import path was built against it — reversing it there would let a guessed fact from a foreign artifact close a correctness proof, which is the failure that document existed to prevent.
- **Row 2.** Reconstruction after the fact is how a prose-only explanation engine gets written, which the explain surface refuses by name; the additive obligation is the worked case, where returning the grain refusal unchanged is what lets a caller send an author to the right question instead of to one verdict covering two.
- **Row 3.** Migration order, not sentiment. The additive obligation is the shape in practice: it expresses a decision the additivity guardrail already makes, converts no corpus case by construction, and the guardrail stayed.
- **Row 4.** Not `LOCKED` because the property is a release discipline rather than a compiler invariant: nothing in the code can enforce it, so grading it `LOCKED` would make a halt routine over something only review can check.
- **Row 5.** The registry stands at nineteen entries with nothing superseded, and the independently testable half is the weaker one: most identifiers are produced by a single mapping from a dependency basis, so the property is asserted structurally rather than by a test per rule exercising the shape it admits.
- **Row 6.** Locked rather than assumed because a proof tree is evidence, a graph walk produces it, and this codebase's determinism failures have always entered through iteration order.
- **Row 7.** Execution proposed closing this as built on demand and never retained, in `logs/T-0020.md`: nothing is stored on the project representation, so the stated risk is zero by construction rather than by measurement. The source table never accepted the proposal, so the row is carried at the grade it was given. The tree has since moved halfway on its own — a semantic plan does carry the proofs of the request it answers — which is the measurement the row asked for arriving from a different direction.
- **Row 8.** Execution proposed closing this as append-only, by the same discipline the decision tables use — an identifier is never reused and never silently repointed, a split mints new ones, and the old entry stays in the registry marked superseded and naming its replacements, with a test that makes a removed entry fail rather than disappear (`logs/T-0020.md`). The registry currently holds nothing superseded, so the discipline is written and untested against a real split; the row is carried at the grade the source table gave it.
- **Row 9.** Inherited twice and built neither time, and transferred here when the second document holding it retired. A merge is legal exactly when it can derive that the aggregate it produces is the one the detail would have produced, which is this design's subject rather than the rollup mart's. It gates no phase here: it transfers on to whatever document builds a plan optimization pass, and that document owes the property test in its own tests. The paths name where such a pass would land and where the branch join's existing authorization already lives; no pass exists today, so the lock convicts the first one written.
- **Row 10.** Nothing in the spec language declares a unit and no corpus case names the rule, so building it would be a fixture written for a rule rather than a rule written for a failure, which row 5 exists to catch. Spec 0066 keeps unit conversion a non-goal.

## 15. Phasing

- **P1 — The explain surface renders the derivation.** `bloomery explain` prints the SQL, the planner's prose explanation and the evidence-grade tally, and no derivation — so the one thing a closed-world checker can say that a guardrail cannot is the one thing the command does not say. The values are already there: a semantic plan carries the proofs of the request it answers, and the vocabulary already renders itself in the numbered form this design shows and serializes itself canonically, with neither renderer reached from outside the semantic package's own tests. This phase wires them to the surface. The human output gains the derivation beside the evidence it already prints, deepest premise first, each step naming the rule that admitted it; the machine-readable output carries the same derivation against stable rule identifiers, so a continuous-integration run can assert on the reasoning rather than on the answer. No request changes outcome and no guardrail is deleted, which is what keeps the parity assertions meaningful and what makes this a reading change rather than a capability one. The planner's prose safety notes stay as they are — they belong to the documents that specified them — and the derivation stands beside them rather than replacing them. Scope: `src/bloomery/cli/render.py`, `src/bloomery/cli/__init__.py`, `tests/unit/test_cli.py`. Acceptance: `uv run pytest tests/unit/test_cli.py -q`; `uv run mypy src`.
- **P2 — The documentation shows a derivation.** The concept page says what the compiler proves and the command page shows what `explain` prints, and both were written while the answer was the absence of a complaint. Once the derivation is on the surface they are the two places a reader meets it before they meet the code: the concept page gains the difference between a guardrail that stayed silent and a proof that closed, including the provenances that may never close one, and the command page gains the rendered derivation as an executed example rather than a transcribed one. Both pages are snippet-checked, which is what makes the example a claim the suite can refuse; the phase is separate from the wiring because a page that documents a surface can only be written once the surface exists, and because the two touch nothing in common. Scope: `pages/docs/concepts/what-bloomery-proves.md`, `pages/docs/how-to/use-the-cli.md`. Acceptance: `uv run pytest tests/unit/test_docs_snippets.py tests/unit/test_docs_floor.py -q`. Waits on P1.

This spec was moved from torve's `S-0005` at commit 2356858e; its amendments and execution landings stay in git there.
