# Spec 0070 — Consumer-declared evidence strictness

- **Status:** ✅ Complete
- **Scope:** design; change feat(semantic). Moved from torve's `S-0070`.
- **Related:** none

---

## 1. Summary

Spec 0005 sets a floor: unknown is not safe, and a semantic operation is accepted only on a
finite derivation. That floor is global, and it admits three provenances that close an
obligation — `DECLARED`, `DERIVED` and `IMPORTED_VERIFIED` — treating them alike once they
have closed it.

For most marts that is right. For some the distinction is the whole point. A finance mart
that feeds a statutory report wants every measure's additivity and unit *declared*, not
derived from a default and not read out of somebody else's manifest; an exploration mart
wants whatever compiles.

Today there is no way to say which kind you are. This RFC lets a consumer declare a minimum:

```yaml
marts:
  - name: statutory_revenue
    requires_evidence: locked      # declared premises only
```

and refuses at compile time when a measure it reads rests on something weaker.

## 2. Motivation

**One floor cannot serve two audiences.** Raising the global floor to satisfy the strictest
mart breaks every exploratory project; leaving it where it is means the strict mart has no
way to be strict. The property is per-consumer and is currently expressible nowhere.

**The distinction the corpus makes about itself, it does not make about specs.** Every
decision table in this directory grades its rows `LOCKED`, `ASSUMED` or `OPEN`, because the
difference between a settled decision and a working assumption is worth writing down. A
project's assertions have the same shape and no consumer can act on it.

**`Provenance` is already recorded and nothing consumes the distinction.** `closes` is a
boolean over five members: a `DECLARED` fact and a `DERIVED` one are indistinguishable to
every caller once both have closed an obligation. The information is there and is spent.

**An inferred fact is invisible at the point it matters.** When a measure's additivity comes
from a default rather than a declaration, nothing downstream can tell. The number is produced
with the same confidence either way, and the first signal that a default was wrong is a
reconciliation failure in a report.

## 3. Current state

`GuardrailError.from_collected` aggregates violations, and a violation is binary: the check
passed or it did not. There is no consumer-side requirement to compare a premise against.

`Provenance` in `semantic/proof.py` has five members ordered by trust — `DECLARED`,
`DERIVED`, `IMPORTED_VERIFIED`, `INFERRED_HEURISTIC`, `UNKNOWN` — and one derived property,
`closes`, allowlisting the first three. That is the fact-level vocabulary this document
coarsens; it does not need a second one.

Spec 0053 has landed: a measure's value, origin grain, aggregation class and unit are
consolidated, `Additivity` is closed at six members, and `additivity: additive` is checked
rather than trusted. The node whose facts would carry a grade therefore exists, which is
what makes this schedulable now rather than blocked.

The `check` command of Spec 0057 is where such a refusal is worth the most: a CI gate that
fails when a strict mart's premises weaken is exactly the shape of that command.

## 4. Goals / Non-goals

**Goals**

**Goals**

- A mart or an exposure declares the weakest premise it will accept, and a violation is a
  compile-time refusal naming the measure, the fact and where the fact came from.
- Absence of the annotation reproduces today's behaviour exactly.
- The grade of a fact is derived from `Provenance`, never declared: an author cannot label a
  guess as declared.
- `explain` renders the grade alongside the fact, so the requirement is inspectable before it
  is enforced.

**Non-goals**

- **Raising or lowering Spec 0005's floor.** This sits strictly above it. A project that fails
  the floor fails regardless of any annotation here.
- **A second provenance vocabulary.** The grades are a projection of `Provenance`, not a
  parallel scale; D7 fixes the mapping so the two cannot drift.
- **Grading data quality.** This is about how a *semantic fact* was obtained, not about
  whether rows are good. Spec 0033's quality machinery is unrelated and stays so.
- **A trust score.** Ordered states, no arithmetic, nothing summed or averaged.
- **Per-column requirements.** The annotation is on the consumer, and it applies to every
  measure that consumer reads.

## 5. Design

### 5.1 The-grades-and-what-they-project-from

Applied to a semantic fact — an additivity class, a unit, a grain, a functional dependency:

| Grade | `Provenance` | Meaning |
|---|---|---|
| `LOCKED` | `DECLARED` | The author declared it in a spec. |
| `ASSUMED` | `DERIVED`, `IMPORTED_VERIFIED` | Obtained mechanically — a default, an inference from a type, a propagation through a proof rule, or an exact read of an external artifact. Sound under Spec 0005 and not authored here. |
| `OPEN` | `INFERRED_HEURISTIC`, `UNKNOWN` | Does not close an obligation, so under Spec 0005's floor it does not compile at all. The grade exists so the three states are total. |

