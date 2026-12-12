# Spec 0055 — Multi-grain aggregate-then-join query planning

- **Status:** ✅ Complete
- **Scope:** design; change feat(planner). Moved from torve's `S-0055`.
- **Related:** none

---

## 1. Summary

Naively joining facts of different grains before aggregation is a primary source of silent
double counting.

```text
revenue  @ Order
shipping @ Order
quantity @ OrderItem
```

Requested by `customer.country`, a single joined relation at `OrderItem` grain duplicates
`revenue` and `shipping`. The query is nevertheless answerable:

```text
Order branch:      aggregate revenue, shipping -> Country
OrderItem branch:  aggregate quantity          -> Country
join branches at Country
```

This is **aggregate-then-join**, never join-then-hope.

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

### 5.1 Preconditions

Multi-grain planning is allowed only if every measure independently has a proof to the
requested result grain; each branch can be aggregated without using another branch's finer
grain; branch outputs have a proven common join key and result grain; joining branch
outputs does not reintroduce multiplicity; and null semantics for missing branch groups are
explicit.

If any condition is unknown, refuse.

### 5.2 Metric-partitioning

The planner groups requested measures by compatible semantic source plan. A partition is
not based only on identical entity names: measures may share a branch when the planner
proves that the joins required before aggregation preserve every measure in that branch.

The algorithm is deterministic and prefers a canonical minimal partition under documented
tie-breaking.

### 5.3 Branch-plan

Each branch starts at a source capable of representing its measures at their true grain;
performs only grain-preserving joins needed for dimensions and filters; applies conversions
required before aggregation; aggregates to the common requested grain; and emits one row
per result-grain key. Only then may branches be joined.

```text
Branch A
  Scan(Order); Join(Customer)   # preserving
  Aggregate Country: SUM(revenue), SUM(shipping)

Branch B
  Scan(OrderItem); Join(Order); Join(Customer)   # many_to_one, many_to_one
  Aggregate Country: SUM(quantity)

JoinAggregates(grain=Country, left=Branch A, right=Branch B)
```

### 5.4 Join-of-aggregate-branches

The join operator asserts that each input is unique at the common result grain. **That
uniqueness is structural from the preceding aggregate node, never inferred from warehouse
data.**

The initial implementation uses a deterministic full-outer semantic join so groups present
on only one side are not lost, with target-specific null handling defined explicitly.

### 5.5 Filters

Filters are dangerous because applying them at different branches can change meaning.
Initial rule: a filter may be pushed into a branch only if its referenced dimensions are
functionally available there without unsafe refinement; otherwise the request is refused
until cross-branch filter semantics are explicitly designed.

Do not duplicate a filter across branches merely because columns share a name.

### 5.6 Derived-metrics

Derived metrics spanning branches are computed **after** their operands reach the common
result grain:

```text
revenue_per_item = revenue / quantity
```

becomes `SUM(revenue@Order) / SUM(quantity@OrderItem)` at the requested result grain, not a
row-level expression before branch aggregation. Spec 0053's operand-preserving IR is
mandatory here.

### 5.7 Measure-classes-held-back

`DistinctCount`, `Snapshot` and `SemiAdditive` are not part of P1 unless their proof rules
are already implemented and independently sound. The planner must not generalize additive
branch planning to them by accident.

### 5.8 Cost-is-secondary-to-soundness

The first planner may generate redundant scans or subqueries. Optimization is a later
semantics-preserving pass over `SemanticPlan`. No optimization may merge branches before
aggregation unless it proves that doing so preserves all measure grains.

### 5.9 13a-phasing-restated

§13's precondition names Spec 0054 (phasing) (P-3), and Spec 0054 row 9 withdrew that phase — the text above
stays so the withdrawal is visible rather than tidied away, and this is the gate that
replaces it. **The precondition is what exists on `main` today:** Spec 0054 (phasing) (P-1) and P2 landed
(`SemanticPlan` beside `QueryPlan`; `UnreachableAtGrain.refusal_reason` carrying
proof-backed refusals), the parity suite keyed per request at 706 requests — 449 accepted,
257 refused — Spec 0053's `Ratio` minted, and Spec 0005's registry live through R009. Nothing
in that list is scheduled work, so the gate is met.

