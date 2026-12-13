# Spec 0101 — An empty count answers zero

- **Status:** ✅ Complete — phase 1 built
- **Scope:** A projected `count` or `count_distinct` metric, cumulative or not, answers `0`,
  not `NULL`, wherever it counts no rows, on every planner path: a single mart, a composition of marts, and a
  request with `valid_at`. The planner wraps the metric's projection in the outermost SELECT in
  `COALESCE(..., 0)`. It does this after MetricFlow, compose or instant has rendered the
  statement and before binds are spelled, so non-count plans keep their text byte for byte.
  The only contract change is the value of such a column. No IR, mart, emitted artifact or
  semantic manifest changes. Out of scope: adding groups (the planner adds none; a group appears
  only when a requested metric or an offset input reaches it), a count read as the input of
  a ratio or derived metric, and MetricFlow consumers of the
  emitted manifest, who still read `NULL`.
- **Related:** [`src/bloomery/planner/metricflow_planner.py`](../../../src/bloomery/planner/metricflow_planner.py),
  [`src/bloomery/planner/compose.py`](../../../src/bloomery/planner/compose.py),
  [`src/bloomery/planner/instant.py`](../../../src/bloomery/planner/instant.py);
  Spec 0028 (planner contract), Spec 0050 (offsets and `fill_nulls_with`), Spec 0055 (branch
  composition), Spec 0097 (binds), Spec 0100 (`valid_at`).
- **Discussion:** github.com/morzecrew/bloomery/issues/446

---

## 1. Summary

`MetricRequest(metrics=("order_count",), filters=(<matches nothing>,))` answers `0`, as SQL's
own `COUNT` does over no rows, rather than `NULL`. The same holds for `count_distinct`, for a
count beside other metrics, for a count in a composed statement, and for a `count` with
`valid_at` (which refuses a `count_distinct`, S-0100/D-6). A `sum`, `min` or `max` over no rows
keeps `NULL`. A ratio or derived metric is not coalesced: it answers what its expression gives
over its inputs, and a count read as an input is not changed, so an offset's missing prior
period stays `NULL`.

## 2. Motivation

A count of nothing is 0. A consumer that writes `WHERE order_count = 0`, or adds the value
into a total, gets the wrong answer from `NULL`. Measured on DuckDB, using `scd2_as_of` plus
the four aggregations and the filter `customer_segment eq nobody`:

| Metric | `agg` | plain | `valid_at=2024-06-01` |
|---|---|---|---|
| `order_count` | `count` | `NULL` | `NULL` |
| `buyer_count` | `count_distinct` | `0` | refused (S-0100/D-6) |
| `revenue` | `sum` | `NULL` | `NULL` |
| `biggest_order` | `max` | `NULL` | `NULL` |

The two counts disagree with each other. MetricFlow lowers a `count` measure to
`SUM(CASE WHEN <expr> IS NOT NULL THEN 1 ELSE 0 END)`, and `SUM` over no rows is `NULL`. A
`count_distinct` stays `COUNT(DISTINCT <expr>)`, which is `0`.

## 3. Current state

- **Plain path:** the planner returns MetricFlow's statement text as rendered
  (`MetricFlowPlanner.plan`, `metricflow_planner.py`). The count is projected in the outermost
  SELECT as `SUM(...) AS <name>`, or as `SUM(__<name>) AS <name>` over a subquery when the
  request groups.
- **Composed path:** `compose.compose` embeds each branch's MetricFlow text as a CTE, unchanged,
  and builds the outer SELECT itself (`compose._projection`). Each measure is projected from
  its branch, so after a `LEFT JOIN` it is `NULL` for a group that branch does not have: the
  "NULL measures" of S-0055/D-13. This spec makes that value `0` for a count. The group still
  surfaces, and S-0055/D-18's key domain and left joins do not change.
- **Point-in-time path:** `instant.instant` re-aggregates the branch, with a count's rollup
  `SUM(branch.<name>)` (`instant._ROLLUP`). Over no rows that is `NULL` too, and #445 kept it so,
  to match the plain path.
- All three paths pass the finished text to `_spelled`, which turns bind markers into the
  caller's placeholders token by token, without re-rendering the statement
  (`filters.Binds.spelled`).

## 4. Goals / Non-goals

**Goals**

- A projected `count` or `count_distinct` metric is never `NULL` on any path.
- A non-count plan keeps its SQL, `fingerprint` and `shape` byte for byte.

**Non-goals**

- **Adding groups.** The planner adds no group of its own. A group appears only when a
  requested metric, or an offset input MetricFlow joins, reaches it; a count with no rows
  there reads `0`. Producing a `0` row for every possible group needs a domain of groups to
  join against (a time spine, a dimension spine), and that is a different question.
- **Changing the emitted manifest.** See §5.2.

## 5. Design