**The grade is derived, never written.** A spec cannot assert that its additivity is
`LOCKED`; it becomes `LOCKED` by being declared. Letting an author write the grade would make
it a second, unchecked claim about a claim — which is the failure mode the whole idea exists
to remove.

`IMPORTED_VERIFIED` landing in `ASSUMED` is the one placement worth arguing about, and D8
records that it is not settled: a fact read from a dbt manifest under an exact rule is not
authored *here*, which is what a statutory mart is asking about — but it was authored
somewhere, by someone, which is what the word "declared" means to a reader.

### 5.2 The-annotation

`requires_evidence: locked | assumed` on a mart, and on an exposure under Spec 0063. Default
is `assumed`, which is what every project does today. There is no `open` requirement: it
would mean "accept anything", which is the absence of the annotation.

An exposure's requirement applies transitively to the marts and metrics it names. A dashboard
declaring `locked` makes the requirement of everything it reads, which is the point — the
strictness belongs to the consumer, and the consumer is often not the mart.

### 5.3 The-refusal

Collected through the existing aggregate mechanism, so a project sees every violation at once
rather than one per run. The message names four things: the consumer, the measure, the fact,
and how the fact was obtained.

> `statutory_revenue` requires `locked`; measure `net_revenue` has `ASSUMED` additivity,
> derived by default from aggregation class `sum`. Declare it on the measure to satisfy this.

The last clause matters. A refusal that does not say what to write is a refusal a team works
around by deleting the annotation.

## 6. Tests

- **The default is invisible.** A project with no `requires_evidence` compiles byte-identically
  to the pre-change tree. Every existing fixture is this test.
- **A declared fact satisfies `locked`.** Declare additivity explicitly; the strict mart
  compiles.
- **A derived fact does not.** Remove the declaration, leaving the compiler to default it; the
  same mart is refused, and the message names the measure and the derivation.
- **The grade cannot be forged.** A spec attempting to write a grade on a fact is refused as
  an unknown field, not honoured.
- **Every `Provenance` member has a grade.** A member added to that enum without a row in
  §5.1's table fails, rather than defaulting into one — the same reasoning `_CLOSING`'s
  allowlist already uses.
- **Transitivity holds.** An exposure requiring `locked` refuses when a metric two hops down
  rests on a derived fact, and names the metric rather than the exposure.
- **Violations aggregate.** Three violations produce one error listing three, consistent with
  `GuardrailError.from_collected`.

## 7. Docs

`pages/docs/concepts/` — one section on evidence grades, sited with the semantic material.
The worked example is a finance mart, because that is the case that makes the feature
obviously worth having, and the counter-example is an exploration mart that should not adopt
it.

## 8. Out of scope

- A fourth grade splitting a proof-rule derivation from a default. Both are `DERIVED` today
  and telling them apart needs a distinction `Provenance` does not draw; adding one is a
  change to Spec 0005's enum, not to this document.
- Requirements on anything but measures. Dimensions and joins have facts too; measures are
  where the wrong number comes from.

## 9. Risks

- **A blanket `locked` becomes a chore and then a deletion.** A team that annotates every mart
  strictly will hit a wall of declarations, and the cheapest fix is removing the annotation —
  which loses the guarantee silently. The docs must argue for using it on few marts.
- **`ASSUMED` reads like a criticism and is not.** A mechanically derived fact is sound under
  Spec 0005; the grade records where it came from, not whether it is right. Wording that
  implies doubt will push teams to declare things they have not thought about, producing
  `LOCKED` facts that are worse than the defaults they replaced.
- **Two vocabularies, one word.** `LOCKED` on a decision row and `LOCKED` on a fact are
  related but not identical, and a reader moving between the RFC corpus and a refusal message
  may conflate them. Reusing the words is still right — inventing a second three-state scale
  would be worse — and the docs should say the two are analogous rather than the same.
- **A projection can drift from what it projects.** §5.1's table is a second place `Provenance`
  is enumerated. The test that every member has a grade is what keeps the two together, and it
  is the one test in §6 that must not be dropped as ritual.

## 10. About