**P1 — two additive branches, shared dimensions, no filters.** Partition by owner (D11);
every requested dimension present on every branch by identity (D12) or the whole request
refuses (D4); each branch rendered as today's single-mart request; the results composed by
D9's join with D13's null semantics. `SemanticPlan` gains `JoinAggregates` and a branch
structure citing R010 (D14, D15); the parity generator is widened and its baseline
regenerated (D16); the dialect feature is declared and executed (D17); a corpus case is
written or case 001 gains an expectation (Spec 0056 row 5). This alone converts the request
`wide-marts.md` uses as its example of a refusal.

**P2 — filters, row policy and derived metrics across branches.** A filter is placed only
on branches whose mart carries its dimensions by identity, and otherwise the request is
refused (D5, D12). A cross-branch ratio is `SUM(num) / NULLIF(SUM(den), 0)` evaluated in
the wrapper above the join (D3) — the expression the lowering package already emits for
Cube. `order_by` and `limit` move to the composed statement, keeping Spec 0028 row 4's
clamping and its injection rules. The row policy must reach **every** branch; that is the
shape `audit_scans` already tests, and it is merge-blocking.

**Held back — `DistinctCount`, `Snapshot`, `SemiAdditive`** (§8, D8). Spec 0054 (phasing) (P-1)'s
`_plannable` guard already keeps a semi-additive measure out of `SemanticPlan`, so nothing
new is needed to keep them out here. This is also where Spec 0053 (phasing)'s two remaining
members finally get their lowering question answered, which is the dependency pointing
back the other way.

**Cube is untouched throughout.** It emits one cube per mart with no `joins`, and Spec 0065
D7 keeps cube-to-cube joins out. This is a planner capability, delivered through
`bloomery plan` and the Python port on the three dialects the render-only client speaks.

One documentation defect to fix in P1's docs move: `wide-marts.md` and the planner how-to
describe the refusal as the contract, which P1 changes, and they also cite a "capability
declaration" marking joins disabled by policy. No such declaration exists in the planner
package. The README planner sentence stays unpublished until the capability lands
(Spec 0058 row 2).

## 6. Tests

Mixed `Order`/`OrderItem` additive measures answered at a common coarser grain; each branch
independently proven; branch-join uniqueness asserted structurally; filters that cannot be
safely placed refused; derived metrics evaluated after operand rollup; held-back measure
classes still refused. Property tests should attempt to construct a partition that merges
two branches and assert the merge is refused without a preservation proof.

## 7. Docs

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 8. Out of scope

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 9. Risks

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 10. About

- **Status:** 🚧 In progress — §13a's P1 and P2 have both landed. P1: two or more
  additive branches, shared dimensions by provenance, no filters
  (`logs/T-0026.md` (`logs/T-0026.md`, in history)). P2: a filter and the row policy placed on every
  branch or the request refused, `order_by`/`limit` on the composed statement, and a ratio
  or `derived:` metric whose components live on different branches computed above the join
  (`logs/T-0027.md` (`logs/T-0027.md`, in history)). The held-back classes (§8, D8) are decided per
  class — all three stay out of branch planning, directly and as components (T-0027 D183;
  `DistinctCount`'s lowering is `logs/T-0028.md` (`logs/T-0028.md`, in history)) — and nothing further
  is scheduled. Depends on Spec 0054, complete.
- **Scope:** Answer requests containing measures from different origin grains by
  independently aggregating each safe branch to a common result grain and joining only
  after aggregation.
- **Related:** Spec 0053 — the
  operand-preserving derived-measure IR this document depends on absolutely.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

Not scheduled. The precondition is Spec 0054 being stable through at least P3, since branch
planning is single-measure planning applied N times plus a join — and if the single-measure
half is still moving, every branch inherits the movement.

## 13. Questions torve recorded

- **Q-1.** **Cross-branch filter semantics.** §6 refuses rather than defines them, deliberately, and the definition is a document of its own. (settled by Spec 0082 row 1)
- **Q-2.** **Full-outer join null semantics per target.** "Defined explicitly" is the requirement; what the definition *is* differs per engine and is not settled here. Both are answered elsewhere now, and the text above is kept unchanged so the movement is visible. The second is settled by D13 — one rule for every dialect rather than one per engine, which is what D9's composed join makes possible, and what §5's "defined explicitly" was asking for. The first is still a document of its own: P1 carries no filters at all, and §13a's P2 places one only where D12's identity test licenses it. (settled by row 18)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0055` at commit 2356858e; its amendments and execution landings stay in git there.
