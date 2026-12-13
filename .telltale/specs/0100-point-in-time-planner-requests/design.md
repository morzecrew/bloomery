# Spec 0100 — Point-in-time planner requests

- **Status:** 🚧 In progress — phase 1 (planner semantics on DuckDB) built; phase 2 (CLI, engines, docs) next
- **Scope:** A `MetricRequest` may name one instant, `valid_at`. Every dimension value the
  request reads through an `scd: type2` hop then comes from the version valid at that
  instant, rather than from the version the mart chose at build time. The planner answers
  by aggregating a branch to the hop's key, reading the type2 entity's versions at the
  instant, joining, and re-aggregating, so no unaggregated fact row is joined and S-0028/D-4
  and S-0055/D-10 hold as written. New public surface: the request field, an `Explanation`
  field, a plan node, an `AsOfState` member, rule R022, and a planner parameter naming the
  target that built the warehouse. No mart, IR, emitted artifact or `bloomery_ir_version`
  changes. Out of scope: bitemporal modelling, facts as of an instant, spec time, a default
  instant, one instant per group, currency translation at the instant, planner dialects
  beyond `duckdb`, `postgres` and `trino`.
- **Related:** [`src/bloomery/planner/`](../../../src/bloomery/planner/),
  [`src/bloomery/semantic/`](../../../src/bloomery/semantic/),
  [`src/bloomery/emit/lower/predicates.py`](../../../src/bloomery/emit/lower/predicates.py);
  Spec 0028 (planner contract), Spec 0040 (historical joins), Spec 0055 (branch composition),
  Spec 0071 (semantic plans), Spec 0073 (spec time), Spec 0080 (`reading: current`),
  Spec 0097 (binds).
- **Discussion:** github.com/morzecrew/bloomery/issues/440

---

## 1. Summary

`MetricRequest(..., valid_at=date(2024, 4, 1))` answers "revenue by customer segment, with
segment membership as it stood at 2024-04-01". The planner plans the request's metrics
grouped by each affected hop's key through MetricFlow as today, reads the type2 entity's
versions valid at the instant from the relation the warehouse's target built, LEFT joins,
and re-aggregates by the requested dimensions. A new rule, R022, licenses the version join;
R004, R020 and R011 cover the rest. A request whose metric cannot be re-aggregated, or whose
shape would read one attribute two ways, is refused with a `Fix:`.

## 2. Motivation

A mart holds one version of each historical hop per base row, chosen when the mart is
declared: the version valid at the fact's own date (`as_of:`) or the current one
(`reading: current`). No request can ask for the version valid at an instant of its own
choosing, which is what reproducing a reported number, a period close "as reported", an
audit, and a stored answer recomputed later all need. On the `scd2_as_of` specimen
(`tests/execution/test_as_of_join.py:47-60`: `c1` is `smb` until 2024-06-01 then
`enterprise`; `c2` is `smb` from 2023-05-02; orders `o1` c1 100.00 on 2024-03-10, `o2` c1
250.00 on 2024-09-20, `o3` c2 40.00 on 2024-07-04), `revenue by customer_segment` gives:

| Reading | `smb` | `enterprise` | NULL |
|---|---|---|---|
| mart `as_of: order_date` | 140.00 | 250.00 | |
| mart `reading: current` | 40.00 | 350.00 | |
| **wanted: valid at 2024-04-01** | **390.00** | | |
| **wanted: valid at 2023-03-01** | **350.00** | | **40.00** |

Spec 0040 left this to the planner, "reachable only once the join exists"; the join shipped,
but it reads a column of each fact row at build time.

## 3. Current state

- A `via:` hop onto a type2 entity declares `as_of: <base column>` or `reading: current`, or
  is refused as `HistoricalFanout` (`src/bloomery/marts/flatten.py:187-305`). The anchor
  lowers to `anchor >= valid_from AND (valid_to IS NULL OR anchor < valid_to)` through
  `as_of_conditions` (`src/bloomery/emit/lower/predicates.py:136-174`); `reading: current`
  lowers to `valid_to IS NULL`. The classification is `qualify_as_of` / `AsOfState`
  (`src/bloomery/semantic/historical.py:41-104`).
- `MetricRequest` has `metrics`, `dimensions`, `filters`, `time_grain`, `order_by`, `limit`
  (`src/bloomery/planner/request.py:350-365`). Before phase 1, nothing under
  `src/bloomery/planner/` read `as_of`, `valid_from`, `valid_to` or `SCDKind`; phase 1's
  `instant.py` is the one reader.