- **Status:** ✅ Complete — and **kept in this directory as the root of a live sequence**,
  which `INDEX.md` explains: Spec 0075
  argues *in* this document's vocabulary rather than merely citing it — the grade a consumer
  reads, `requires_evidence`, rows 16 and 17 by number — so retiring this would leave that one
  unreadable. It retires with 0070. §12's P1 has landed: `EvidenceGrade`, its total derivation
  from Spec 0005's `Provenance`, and `bloomery explain`
  rendering a grade beside every fact (`logs/T-0031.md` (`logs/T-0031.md`, in history)). Nothing is
  required and nothing is refused, which is what P1 is: the grades become visible before
  there is a way to demand them. D8 is settled there — `IMPORTED_VERIFIED` grades
  `ASSUMED` — and revisits when Spec 0057 (phasing) (P-2) gives that provenance a producer. **P2 has landed**
  (`requires_evidence` on marts, `InsufficientEvidence`, and rows 14-17 —
  `logs/T-0040.md` (`logs/T-0040.md`, in history)); **P3 has landed** (`requires_evidence` on an exposure, applied
  transitively to the marts it names and to every mart carrying a metric it names —
  `logs/T-0054.md` (`logs/T-0054.md`, in history)), which completes §12 — with **rows 19-21**: the
  quantifier P3 chose over the marts beneath an exposure, the skip that keeps a
  doubly-strict column to one refusal, and the two message templates the second consumer
  needed. **Row 18 records that row 16's condition is discharged**:
  Spec 0075 (phasing) (P-1) gave the grade a producer, so the requirement P2 shipped is no longer one no
  project can fail — while row 9's trigger, which needs the *provenance* produced, has not
  fired. Execution's findings and the rows it proposes are
  in the same log; nothing below has been amended to agree with what was built. **§§5.2,
  5.3 and 7 describe the annotation, its refusal and its worked example** — P2's, and
  §5.3's example in particular describes a refusal the compiler cannot produce, which
  row 15 records and supersedes rather than editing the prose away. **Rows 9-13 record accepted execution decisions** — 9 supersedes 8, and the rest
  record what P1 had to decide that §12 did not settle.
- **Scope:** A minimum evidence grade a mart or an exposure may require of the facts its
  measures rest on, refused at compile time. The `LOCKED` / `ASSUMED` / `OPEN` vocabulary the
  RFC corpus already uses for decisions, applied to spec assertions. One annotation on two
  spec kinds, one classification pass, one refusal. No SELECT changes.
- **Related:** [`src/bloomery/errors.py`](src/bloomery/errors.py)
  (`GuardrailError.from_collected`),
  [`src/bloomery/semantic/proof.py`](src/bloomery/semantic/proof.py) (`Provenance`),
  [`src/bloomery/cli/__init__.py`](src/bloomery/cli/__init__.py) (`explain`),
  Spec 0053 (measure semantic types and additivity — the facts being graded, landed),
  Spec 0005 (closed-world checking — the global floor this sits above),
  Spec 0057 (`check` — where the refusal is most useful),
  Spec 0063 (exposures — the second place an annotation lands),
  Spec 0064 (declared source freshness — the same declaring-half pattern).
- **Origin:** The observation that this corpus grades its own decisions three ways and grades
  a project's assertions not at all. A `LOCKED` decision and an `ASSUMED` one are treated
  differently by every reader of an RFC; a declared additivity and an inferred one are treated
  identically by the compiler at the point a consumer would care.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

**P1** — grade derivation from `Provenance` and `explain` rendering it. No requirement, no
refusal: the grades become visible first, which is what tells a team whether the feature is
worth adopting.

**P2** — `requires_evidence` on marts, the refusal, and the aggregate message.

**P3** — the same annotation on exposures under Spec 0063, with transitivity.

P1 is worth landing alone and is close to free: Spec 0053 has consolidated the facts and
Spec 0005 already carries the provenance, so a project can see how much of its semantics is
declared and how much is defaulted, which is a useful number nobody currently has.

## 13. Questions torve recorded

- **Q-1.** Whether `requires_evidence` belongs on the mart, the exposure, or the project with per-consumer overrides. The exposure is the truest owner and the mart is where authors will look first. (settled by row 6)
- **Q-2.** Whether a fact declared in an imported project counts as `LOCKED` locally, or drops a grade on crossing a project boundary under Spec 0002 — the same question D8 asks of `IMPORTED_VERIFIED`, arriving from the other direction. (settled by Spec 0085 row 2)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0070` at commit 2356858e; its amendments and execution landings stay in git there.
