# Spec 0082 — A metric's own filter crosses into a composed plan

- **Status:** ✅ Complete
- **Scope:** design; change feat(planner). Moved from torve's `S-0082`.
- **Related:** depends on Spec 0055, Spec 0071; informed by Spec 0054, Spec 0077

---

## 1. Summary

A request whose metrics live on different marts is planned as branches and composed (Spec 0055). A metric that carries its own `filter` is kept out of that path, and the request then fails with "metrics live on different grains", a message that never mentions the filter. The exclusion predates Spec 0071, which gave a `Filter` node the measures it restricts: a branch can now say that one metric is filtered and the others are not.

A metric's own filter is admitted into a composed plan. Each branch states it as a `Filter` scoped to that metric's measures, and MetricFlow renders it natively as the metric's definition already does. A request filter that only some branches carry stays refused, and the refusal now names the filter and the branches that lack it.

## 2. Motivation

Spec 0055 Q-1 left cross-branch filter semantics to a document of their own; §6 refuses rather than defines them. The reason for refusing a metric's own filter was that a branch's `Filter` said one thing about every measure beneath it (T-0027). Spec 0071 row 7 removed that: `Filter.measures` scopes a restriction, and `planner/semantic_plan.py` already emits scoped filters on the single-mart path. The composed path is the one place still refusing, and it refuses with the wrong reason.

## 3. Current state

`planner/coverage.py::_projected` returns nothing for a metric with a `filter`, and `_composable` requires every component unfiltered; such a request falls to `_split_refusal`, which raises `UnreachableAtGrain` naming grains. Request filters and the row policy must reach every branch by provenance (`_not_on_every_branch`). `semantic_plan.compose` builds each branch through `build`, which emits `_scoped_filters`. A metric's filter is a `where_sql_template` in the MetricFlow manifest, so the branch request needs no change. R019 compares restrictions across marts for ratios only.

## 4. Goals / Non-goals

**Goals**

- A request mixing a filtered metric and an unfiltered one across marts is planned, and its plan says which measure each filter restricts.
- A request the composed path still refuses says why, naming the filter.

**Non-goals**

- A request filter carried by only some branches. Spec 0055 row 4's explicit partial result is its own design.
- Filters reachable only through a join a branch mart does not flatten (Spec 0055 row 10).

## 5. Design

### 5.1 Admission

`_projected` and `_composable` stop excluding a metric's own filter. The composed plan carries the filter as a `Filter` whose `measures` are that metric's, per branch, so the explanation says what it restricts; the branch request to MetricFlow is unchanged, because the manifest already holds the filter as part of the metric. A ratio is still gated by R019, and a `derived:` metric's inputs keep each its own restriction, scoped the same way.

### 5.2 The-domain

The composed domain stays Spec 0055 row 18's union of branch keys. A group that exists only in a branch the filtered metric does not own reads NULL for it, and the explanation names the restriction per column.

### 5.3 The-refusal

A request refused because a request filter or the row policy does not reach every branch names the filter and the branches that lack it, instead of falling through to "different grains". The refusal class does not change.

## 6. Tests

- The two coverage tests that pin the refusal (`test_a_metric_with_its_own_restriction_declines_the_composed_path`, `test_a_component_carrying_its_own_restriction_declines_the_composed_path`) become admissions, with the plan's scoped filters asserted.
- An engine-tier test composes a filtered and an unfiltered metric across two marts and checks the numbers.
- The parity generator gains a filtered cross-mart shape, and its baseline records the conversion.
- A request filter missing from one branch is refused, naming the filter and the branch.

## 7. Docs

`concepts/wide-marts.md` and the planner how-to say a metric's own filter crosses branches, and what still refuses.

## 8. Out of scope

- Partial results for a request filter on some branches.
- R019-style checks for `derived:` inputs restricted differently.

## 9. Risks

- Planner only: no IR, fingerprint or artifact moves, but the parity baseline changes class for the new shape, which is a licensed conversion (Spec 0054 row 11).
- The composed path with a filter is not yet exercised on the engine tier; phase 1's engine test is the first.

## 10. Alternatives

- Keep refusing, with a truthful message Rejected because the obstacle the refusal existed for is gone since Spec 0071, and the branch SQL already renders the filter

## 11. Questions torve recorded

- **Q-1.** Should a `derived:` metric whose inputs carry different restrictions be refused, as R019 refuses the ratio case, on both the single-mart and the composed path? (settled by row 4)

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** the refusal existed because a branch filter spoke for every measure beneath it; Spec 0071 row 7 scoped filters to measures. Cites Spec 0055 row 8, Spec 0071 row 7.
- **Row 2.** Spec 0055 row 18 fixed the union domain for composed plans; a filter does not change what a key is. Cites Spec 0055 row 18.
- **Row 3.** `_split_refusal` answered "different grains" for a request whose grains were fine and whose filter was the problem.
- **Row 4.** row 2 admits differently restricted metrics side by side because each column names its own restriction; a derived metric folds its inputs into one number, which has one row set to explain — the case R019 already refuses for a ratio. Cites row 2, Spec 0077 (the)-refusal-is-the-product.

## 13. Phasing

- **P1 — A metric's own filter is composed, scoped to its measures.** `_projected` and `_composable` admit a metric's own filter; the composed plan carries scoped `Filter` nodes; the two refusal tests become admissions; an engine-tier composed test with a filtered metric; the parity generator gains a filtered cross-mart shape and the baseline its conversion. Implements Spec 0055 A-2, the amendment of D-8. Settles row 1 and row 2. Scope: `src/bloomery/planner/**`, `tests/unit/test_planner/**`, `tests/engines/test_branch_join_engines.py`. Acceptance: `uv run pytest tests/unit/test_planner -q`.
- **P2 — The composed refusal names the filter.** A request filter or row policy missing from a branch is refused naming the filter and the branches. Settles row 3. Scope: `src/bloomery/planner/coverage.py`, `tests/unit/test_planner/test_coverage.py`. Acceptance: `uv run pytest tests/unit/test_planner/test_coverage.py -q`. Waits on P1.
- **P3 — The docs say what crosses branches.** `concepts/wide-marts.md` and the planner how-to describe composed filters and what still refuses. Scope: `pages/docs/concepts/wide-marts.md`, `pages/docs/how-to/**`. Acceptance: `uv run pytest tests/unit/test_docs_floor.py tests/unit/test_docs_snippets.py -q`. Waits on P1, P4.
- **P4 — A derived metric over disagreeing restrictions is refused.** A `derived:` metric whose inputs carry different restrictions is refused with R019's `operands_disagree` on the single-mart path and on the composed path, naming each input and its restriction; a derived metric whose inputs agree is admitted as before. Waits on phase 1 because the composed path admits a metric's own filter there. Settles row 4. Scope: `src/bloomery/semantic/additivity.py`, `src/bloomery/semantic/proof.py`, `src/bloomery/planner/**`, `tests/unit/test_semantic/**`, `tests/unit/test_planner/**`. Acceptance: `uv run pytest tests/unit/test_semantic tests/unit/test_planner -q`. Waits on P1.

This spec was moved from torve's `S-0082` at commit 2356858e; its amendments and execution landings stay in git there.
