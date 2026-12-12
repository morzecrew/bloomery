# Spec 0097 — Bound parameters in planned queries

- **Status:** ✅ Complete
- **Scope:** design; change feat(planner). Moved from torve's `S-0097`.
- **Related:** depends on Spec 0030, Spec 0032; informed by Spec 0028, Spec 0050, Spec 0071

---

## 1. Summary

`plan(..., paramstyle=...)` binds every request filter and row-policy value instead of inlining it, in the PEP 249 style the caller's driver reads, and `QueryPlan.params` carries the values in placeholder order (#304). The default stays inline literals. The binds travel through MetricFlow as opaque markers, because MetricFlow builds every where-filter with an empty bind set, and are spelled after the SQL is rendered; under `format` and `pyformat` every other `%` in the text is doubled, which is what made a psycopg-binding runtime refuse `LIKE 'con%'`.

## 2. Motivation

**Inline literals break a binding driver (#304).** `Predicate(dimension="customer_segment", op=Op.LIKE, values=("con%",))` plans to `… LIKE 'con%' ESCAPE '\'` on PostgreSQL. A runtime that executes through psycopg with a parameter set reads every `%` in the statement as a placeholder, so the statement is invalid (`dynamic_read_statement_invalid` in the reporter's runtime). Their adapter doubles every `%` before execution, which is string surgery on generated SQL and is safe only because plan text carries no placeholders today.

**One plan text per request shape.** With values inlined, `QueryPlan.fingerprint` (`sha256(sql)`) differs for every filter value, so a runtime cannot key a plan cache or a prepared statement on it, and a read-set check over plan text has to parse literals out first.

## 3. Current state

- **The plan.** `QueryPlan` (`planner/result.py:141`) is a frozen dataclass: `sql`, `columns`, `mart`, `warnings`, `explanation`, `fingerprint`, `semantic`, `marts`. It is public, built in two places (`planner/metricflow_planner.py:440` composed, `:600` single-mart), and `fingerprint` is `sha256(sql)`. `bloomery explain --format json` dumps every field.
- **Request literals.** `filters.to_where` (`planner/filters.py:314`) renders each clause through `_predicate` (`:241`), `_literal` (`:149`) and `_pattern_literal` (`:213`). The row policy is one more clause, prepended (`:337`, Spec 0030 row 16). Strings are quoted with quotes doubled and braces neutralised for Jinja; dates and timestamps are ISO-validated and rendered as quoted text with no cast (Spec 0032 row 15); LIKE carries a fixed `ESCAPE '\'` (Spec 0032 row 13). The rendered clauses become MetricFlow `where_constraints`, which MetricFlow splices in as text.
- **MetricFlow's binds.** MetricFlow has a bind mechanism (`SqlStatement.bind_parameter_set`), but it builds every where-filter with `bind_parameters=SqlBindParameterSet()` (`metricflow_semantics/specs/where_filter/where_filter_spec_factory.py:121`), and bloomery reads only `result.sql_statement.sql` (`metricflow_planner.py:582`).
- **What is not a request literal.** A metric's spec `filter:` is baked into the manifest at compile time by `emit/lower/predicates.py` (Spec 0050 row 15, LOCKED). `LIMIT` is a validated integer. There is no OFFSET (Spec 0032 row 8) and no request time window.
- **Spec 0030 row 8** already reads "values never interpolated raw — typed per-dialect literal renderer or bind parameters".

**Measured.** The three drivers bloomery's engine tier uses declare `duckdb.paramstyle == "qmark"`, `psycopg.paramstyle == "pyformat"` and `trino.dbapi.paramstyle == "qmark"`. SQLGlot 30.8 renders `exp.Placeholder(this="p1")` as `$p1` on DuckDB, `%(p1)s` on PostgreSQL and Redshift, `:p1` on Trino, Snowflake and Databricks, and `@p1` on BigQuery: the dialect picks one spelling, while the driver is what reads it.

## 4. Goals / Non-goals

**Goals**

- A runtime executes a plan through a binding driver with the plan's own parameters and no text surgery.
- Two requests that differ only in filter values plan to the same text and the same `shape`, while `fingerprint` still tells them apart.
- A caller that executes `plan.sql` as it does today sees no change.

**Non-goals**

- **Binding a metric's spec `filter:`.** Its values are compiled into the manifest, are part of the metric's definition, and have one renderer (Spec 0050 row 15).
- **Binding `LIMIT`.** It is a validated integer, and drivers differ on whether a limit may be a parameter.
- **Executing plans.** bloomery renders; the caller's driver binds (Spec 0030 row 1).

## 5. Design

### 5.1 The-surface

```python
plan = planner.plan(ir, request, dialect="postgres", paramstyle="pyformat")
plan.sql     # … WHERE order__customer_segment LIKE %(p1)s ESCAPE '\'
plan.params  # (("p1", "con%"),)
cursor.execute(plan.sql, dict(plan.params))
```

`paramstyle` is one of PEP 249's five: `qmark` (`?`), `numeric` (`:1`), `named` (`:p1`), `format` (`%s`) and `pyformat` (`%(p1)s`). It is the caller's choice rather than the dialect's, because the driver reads the placeholders and two drivers for one engine can disagree. `None`, the default, renders literals inline as today (row 1).

`QueryPlan.params` is a tuple of `(name, value)` pairs in placeholder order, empty when nothing is bound. Names are `p1`, `p2`, … by order of occurrence, so a positional style takes the values in order and a named style takes `dict(plan.params)` (row 2).

### 5.2 What-binds

Every value of a request `Predicate` and of the `RowPolicy` binds, one placeholder per value, so an `in` list of three is three binds. A LIKE pattern binds whole, and `ESCAPE '\'` stays in the text. `is_null` has no value. The spec's metric filters and `LIMIT` stay text (row 3).

A bound value is a Python value of the dimension's logical type, checked by the same rules the literal renderer applies (`InvalidLiteral`, `FilterTypeMismatch`): a `date` dimension binds a `datetime.date`, a timestamp a `datetime`, a decimal a `Decimal`, and so on. A driver types a bind from its Python type, and an ISO string bound as text against a date column is not what the bare literal was: PostgreSQL coerces the untyped literal `'2024-01-01'`, while a value typed `text` may not compare at all (row 4). Phase 2 measures this on PostgreSQL and Trino (row 7).

### 5.3 Through-metricflow

The where-constraints MetricFlow receives carry an opaque marker per bind, an identifier no spec name can take, and the planner replaces each marker in the rendered SQL with its placeholder. Under `format` and `pyformat`, every `%` already in the text is doubled before the placeholders go in, because the driver reads every `%` in the statement. Request values never reach the text, so the `%` left is the spec's own: a metric filter's LIKE pattern or a modulo in a measure (row 5).

### 5.4 The-fingerprint

`fingerprint` keeps the meaning the planner how-to documents: it identifies the query, and a result cache keys on it together with the data's freshness. Under binds it is therefore `sha256` over the text **and** the bound values in a canonical encoding, so two requests that differ only in values still fingerprint differently and a result cache never returns one filter's rows for another. Inline it is `sha256(sql)`, exactly as today (row 6).

`QueryPlan.shape` is `sha256(sql)` alone: the text with the values out of it, equal for every request of one shape, which is the key for a prepared statement or a plan cache. Inline, `shape` and `fingerprint` are one value. The paramstyle is part of the text, so one shape has one `shape` per style.

## 6. Tests

- Unit: `to_where` with each paramstyle over every op, an `in` list, a LIKE pattern carrying `%` and `_`, and the row policy first (row 2, row 3).
- Unit: two requests differing only in values plan to one text and one `shape` under binds, with two fingerprints; inline, `shape` equals `fingerprint` and both match today's `sha256(sql)` (row 6).
- Unit: under `pyformat`, a metric filter's `%` and a modulo in a measure are doubled, and a request's `%` never reaches the text (row 5).
- Execution on DuckDB: every planner execution case runs bound under `qmark` and returns the inline rows (row 1, row 4).
- Engine differential on PostgreSQL 16 through psycopg (`pyformat`) and Trino 483 (`qmark`): the same requests, bound and inline, return the same rows, dates, timestamps and decimals included (row 7).
- The row-policy audit (`tests/support/planning.py::audit_scans`) and the planner property fuzz accept a placeholder bound to the policy value where they required a literal.

## 7. Docs

- The planner how-to: executing a plan through a binding driver, with psycopg and DuckDB examples.
- The API reference: `paramstyle` and `QueryPlan.params`.
- The changelog under Added.

## 8. Out of scope

- BigQuery's `@name` style outside PEP 249; its DB-API module reads `pyformat`.
- Prepared-statement management and plan caching, which are the runtime's.

## 9. Risks

- **A marker MetricFlow rewrites.** The markers pass through MetricFlow's where-filter parsing as text; an upgrade that quoted or reordered them would lose binds. Phase 1 pins that every marker reaches the rendered SQL exactly once.
- **Typed binds differ by driver.** A driver may send a `datetime` with a zone or a `Decimal` as float; the engine differential is the guard, and a driver it does not run is the caller's to check.
- **Two styles, two texts.** A runtime switching paramstyle sees new shapes and fingerprints, which is correct but can look like a cache bust.

## 10. Alternatives

- Derive the placeholder style from the dialect. Rejected because The driver reads the placeholders, not the engine: SQLGlot's PostgreSQL spelling is psycopg's, but a runtime on asyncpg reads `$1`, and SQLGlot's Trino spelling `:p1` is not what the Trino client's `qmark` reads.
- Pass binds through MetricFlow's own `SqlBindParameterSet`. Rejected because MetricFlow builds every where-filter with an empty set and exposes no way to supply one from a where-constraint string, so the set would have to be patched inside a dependency.
- Bind by default. Rejected because Every caller that executes `plan.sql` with no parameters, the CLI and the engine tier among them, would break, and Spec 0030 row 2 calls `QueryPlan` the stable API a query agent binds to.
- Leave it to the runtime to double `%`. Rejected because It is the reporter's workaround, safe only while plan text carries no placeholder, and it does not give one text per shape.

## 11. Questions torve recorded

- **Q-1.** Whether the Trino client's `qmark` binding types a `datetime.date` as `DATE`, and a `Decimal` as `DECIMAL` with its scale, or sends text the engine then casts. Phase 2's differential answers it; until then the Trino rows of row 4 are assumed. (settled by A-1)

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** The driver reads placeholders, and drivers for one engine disagree (psycopg reads `pyformat`, asyncpg `$1`), so the style is the caller's fact, not the dialect's. Binding by default would break every caller that runs `plan.sql` with no parameters. Cites Spec 0030 row 2, Spec 0030 row 8.
- **Row 2.** One shape serves both families of style, and a tuple keeps the plan a frozen, comparable value as every other field is. Cites Spec 0028 row 2, Spec 0071 row 1.
- **Row 3.** Request values are the caller's and change per request; a metric filter is part of the compiled definition with one renderer (Spec 0050 row 15, LOCKED), and a limit is a validated integer some drivers will not bind. Cites Spec 0030 row 16, Spec 0032 row 13, Spec 0050 row 15.
- **Row 4.** An inline `'2024-01-01'` is an untyped literal the engine coerces to the column; the same text bound as a `str` is typed by the driver and may not compare with a date. DuckDB is measured in phase 1 and the other drivers by row 7. Cites Spec 0032 row 5, Spec 0032 row 6, Spec 0032 row 15.
- **Row 5.** MetricFlow builds every where-filter with an empty bind set (`where_filter_spec_factory.py:121`), so binds cannot ride its own mechanism; and a `pyformat` driver reads every `%` in the statement, which is the failure #304 reported. Cites row 3.
- **Row 6.** The how-to's contract is that the fingerprint identifies the query, and a result cache rests on it: with values out of the text, `sha256(sql)` alone would collide across filters. The shape the issue asks for is a different fact, so it is a different field. Cites Spec 0028 row 2.
- **Row 7.** How a driver types a bind is the driver's, and only running it shows whether a `datetime.date` or a `Decimal` reaches the engine as the column's type. A row of its own because the differential lands in its own phase. Cites row 4, Spec 0012 row 2.

## 13. Phasing

- **P1 — Binds, the markers and DuckDB.** `Planner.plan(..., paramstyle=...)` (row 1), `QueryPlan.params` (row 2), the bound clauses in `filters.to_where` (row 3) with typed values (row 4), the markers through MetricFlow and the `%` doubling (row 5), and the fingerprint across values (row 6), on both the single-mart and the composed path. Tests drive `Planner.plan` with each paramstyle, the DuckDB execution cases bound under `qmark` against their inline rows, the row-policy audit and the property fuzz reading a placeholder bound to the policy value, and `explain --format json` showing `params`. Scope: `src/bloomery/planner/metricflow_planner.py`, `src/bloomery/planner/__init__.py`, `src/bloomery/planner/result.py`, `src/bloomery/planner/filters.py`, `src/bloomery/planner/compose.py`, `tests/unit/test_planner/**`, `tests/execution/test_planner_binds.py`, `tests/support/planning.py`, `tests/property/test_planner_properties.py`, `pages/docs/how-to/**`, `pages/docs/reference/api.md`. Acceptance: `uv run pytest tests/unit/test_planner tests/execution/test_planner_binds.py tests/property/test_planner_properties.py -q`; `uv run mypy src`.
- **P2 — PostgreSQL and Trino drivers, bound against inline.** An engine differential on PostgreSQL 16 through psycopg (`pyformat`) and Trino 483 through its client (`qmark`): the planner execution requests, dates, timestamps and decimals among them, bound and inline, must return the same rows (row 7), which settles Q-1. Engine-tier, so it runs in CI's engine matrix job; the acceptance below judges the bound text offline. Scope: `tests/engines/test_planner_binds_differential.py`. Acceptance: `uv run pytest tests/unit/test_planner -q`. Waits on P1.

This spec was moved from torve's `S-0097` at commit 2356858e; its amendments and execution landings stay in git there.