### 5.1 Where the zero goes

`_zeroed(sql, *, dialect, aliases)` in `metricflow_planner.py` takes the finished statement
and the output aliases of the projected count metrics. It tokenizes the statement with the
dialect's own tokenizer, as `Binds.spelled` does, and finds the outermost SELECT: the first
`SELECT` at parenthesis depth 0. A CTE body and a subquery are both inside parentheses. It
splits that SELECT's list at depth-0 commas, up to its depth-0 `FROM`. Each item whose output
name is in `aliases` becomes `COALESCE(<item's expression>, 0) AS <alias>`. The output name is
the identifier after `AS`, or the bare column when there is no alias. The rest of the text is
copied unchanged.

The planner calls it on all three paths, immediately before `_spelled`. `aliases` are the
`sql_alias` of each `ColumnDescriptor` whose metric's `agg` is `count` or `count_distinct`.
With no such alias, it returns `sql` unchanged without tokenizing.

An alias that the outermost SELECT does not project is a planner bug, because the descriptors
were built from the same request. `_zeroed` raises `PlannerError` rather than return a
statement that silently skipped the column.

`ORDER BY <alias>` keeps working, because the alias is unchanged. It now orders the zero as
`0`.

### 5.2 Why not `fill_nulls_with`

MetricFlow's `fill_nulls_with: 0` on the count's input measure produces the same `COALESCE` on
the plain path. It is rejected for two reasons:

- **It fills offset gaps.** Measured on `period_over_period`, with a `count` and a derived
  `current - prior` whose `prior` is offset one year: MetricFlow renders the prior input as
  `COALESCE(MAX(subq.prior), 0)`, so a year with no prior data answers `current - 0`. Spec 0050
  left `fill_nulls_with` out because "defaulting it silently is the wrong answer" for exactly
  that gap.
- **It does not reach `valid_at`.** The point-in-time rollup is bloomery's own SQL over the
  branch, so that path would need a second mechanism anyway.

The manifest the planner hydrates is the one the MetricFlow emitter ships, so changing it would
also change every MetricFlow consumer's answer. This spec leaves the manifest alone. The planner
and a direct MetricFlow query of the emitted manifest therefore disagree on exactly one value:
an empty count.

## 6. Tests

- **Execution** (`tests/execution/test_planner_empty_count.py`): `scd2_as_of`, with a count,
  a distinct count and a max added beside the sum, on DuckDB under a filter that matches
  nothing:
  - both counts answer `0`, and the sum and max answer `NULL`;
  - the count answers `0` with `valid_at` too, including at an instant before any version,
    and the distinct count is refused there (S-0100/D-6), so it has nothing to zero;
  - with dimensions, a group no row reaches is absent;
  - on `cross_mart_branches`, a tier the orders branch has no row for answers `0` for its
    count, and an empty ungrouped composition answers `0` for both counts;
  - a derived offset over a count keeps `NULL` for its missing prior period, and in the
    months only the offset reaches, the projected count reads `0` while the derived value
    stays `NULL` (row 2).
  With `_zeroed` disabled, exactly the five zero assertions fail.
- **Engines** (`tests/engines/test_planner_valid_at_engines.py`): the empty count, plain and
  at an instant, answers `0` on PostgreSQL 16 and Trino 483, inline and bound.
- **Unit** (`tests/unit/test_planner/test_zeroed.py`): real statements, planned on DuckDB,
  PostgreSQL and Trino, wrap exactly their projected counts: grouped with `ORDER BY` and
  `LIMIT`, beside a ratio, composed, at an instant, and a cumulative count. Then `_zeroed`
  against hand-written statements:
  - MetricFlow's shapes, ungrouped and grouped with `ORDER BY` on the count;
  - a CTE-headed statement;
  - a bare-column projection;
  - a quoted alias;
  - a comma and a `FROM` inside a string;
  - `SELECT DISTINCT`;
  - an alias it cannot find, which must raise.
- **Regression:** the planner parity sweep plans every accepted count request in the
  corpus through `_zeroed` without a raise, and no golden moves.

## 7. Out of scope

- **Empty groups, and the MetricFlow manifest.** See §4 and §5.2.
- **Cube.** Its count measures are rendered by Cube, not by this planner.

## 8. Risks

- **The splice assumes a single outermost SELECT.** A `UNION` at depth 0 would have two. No path
  renders one today, and `_zeroed` raises if a requested alias is not found, so a new shape
  fails loudly rather than answering `NULL`.
- **Consumers that tested for `NULL`.** This is a behaviour change. It is in the CHANGELOG, and
  in the how-to where the planner's answers are described.

## 9. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

## 10. Phasing

- **P1 — Zero on every path.** `_zeroed`, its three call sites, the tests in §6, the how-to and
  the CHANGELOG. Settles every row.