- The planner never joins unaggregated rows (S-0028/D-4, S-0055/D-10); `PreservingJoin` is
  kept out of `PlanNode` (`src/bloomery/semantic/plan.py:32-37, 779-785`). Its one join is
  the composed branch join over aggregates (`src/bloomery/planner/compose.py`, S-0055/D-9),
  licensed by R010.
- `valid_from` / `valid_to` are written by the target's snapshot machinery and are not
  entity columns (`src/bloomery/ir/nodes.py:155-174`). SQLMesh builds a type2 entity at its
  silver name; dbt builds it at `<silver_ns>.<entity>_snapshot`
  (`src/bloomery/emit/dbt/__init__.py:61-68`, `_entity_model` at `:1657-1667`). Both detect
  changes by column comparison, so the interval bounds are when a build observed a change.
- Rule ids run to R021 and are public and append-only (`src/bloomery/semantic/proof.py`,
  `pages/docs/how-to/use-the-cli.md:317`).

## 4. Goals / Non-goals

**Goals**

- One instant per request, applied to every type2 hop the request reads.
- Answers that conserve the total: a key with no version at the instant keeps its rows, in a
  NULL group.
- A proof for the new join, and a refusal with a `Fix:` for every shape the method cannot
  answer.

**Non-goals**

- Transaction time or bitemporal modelling: SCD2 carries one interval.
- Facts as of the instant: late rows, corrections and deletions are not undone.
- Spec time (S-0068/D-1, S-0073/D-1, D-2).
- A default or inferred instant: bloomery reads no clock, and a date to read history at is
  intent (S-0040).
- One instant per group ("segment at each month's end"): a different request shape.
- Currency translation at the instant: `convert` keeps the fact's own anchor.

## 5. Design

### 5.1 Semantics

With `valid_at = T`, every requested dimension and request filter that reads a mart column
flattened through a `via:` hop onto an `scd: type2` entity, or through later hops reached
from it, takes the version whose interval contains `T`:
`valid_from <= T AND (valid_to IS NULL OR T < valid_to)`. At a boundary the newer version
wins. A key with no version at `T` reads NULL for every attribute of that hop and keeps its
fact rows. Fact rows, measures, date roles, `time_grain`, unaffected dimensions, converted
amounts and the row policy are unchanged. A request with `T` that reads no type2 dimension
is answered exactly as without `T`, with one warning.

### 5.2 Method: aggregate to the key, read the versions, re-aggregate

1. **Branch.** For each affected hop, take the from-side key the mart already carries (the
   left half of `MartJoinIR.on`). Ask MetricFlow for the request's metrics grouped by the
   unaffected requested dimensions plus those keys, with the unaffected filters and the
   policy, and without `order_by`, `limit` or `valid_at`.
2. **Versions at `T`.** Read the type2 entity's relation filtered by `as_of_conditions(T, …)`,
   continuing along the mart's own join chain for attributes further down it.
3. **Join.** LEFT join the branch to the versions on the key.
4. **Re-aggregate.** Apply the affected filters, group by the requested dimensions, sum the
   additive measures, rebuild ratios from summed operands and compute computed metrics after
   their inputs, as `compose.py` already projects. `order_by` and `limit` apply here.

```sql
WITH branch_0 AS (
  -- MetricFlow, unchanged and opaque: revenue BY customer_id over the orders mart
),
customer_at AS (
  SELECT customer.customer_id, customer.segment
  FROM silver.customer AS customer
  WHERE ? >= customer.valid_from AND (customer.valid_to IS NULL OR ? < customer.valid_to)
)
SELECT customer_at.segment AS customer_segment, SUM(branch_0.revenue) AS revenue
FROM branch_0
LEFT JOIN customer_at ON branch_0.customer_id = customer_at.customer_id
GROUP BY customer_at.segment
```

### 5.3 The version relation

The planner is told which target built the warehouse, because the type2 relation's name
depends on it: the naming policy's silver relation for SQLMesh, `<silver_ns>.<entity>_snapshot`
for dbt. A request with `valid_at` that reads a type2 hop on a planner not told is refused
(`InvalidRequest`, naming the parameter). The lookup reads a silver relation, not a mart, so
a caller whose role reads only gold needs read access to it; the docs say so.

### 5.4 Refusals

Each names the request element that causes it and ends with a `Fix:`; the first wins.

