# Spec 0058 — Soundness positioning and the claims the docs may make

- **Status:** ✅ Complete
- **Scope:** design; change docs(None). Moved from torve's `S-0058`.
- **Related:** none

---

## 1. Summary

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 2. Motivation

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 3. Current state

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 4. Goals / Non-goals

**Goals**

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

**Non-goals**

_Stated with the goals above; the RFC did not separate them._

## 5. Design

### 5.1 The-core-claim

> bloomery does not prove that source data or business definitions are true. It proves that
> generated representations and accepted query plans preserve the semantics declared to
> bloomery, under a finite set of documented rules.

Short form:

> bloomery does not prove truth. It proves preservation of declared semantics.

### 5.2 The-planner-claim

Once RFCs 0039–0041 land:

> If bloomery returns a semantic query plan, every multiplicity-changing operation in that
> plan is justified by declared or mechanically derived semantic facts and a documented
> inference rule. If bloomery cannot construct that derivation, it refuses the request.

This is a stronger and more testable promise than "correct analytics", and it is false
before the capability exists — which is why §6 forbids publishing it early.

### 5.3 Representation-versus-answerability

The docs must draw this distinction explicitly, because the two look contradictory to a
reader who has not seen it stated:

**Representation safety** — a mart or emitted relation must not expose a measure in a shape
where ordinary downstream aggregation silently changes its declared meaning.

**Query answerability** — a request may still be answerable when bloomery can construct a
safe plan that preserves each measure at its origin grain until the correct aggregation
point.

```text
An order-level shipping measure is unsafe when repeated into an order-item mart. The same
measure may be safely answered by customer country when bloomery can aggregate from Order
to Country through grain-preserving relationships.
```

### 5.4 The-closed-world-statement

To the semantic and planner reference:

> Unknown is not safe. bloomery does not use heuristic schema inference as evidence of
> correctness. New capabilities are added by introducing explicit proof rules for
> additional safe operations.

### 5.5 The-target-engine-boundary

> SQLMesh, dbt, MetricFlow, Cube and the SQL dialects are compilation or execution targets.
> Their ability to generate executable SQL is not itself a bloomery correctness proof.
> Semantic acceptance happens before target lowering.

The list is adjusted to the actual supported integrations at publication time.

### 5.6 What-bloomery-explicitly-does-not-prove

Documentation must state that bloomery cannot establish: correctness of source values;
truth of authored business definitions; undeclared business constraints; data-dependent
cardinality unless represented by a runtime audit; correctness of arbitrary custom code
outside the semantic contract; semantic facts inferred only heuristically from SQL.

### 5.7 Readme-positioning

The current description is *"Entity-first spec compiler — declarative specs in, SQLMesh,
dbt and Cube artifacts out, byte-for-byte the same every time."* Its suggested evolution:

```text
bloomery is an entity-first semantic compiler. It turns declarative business semantics into
deterministic analytics artifacts and refuses representations or query plans it cannot
prove preserve declared grain, aggregation, unit, temporal, and relationship semantics.
```

After proof planning is production-ready, one further sentence may be added:

```text
For supported requests, bloomery derives a target-independent semantic plan before lowering
it to SQL or downstream semantic and runtime targets.
```

**Do not publish the second sentence before the capability exists.**

### 5.8 The-documentation-test

Every correctness statement in README must answer: what exact property is proven; from
which declared facts; at compile time or at run time; and what remains outside the
guarantee. A claim that cannot answer all four is rewritten.

## 6. Tests

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 7. Docs

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 8. Out of scope

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 9. Risks

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 10. About

- **Status:** 🚧 In progress — §11's first half has landed. §1, §3, §4, §5 and §6 are
  written, on `pages/docs/concepts/what-bloomery-proves.md`, with §1's short form and the
  positioning sentence in the README; D7 is answered by a gate rather than an owner, and
  D6 is decided for now and stays live. **§2 and §7's second sentence are not published**,
  which is D2 doing its job: `planner/semantic_plan.py` returns `None` for a derived,
  cumulative, semi-additive or mixed-restriction request and `QueryPlan.semantic` is
  optional, so bloomery answers requests it constructs no derivation for and §2's second
  sentence is false today. The document stays whole until they land (`INDEX.md` — retire
  whole, never in part). Execution's findings and the rows it proposes are in
  `logs/T-0036.md` (`logs/T-0036.md`, in history); nothing below has been amended to agree with what
  was built. A **documentation** decision, not a code change; it binds what README and the
  reference pages may assert once proof-producing semantics land.
  Spec 0005 is recommended first, since the strong form of the
  claim is only true once proofs exist.
- **Scope:** The precise correctness claim bloomery makes, the representation-versus-
  answerability distinction the docs must draw, and the boundary around what is *not*
  proven. Arrived as `DOC-0001` in the semantic-correctness pack and is numbered into the
  corpus here, because "what the project may claim" is a decision with consequences and the
  corpus is where decisions with consequences live.
- **Related:** [`README.md`](README.md) — the current one-line description;
  [`pages/docs/concepts/guardrails.md`](pages/docs/concepts/guardrails.md);
  Spec 0018 (project foundations, retired).
- **Purpose:** Avoid both under-selling the compiler as "just artifact generation" and
  over-claiming that bloomery proves business truth.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

§1, §3, §4, §5 and §6 may be written as soon as this is accepted: they describe what is
already true. §2 and §7's second sentence wait on the capability, and D2 is what holds them
back.

## 13. Questions torve recorded

- **Q-1.** **Whether the determinism claim moves or stays.** The current description leads with byte-identical output, which is true, shipped, and the thing users can check today. The proposed replacement leads with semantics and drops it. (settled by row 6)
- **Q-2.** **Who owns the "supported integrations" list in §5** so it does not go stale on the next target. (settled by row 7)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0058` at commit 2356858e; its amendments and execution landings stay in git there.
