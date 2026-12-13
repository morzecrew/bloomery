# Plan a metric request

You have compiled specs and a built mart, and you want SQL that answers "revenue by
month for these countries" — correct at the requested grain, refused when it cannot be.
The planner turns a structured `MetricRequest` into a `QueryPlan`: SQL text plus
metadata, rendered by an embedded MetricFlow that never executes anything. For a
runnable end-to-end script see
[`examples/quickstart/run.py`](https://github.com/morzecrew/bloomery/tree/main/examples/quickstart);
the [wide-marts](../concepts/wide-marts.md) page explains why requests are served from
marts with no join before an aggregate.

## Build the IR and the planner

The planner works on the compiled IR, not on specs, and gets its manifests through a
hydrator — an in-process LRU that rebuilds (or loads caller-supplied bytes) whenever
the specs, the bloomery version, or the MetricFlow version change:

```python
from bloomery import LruManifestHydrator, MetricFlowPlanner, build_project_ir
from bloomery.naming import DefaultNaming

ir = build_project_ir(project, catalog=catalog)

naming = DefaultNaming()
planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming)
```

Two wiring rules:

- `naming` must be the policy the artifacts were emitted with — it shapes the gold
  relation names in the SQL, the refusals, and the explanations.
- Build the planner once and reuse it: the hydrator's cache is what makes repeated
  planning cheap. If you persist manifests yourself, pass `fetch_l2=` to the hydrator;
  a `None` return falls back to rebuilding from the IR. Store what you return under the
  key you were handed — bytes are cached under that key unexamined, so a loosely keyed
  store serves another project's manifest until eviction.
- In a service, "reuse it" means *across threads*, and both objects are safe to share.
  What stays yours: `fetch_l2` is called concurrently, so it must be thread-safe, and
  concurrent misses of the same cold key each call it — duplicate work on a cold key,
  never a wrong answer. See [Thread safety](../reference/api.md#thread-safety) for the
  full contract and what it does not promise.

## Make a request

A request is structured data — metrics, dimensions, typed filters, a time grain,
ordering, a limit. There is no SQL string anywhere a caller could inject into:

```python
from bloomery import MetricRequest, Op, OrderSpec, Predicate, TimeGrain

request = MetricRequest(
    metrics=("revenue",),
    dimensions=("country", "ordered_day"),
    filters=(Predicate(dimension="country", op=Op.IN, values=("FR", "DE")),),
    time_grain=TimeGrain.MONTH,
    order_by=(OrderSpec(field="revenue", direction="desc"),),
    limit=100,
)
plan = planner.plan(ir, request, dialect="duckdb")
```

Structural rules, enforced at construction with `InvalidRequest`: at least one metric,
no duplicates, `order_by` only over requested members, `limit >= 1`, and filter
operator/value arity coherence. Float filter values are accepted and normalized to
`Decimal(str(value))` at the boundary — no float ever reaches the rendered SQL, and
non-finite values (`NaN`/`Infinity`, float or string form) are refused with
`InvalidLiteral`. `time_grain` re-buckets every date-role dimension in the request —
here `ordered_day` with `TimeGrain.MONTH` groups by the `ordered_month` bucket column.

### Filters are CNF clauses

`filters` is an implicit AND across clauses; each clause is a single `Predicate` or one
`AnyOf` disjunction group — exactly one level of OR, which covers every filter a BI UI
builds ("carrier in [DHL, UPS] **and** (region = EU **or** region = UK)"):

```python
from bloomery import AnyOf, Op, Predicate

filters = (
    Predicate("carrier", Op.IN, ("DHL", "UPS")),
    AnyOf((Predicate("region", Op.EQ, ("EU",)), Predicate("region", Op.EQ, ("UK",)))),
)
```

The operators are `eq`, `ne`, `gt`, `gte`, `lt`, `lte`, `in`, `not_in`, `is_null`,
`like`, and `ilike`. Three worth knowing:

- `is_null` takes exactly one bool — `(True,)` renders `IS NULL`, `(False,)` renders
  `IS NOT NULL`.
- `like`/`ilike` (case-sensitive / case-insensitive) take one or more SQL `LIKE`
  *patterns* with OR semantics. Wildcards are yours: write `%needle%` for a substring
  match, and escape literal `%`/`_`/`\` as `\%`/`\_`/`\\` (a pattern ending in an
  unpaired `\` is refused). There is no auto-wrapping.
- Ranges compose from `gte` + `lte` as two clauses — there is no `between` operator.

Each clause renders as its own `WHERE` constraint; an `AnyOf` group is always
parenthesized, so a disjunction can never leak past a row policy.

### The JSON front door

If your filters arrive as a Mongo-flavoured JSON document (`$and`/`$or`/`$not`,
field maps, `$eq $neq $gt $gte $lt $lte $in $nin $null $like $ilike`),
`bloomery.planner.parse_filter_json` turns it into clauses, *normalizing before
refusing* — De Morgan push-down, complement inversion (`$not $eq` → `ne`), then CNF
distribution with a clause cap:

```python
from bloomery.planner import parse_filter_json

clauses = parse_filter_json(
    {"carrier": {"$in": ["DHL", "UPS"]}, "$or": [{"region": "EU"}, {"region": "UK"}]}
)
request = MetricRequest(metrics=("revenue",), filters=clauses)
```

Scalars are the `$eq` shortcut, arrays the `$in` shortcut, and `null` means
`is_null: true`. What cannot cross is refused *after normalization* with a typed
`UnsupportedFilter` carrying a stable `.reason` code from the closed list
`bloomery.planner.KNOWN_UNSUPPORTED` — a reviewed gap, never drift. A **malformed**
document is a different class: a non-mapping payload, a field map of the wrong shape, an
unknown `$op`, an operand of the wrong type — these are `InvalidRequest`, because a
schema error is not a reviewed refusal and never enters the closed list.
`parse_sort_json` and `parse_page_json` ship alongside and split the same way (sort is
direction-only; pagination is limit-only — a well-formed non-default nulls placement, a
non-zero offset, and cursors are refused rather than silently dropped, while a
malformed `nulls`, `limit`, or `offset` value is `InvalidRequest`).

## What comes back

`QueryPlan` is the planner's whole product:

| Field | What it carries |
|---|---|
| `sql` | The rendered SQL text — a complete statement on the requested dialect. By default filter values are inlined as escaped literals, so [execute it with no parameters](#executing-the-sql); with a `paramstyle`, each value is a placeholder instead ([bind the values](#bind-the-values)) |
| `columns` | Self-describing output envelope: one `ColumnDescriptor(name, type, role)` per output column, in bloomery names (`ordered_month`, never MetricFlow's internal names) |
| `mart` | The serving mart's logical name — the first of `marts` |
| `marts` | Every mart the plan read: one name, or one per branch when the measures span grains |
| `warnings` | Non-fatal notices: a clamped `limit`, a `time_grain` with nothing to apply to, a `valid_at` that reads no `scd: type2` dimension |
| `explanation` | Deterministic provenance — `explanation.render()` gives the human-readable block |
| `params` | The bound values as `(name, value)` pairs in placeholder order, named `p1`, `p2`, …; empty unless you passed a `paramstyle` |
| `fingerprint` | Identifies the query, its values included: identical requests over identical specs give the same value, so a result cache keys on it together with the data's freshness |
| `shape` | `sha256(sql)` alone: under a `paramstyle`, requests that differ only in their values share it, so a prepared-statement or plan cache keys on it. Inline, it equals `fingerprint` |
| `semantic` | The derivation: what bloomery decided to compute, and the rule authorizing each step |

### Executing the SQL

`plan.sql` needs no parameters, and for some drivers an empty parameter set is not the same
as none. psycopg reads placeholders only when it is given parameters: `execute(plan.sql)`
sends the text as written, while `execute(plan.sql, {})` reads the `%` in a filter's
`LIKE 'con%'` as a placeholder and refuses the statement. Call your driver's parameterless
form, or plan with a `paramstyle` and pass `plan.params`.

Inline, the fingerprint is `sha256(sql)`, and the literals are part of that text: two
requests that differ only in a filter value get different fingerprints, which is what
makes it safe as a result-cache key.

### Bind the values

Pass `paramstyle` to have every request filter value and the row policy's value bound
instead of inlined. It is one of PEP 249's five styles, the one your driver reads:

| `paramstyle` | Placeholder | Pass |
|---|---|---|
| `qmark` | `?` | `[value for _, value in plan.params]` |
| `numeric` | `:1` | the same list |
| `named` | `:p1` | `dict(plan.params)` |
| `format` | `%s` | the list |
| `pyformat` | `%(p1)s` | `dict(plan.params)` |

```python
plan = planner.plan(ir, request, dialect="postgres", paramstyle="pyformat")
rows = connection.execute(plan.sql, dict(plan.params)).fetchall()  # psycopg
```

Each value is the Python value of its dimension's type: a `datetime.date` for a date, a
naive `datetime` for a timestamp, a `Decimal` for a decimal, and `int`, `bool` or `str`
otherwise, so the driver types the bind as the column it is compared with. A timestamp
dimension holds the UTC wall clock, so a zoned value, such as `"2024-03-05T11:00:00+02:00"`,
is converted to it (`09:00`), bound or inline. A LIKE pattern
binds whole, with its `ESCAPE '\'` left in the text. A metric's own `filter:` and the
`LIMIT` stay in the text. Under `format` and `pyformat`, every `%` already in the text,
such as a metric filter's, is doubled, because the driver reads each one.

Under a `paramstyle`, the values are out of the text, so `sql` is the same for requests
that differ only in their values. `shape` is its digest, the key for a prepared statement;
`fingerprint` still covers the values, so a result cache keyed on it never serves one
filter's rows for another.

The explanation is generated from the plan, never from a model — every number ships
with how it was computed:

```text
revenue
  mart:     gold.mart_orders (grain: order)
  measure:  revenue = SUM(amount)
            [additive — SUM]
  filters:  country in ('FR', 'DE')
  policy:   not applied
```

### Reading the derivation back

`plan.semantic` is always there. It is a short pipeline of nodes, and
`render()` prints it in execution order:

```text
Scan(sales @ sale)
  -> Filter(none)
    -> Aggregate(revenue : sale -> sale by sold_day)
      -> Offset(revenue_yoy.prior = revenue 1 year earlier over sold_day)
        -> Compute(revenue_yoy = current - prior where current = revenue, prior = revenue)
          -> Project(sold_day, revenue_yoy)
```

Each node that makes a semantic claim carries a proof, and a plan whose claiming nodes do
not is invalid rather than merely unexplained — so a plan you can read is one whose every
claim closed. `plan.semantic.proofs` walks them, branches included, and
`plan.semantic.serialize()` gives canonical JSON if you want to keep one.

**It is not what produced the SQL.** bloomery decides what to compute and states it; the
query is rendered alongside. Read the plan as evidence about the answer, not as the
machinery that generated it.

## Refusals

The planner answers correctly or refuses with a typed error — never guesses. All
planner errors subclass `PlannerError`; the first failure wins (they are not batched).
The three you will design UX around:

`UnknownMember` — a name that does not exist, with a closest match:

```text
unknown metric 'revenu'; did you mean 'revenue'?
```

`UnreachableAtGrain` — the request cannot be served at the grain it asks for:

```text
metric 'order_count' (grain: order) is served by no mart — no mart lists it as a measure.
  Define a mart at grain 'order' carrying it.
```

Measures that span grains are not automatically a refusal. Where every requested
dimension is the same dimension on every mart involved, the planner aggregates each
measure on its own mart and joins the results — `marts` then names each one and the
explanation prints a `branch:` line per mart:

```text
shipping_count, line_discount
  branch:   gold.mart_order_items (grain: order_item)
  branch:   gold.mart_orders (grain: order)
  measure:  shipping_count = COUNT(order_id)
            [additive — COUNT]
  measure:  line_discount = SUM(discount)
            [additive — SUM]
  filters:  (none)
  policy:   not applied
```

Filters, the row policy, `order_by` and `limit` all work on such a request. A filter and
the policy are placed on **every** branch in that branch's own spelling of the dimension;
one a branch cannot evaluate refuses the whole request, because a restriction applied to
half the answer returns a number rather than an error. The refusal names the filter or
policy and the marts that cannot apply it:

```text
filter `region = 'EU'` does not reach every branch: customers cannot apply it.
```

The ordering and the limit apply to the joined result, so a limit is a limit on rows you
get back and not on rows one branch contributed.

A metric's own `filter:` is admitted: it restricts only its own measure, on the branch
that owns it, and that measure's line in the explanation says so —
`[additive — COUNT (restricted to region eq ['EU'])]`. A group the filter leaves empty
reads 0 for a count and NULL for any other aggregation, while other branches still
report it.

A metric whose components span the marts — a ratio, or a `derived:` expression — is
computed once above the join, over operands each branch aggregated, with its inputs' own
filters named on its column. Three shapes stay refused: a component that itself needs
two marts, a derived input read at a time offset, and a `derived:` metric whose inputs
are restricted differently (`RatioOperandsDisagree`, R019 `operands_disagree`, naming
each input and its restriction) — refused on a single mart too.

Where it cannot prove a request safe, it refuses with the conflict named — including the
case where both marts carry a column of the same name and mean different things by it. See
[wide-marts](../concepts/wide-marts.md#cross-grain-requests-are-aggregated-first-or-refused).

`AmbiguousDimension` — an unqualified bucket where the mart has several date roles:

```text
'month' has roles ['ordered', 'shipped']. Use 'ordered_month' or 'shipped_month'.
```

The remaining refusals: `InvalidRequest` (structural problems, raised at request
construction or planning), `FilterTypeMismatch` (a filter value whose type contradicts
the dimension's column type — refused before any SQL renders), and the
`UnsupportedFilter` family — the closed query-vocabulary list (set relations,
hierarchy operators, `$regex`, over-cap CNF expansions, non-invertible negations,
non-finite literals, non-default sort-nulls, offset/cursor paging), each with a
stable `.reason` in `bloomery.planner.KNOWN_UNSUPPORTED`. See
[Errors](../reference/errors.md).

## Scope rows with a policy

Row-level scoping is a typed filter, not a predicate string. Deciding *whose* policy
applies is your upstream concern; the planner takes the value and renders it through
the same escaping pipeline as every other filter, prepended to the user's filters:

```python
from bloomery import Op, RowPolicy

plan = planner.plan(
    ir,
    MetricRequest(metrics=("revenue",), dimensions=("ordered_month",)),
    dialect="duckdb",
    policy=RowPolicy(dimension="country", op=Op.EQ, value="FR"),
)
```

The rendered predicate reaches every scan of the mart relation, and
`explanation.render()` reports `policy:   applied` — the plan itself records that
scoping happened.

## Read history at one instant

A mart reads an `scd: type2` dimension one way, fixed when it was built: as of each fact's
own date (`as_of:`) or current (`reading: current`); see
[Historical dimensions need an anchor](../concepts/wide-marts.md#historical-dimensions-need-an-anchor).
An order then carries the segment its customer had on the order's date, or has now. To ask "revenue by the segment each
customer had on 2024-06-01" instead, name the instant. Tell the planner which target built
the warehouse, because SQLMesh keeps the history at the silver name and dbt in the entity's
`<entity>_snapshot`:

```python
from datetime import date

from bloomery import Target

planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming, built_by=Target.SQLMESH)
plan = planner.plan(
    ir,
    MetricRequest(
        metrics=("revenue",),
        dimensions=("customer_segment",),
        valid_at=date(2024, 6, 1),
    ),
    dialect="duckdb",
)
```

Every dimension and filter that reads through a type2 hop is read at the instant. The
planner aggregates the facts to the hop's key first, reads the versions valid at the
instant, joins the two, and sums again, so no fact row is joined. Revenue moves between
groups and the total never changes. A key with no version yet keeps its rows under a NULL
group. `explanation.render()` adds a `valid at:` line, and `plan.semantic` carries the lookup
as a `ReadAtInstant` proof, rule `R022`.

- **A date is midnight; a datetime with an offset is read in UTC.** Two spellings of one
  instant plan identically. Under a `paramstyle` the instant is bound, so `shape` is the
  same across instants.
- **A request that reads nothing through a type2 hop ignores the instant**, with a
  warning, and plans exactly as without it: no dimension, filter or metric restriction
  reaches a type2 column, and the mart's base is not type2.
- **Refused, with `UnreachableAtGrain`:** a metric that does not re-sum across keys
  (distinct count, semi-additive, cumulative, a `derived:` metric with an offset input, or a
  ratio or derived metric over any of these); a metric whose own `filter:` or expression
  reads the hop; a date bucketed through the hop; a mart whose base entity is type2; a
  request served by more than one mart; and an `any_of` that mixes the two readings.
- **The row policy applies at the mart's own reading**, never at the instant.

## Execute the SQL yourself

The planner never sees a connection — execution is your side of the line. `plan.sql`
runs directly on the dialect you asked for; on DuckDB, with the mart table built (by
the emitted SQLMesh models in real life, by hand here):

```python
import duckdb

con = duckdb.connect()
con.execute("CREATE SCHEMA gold")
con.execute("""
    CREATE TABLE gold.mart_orders AS
    SELECT * FROM (VALUES
        ('FR', DECIMAL '10.00', DATE '2024-01-05'),
        ('DE', DECIMAL '20.00', DATE '2024-01-20'),
        ('FR', DECIMAL '5.00',  DATE '2024-02-01')
    ) AS t(country, amount, ordered_day)
""")
rows = con.execute(plan.sql).fetchall()
```

Pair the rows with `plan.columns` for names and types. Identical requests over identical
specs produce identical SQL, so `plan.fingerprint` identifies the query; it does not change
when the warehouse's rows do, so a result cache keys on it together with the data's
freshness (a load watermark, or a time to live).

## Notes

- `limit` is clamped to the planner's `max_limit` (default 50 000) with a warning on
  the plan, and `default_limit` applies when a request carries none.
- A `count` or `count_distinct` metric answers `0` where no row reaches it, cumulative
  counts included, on every path that serves it (`valid_at` refuses a `count_distinct`).
  The emitted MetricFlow manifest is unchanged, so MetricFlow queried directly still
  answers `NULL`.
  `sum`, `min` and `max` answer `NULL` there, as SQL aggregates do. A ratio or derived
  metric is not coalesced: it answers what its expression gives over its inputs, so an
  offset's missing prior period stays `NULL`. The planner adds no group: with dimensions, a group
  appears only when some requested metric, or an offset input, reaches it, and a count
  with no rows in that group reads `0`.
- `TimeGrain.HOUR` is accepted by the contract but refused at coverage — marts expand
  date roles to day–year buckets only.
- A non-additive ratio metric is planned from its additive components on the mart that
  carries both; it is never read from storage. See
  [guardrails](../concepts/guardrails.md#additivity) for why.
- When specs change shape, re-run `build_project_ir` and hand the new IR to the same
  planner — the hydrator treats it as a new cache key automatically.