1. `valid_at` not a `date` or `datetime`: `InvalidRequest`.
2. A metric the re-aggregation cannot carry (`distinct_count`, `semi_additive`,
   `cumulative`): `UnreachableAtGrain`, as S-0055/D-8 declines them for branches.
3. A metric whose own `filter:` or expression reads a type2-flattened column.
4. A date role whose `via` is a type2 hop.
5. A mart based on a type2 entity (`reading: current`): its rows are versions.
6. A request served by more than one mart.
7. An `any_of` filter mixing an affected and an unaffected dimension.

### 5.5 Proof

`qualify_as_of` gains `AsOfState.INSTANT`, admitted on the `AS_OF` basis and cited as R004
with `DECLARED` provenance. R022, *a relation unique at a historical entity's key keeps its
rows when it is left-joined to that entity read at one instant*, rests on the branch's
aggregate grouping by the key (structural, `DERIVED`), the R004 dependency at `T`, and a
`many_to_one` or `one_to_one` relationship (R002/R003). Re-aggregation is R020 over the
R004 dependency, R011 for sums, R012 for ratios, R014 for computed metrics. A new
`PlanNode`, `ReadVersions(entity, at, keys, attributes, proof)`, sits between the branch's
`Aggregate` and the re-aggregation; `SemanticPlan.check` rejects it without its proof. Its
fact names the instant: `{"source": "request.valid_at", "provenance": "declared",
"statement": "read at 2024-04-01T00:00:00"}`.

### 5.6 API

- `MetricRequest.valid_at: date | datetime | None = None`, appended last. Validated and
  normalized in `__post_init__`: a zoned `datetime` becomes its UTC wall clock, a naive one
  is read as UTC, a `date` becomes 00:00 UTC that day. `None` answers byte-identically to
  today.
- `Explanation.valid_at: datetime | None = None`, appended last, rendered as one extra line
  only when set.
- Under a `paramstyle` the instant is a bound parameter: `shape` is one value across
  instants, `fingerprint` changes. Inline it is a typed literal built as a sqlglot node.
- `bloomery explain --valid-at` (phase 2). Never `--as-of` (S-0073/D-2).

## 6. Tests

- **Unit:** request validation and normalization; branch requests carry no instant,
  `order_by` or `limit`; the no-type2 case is byte-identical plus one warning; binds keep
  `shape` across instants; `AsOfState.INSTANT`, R022 registered, `SemanticPlan.check`
  refuses `ReadVersions` without its proof; `Explanation.render()` exact strings.
- **Golden:** one pinned message per refusal.
- **Execution (DuckDB):** `tests/execution/test_planner_valid_at.py` on `scd2_as_of`: the
  table above, the boundary (2024-06-01: `enterprise` 350.00, `smb` 40.00), the miss
  (2023-03-01: NULL 40.00), a total of 390.00 at every instant, a filter on
  `customer_segment` at `T`, a ratio metric, a type1 attribute through the type2 hop. A
  sabotage test removes the interval predicate and must fail.
- **Phase 2:** PostgreSQL and Trino differential, bound and inline; property tests
  (determinism, conservation); fuzz draws an instant; a semantic-corpus case citing R022.

## 7. Out of scope

- **An overlap audit for type2 histories.** The lookup rests on non-overlapping intervals,
  the premise R004 already rests on for the mart join and `FxRates` states for rates. An
  overlap multiplies rows here as it does in the mart. A per-entity audit is a follow-up.
- **Admitting semi-additive and cumulative metrics.** They may compose per key; admitting
  them needs execution evidence first, as S-0055/D-8 required for branches.
- **A list of relations a plan reads, for grants.** Documented instead (5.3).

## 8. Risks

- **Read as "the truth at T".** The interval bounds are when a build observed a change
  (column comparison on both targets); the docs say so in the section's first paragraph.
- **A snapshot full refresh re-stamps intervals**, so a past answer is stable only while the
  history relation is append-only. The docs say so beside the semantics.
- **The wrong target named** reads a relation that does not exist; the engine refuses loudly.

## 9. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

## 10. Phasing

- **P1 — the semantics on DuckDB.** Request field and normalization, the planner parameter,
  the branch / versions / join / re-aggregate generator, `AsOfState.INSTANT`, R022,
  `ReadVersions`, `Explanation.valid_at`, every refusal with its golden, the DuckDB execution
  test with its sabotage. One PR.
- **P2 — reach and docs.** `bloomery explain --valid-at`, the PostgreSQL and Trino
  differential, property and fuzz extensions, the semantic-corpus case, the docs pages and
  `CHANGELOG.md`. One PR, after P1.
