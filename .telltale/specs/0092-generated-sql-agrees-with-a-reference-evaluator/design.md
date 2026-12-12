# Spec 0092 — Generated SQL agrees with a reference evaluator

- **Status:** ✅ Complete
- **Scope:** design; change test(transforms). Moved from torve's `S-0092`.
- **Related:** depends on Spec 0020, Spec 0021, Spec 0045, Spec 0046, Spec 0090, Spec 0091

---

## 1. Summary

bloomery's correctness lives in the SQL it emits, and the tests that judge that SQL either compare it with itself (388 golden files, byte for byte) or run it on fixed inputs someone chose (the execution tier on DuckDB, the engine tier on PostgreSQL 16, the three-way equivalence corpus). Nothing states what a transform should return on an input nobody thought of, and nothing compares the engines' answers against that statement. The semantics that go wrong are the quiet ones: NULL in, NULL out or not; exact or float division; a decimal widened, rounded or narrowed; a timestamp that carries an offset; an empty group's aggregate.

This document adds a reference evaluator: a small Python function per built-in transform, written from the transform reference page and the decision rows rather than from the SQL, over `None`, `int`, `Decimal`, `str`, `bool`, `date`, zoneless UTC `datetime` and parsed JSON for a variant. Hypothesis generates inputs from each transform's declared input type; the compiled silver SQL runs on PostgreSQL 16 and on DuckDB; each engine's answer must equal the reference's, exactly. Where an engine legitimately differs (DuckDB's inexact `divide`, a regex non-match that DuckDB returns as `''`), the difference is a named row in a table the test reads, with the value or the bound the engine is held to instead and the decision or line that allows it; a difference the table does not name fails. Chains, recipes, the marts' time buckets and the rollup aggregates follow the same pattern. Query-time SQL (MetricFlow, the composed planner) is a later document.

## 2. Motivation

Queued by the owner on 2026-10-13 from the research "Should Torve Prove Its Code?" (torve artifact WV2nKgN5QSy78B7SUod3o5): differential and property testing against a reference found more defects than proofs in the case it cites (Cedar: 21 against 4), and bloomery's SQL generator is the component in the organisation where a reference is cheapest to write and a wrong answer is most expensive.

## 3. Current state

`transforms/_builtins.py` defines the 24 built-ins as SQLGlot builders with declared output types (decimal widening capped at 38 digits, every result narrowed by a CAST); `divide` and a recipe's `/` emit `BLM_EXACT_DIV`, which `dialects/base.py` renders as exact division on every port but DuckDB, where it is knowingly inexact. Quality-ruled entities turn every CAST into TRY_CAST, which PostgreSQL renders through `pg_input_is_valid`. Tests: golden snapshots, an in-process DuckDB execution tier, a PostgreSQL engine tier where ten modules each start their own `postgres:16-alpine` container, `tests/equivalence/test_three_way.py` (planner, Cube and hand-written SQL over one PostgreSQL, `ATOL = 0.01`), and ten Hypothesis modules under `tests/property`, of which `test_conservation.py` runs generated bronze batches on DuckDB. Hypothesis never runs against PostgreSQL, registers no profiles, and no Python code computes a transform's value.

## 4. Goals / Non-goals

**Goals**

- Every built-in transform's value semantics is stated once, in Python a reader can check against the reference page, and both engines are held to it on generated inputs.
- Every place PostgreSQL and DuckDB may legitimately disagree is a named, cited row; any other disagreement fails.
- A failing example is reproducible from the CI log.

**Non-goals**

- Query-time SQL: MetricFlow's planned SQL and the composed planner are a later document, which the reference evaluator here is shaped to serve.
- Engines other than PostgreSQL and DuckDB: the other ports' rungs stay as they are.
- Replacing the golden or execution tiers: they pin bytes and fixtures; this states values.
- Changing any transform's semantics: a disagreement this finds is filed and fixed under its own document.

## 5. Design

### 5.1 The-reference

`tests/support/reference.py` maps each built-in's name to a Python function over the logical values a column can hold:

| Logical type | Python value | Equality |
|---|---|---|
| NULL | `None` | identity |
| integer | `int` | `==` |
| decimal(p, s) | `Decimal`, quantized to `s` with `ROUND_HALF_UP` | `==` after quantizing; a value beyond `p` is an overflow (below) |
| text | `str` | byte for byte |
| boolean | `bool` | `==` |
| date | `datetime.date` | `==` |
| timestamp | zoneless `datetime.datetime`, UTC by Spec 0045 | `==` |
| variant | the parsed JSON value: `dict`, `list`, `str`, `Decimal` for numbers, `bool`, and `JSON_NULL` for JSON `null` | structural, key order ignored; `JSON_NULL` is not `None` |

`ROUND_HALF_UP` is bloomery's own rounding for decimals (`transforms/_builtins.py`, the literal-fit check), and both engines round a narrowing numeric cast half away from zero. A decimal that does not fit `p` is `Overflow`: on a plain entity the engine must raise, and on an entity with quality rules, where every CAST is a TRY_CAST, it must be NULL.

Each function is written from `pages/docs/reference/transforms.md` and the decision rows it cites, never by reading the builder, so the two are independent statements of one behaviour. Output types reuse the declared ones the type checker already computes.

A transform whose input is not text is reached through a typed setup step: the fixture's chain starts with the parse or cast from text to that type (`to_int`, `to_decimal`, `to_bool`, `parse_date`, `parse_ts`, `json_path` for a variant), the generated value is fed as its text form, and the reference applies the same setup before the transform under test. `convert` also takes its context: the fixture generates an `fx_rates` relation of non-overlapping intervals and an anchor date per row, and the reference reads the rate whose interval covers the anchor's date, `NULL` when none does, as the page's rate-relation section states.

### 5.2 The-differential

For each transform, a strategy draws a declared input type and values of it, NULL and the boundary values included (zero, the decimal's maximum, empty text, the first and last instant of a day, week, month, quarter and year, a leap day, offset-bearing timestamp text). A one-entity fixture is compiled with the transform on one field, its silver SQL runs on a session-scoped PostgreSQL 16 container and on DuckDB, and each row's value must equal the reference's. The comparison is exact: no tolerance.

### 5.3 Legitimate-differences

`tests/support/engine_differences.py` is the table of allowed differences: an engine, a transform, a predicate over the input, what that engine is held to instead (a value, or a bound on its answer against the reference's, such as "within one unit of the declared scale" for DuckDB's inexact `divide`), and the citation (decision row or `path:line`) that makes it legitimate. It starts with DuckDB's `divide` (`dialects/base.py`) and DuckDB's `''` for a regex non-match (`dialects/postgres.py`). A disagreement no row names fails and prints the input, both answers and the reference's.

## 6. Tests

- Every built-in transform has a reference function, `json_path` and `convert` included, and a non-text input reaches its transform through the typed setup step (row 1).
- On DuckDB, each built-in's compiled silver SQL equals the reference on generated inputs, NULL and boundary values included (row 2, row 4).
- On PostgreSQL 16, the same holds under the engine marker, on one session-scoped container whose session time zone is UTC (row 2).
- A disagreement no allowed-differences row names fails, printing the input, each engine's answer and the reference's; DuckDB's `divide` passes within one unit of the declared scale and its regex non-match as `''` (row 3).
- A decimal beyond its declared precision raises on a plain entity and is NULL on a quality-ruled one (row 1).
- Every CI job running property or engine tests uses the `ci` profile, and the engine job's schedule uses `nightly`; a failure prints its reproduction blob (row 5).
- A chain that widens then narrows equals the composed reference; a recipe's integer division equals the reference's quotient at the widened dividend scale, narrowed half-up; the first instant of an ISO week, a quarter and a year, and a leap day, bucket alike on both engines (row 6).
- A retained all-NULL group counts 0 and sums to NULL, and a group the filter removes has no row, on both engines (row 7).

## 7. Out of scope

- Query-time SQL (MetricFlow, the composed planner), including how a ratio, derived or metric `expr` divides: today those render as engine division, which on PostgreSQL is a `DOUBLE PRECISION` cast (Q-1).
- Moving the ten existing PostgreSQL modules onto the shared container fixture this adds.

## 8. Risks

- The reference can share a misreading with the builder when both follow an ambiguous sentence on the reference page; a disagreement then never appears. The reference cites the page line it implements, so a reviewer can read the two side by side.
- The PostgreSQL half runs only in the engine job (nightly, and on pull requests whose paths match), so a regression there surfaces up to a day late; the DuckDB half guards every pull request in the meantime.
- Hypothesis can find a real engine difference the table does not name and turn the engine job red overnight; that is the intended outcome, and the fix is a cited table row or a transform fix under its own document.
- The torve sandbox has no Docker, so phase 2's acceptance only collects and lints, and its tests first run in CI after landing.

## 9. Alternatives

- Compare PostgreSQL against DuckDB only, with no reference. Rejected because Two engines that agree on a wrong answer pass, and the existing spellings test already does this on fixed inputs; a reference is what says which one is right when they differ.
- Derive the reference from the transform builders (evaluate the SQLGlot tree in Python). Rejected because It would agree with the builder by construction, including on the builder's mistakes; the reference is useful because it is written from the documented behaviour.

## 10. Questions torve recorded

- **Q-1.** Outside this document's scope but found while mapping it: a metric's `expr`, a ratio, a derived metric and the composed planner divide with the engine's own `/`, which PostgreSQL renders as `CAST(... AS DOUBLE PRECISION) / NULLIF(..., 0)`. `transforms/_builtins.py` says a ratio "must keep the engine's own division semantics", while Spec 0020 row 5 bans floats in the IR and emission. Is float division at query time intended, so the later query-time document's reference should expect it, or should query-time division be exact as the build-time `divide` is? Lean: intended for ratios and derived metrics, stated in a decision row so the reference can cite it. (settled by row 8)

## 11. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** A reference derived from the builder agrees with it by construction, mistakes included.
- **Row 2.** The engine tier needs Docker and runs nightly and on path-matched pull requests; DuckDB is in-process and costs the required job seconds.
- **Row 3.** DuckDB's inexact `divide` and its `''` for a regex non-match are already known and cited in the dialect code; a table makes the next one a choice someone writes down.
- **Row 4.** The three-way equivalence corpus's `ATOL = 0.01` is right for float metrics and would hide exactly the decimal errors this exists to find.
- **Row 5.** No profile is registered today, so every property test runs Hypothesis's defaults everywhere.
- **Row 6.** Single transforms pass while their composition narrows twice; the build step is where those meet.
- **Row 7.** Empty groups are where an aggregate's answer is most often assumed and least often tested.
- **Row 8.** Settles Q-1 (owner, 2026-10-13). `_builtins.py` already says a ratio keeps the engine's own division; this makes it a row a test can cite.

## 12. Phasing

- **P1 — A reference states every built-in, and DuckDB is held to it.** `tests/support/reference.py` (row 1), the allowed-differences table (row 3), the Hypothesis profiles and the required job's `ci` profile (row 5), and the DuckDB differential over every built-in (row 2, row 4). Tests: every built-in has a reference, `json_path` and `convert` included; a non-text input reaches its transform through the typed setup; the DuckDB half passes under the `ci` profile; a deliberately wrong reference value fails naming the input and both answers; a difference the table does not name fails. Scope: `tests/support/reference.py`, `tests/support/engine_differences.py`, `tests/property/test_reference_transforms.py`, `tests/conftest.py`, `tests/README.md`, `.github/workflows/ci.yml`. Acceptance: `HYPOTHESIS_PROFILE=ci uv run pytest tests/property/test_reference_transforms.py`; `uv run ruff check tests`.
- **P2 — PostgreSQL is held to the same reference.** A session-scoped `postgres:16-alpine` container in `tests/support/postgres.py` and the PostgreSQL half of the differential under `tests/engines/` (row 2); the engine job selects the `nightly` profile on its schedule and `ci` on pull requests (row 5). Acceptance here collects and lints; the engine job runs it, because the sandbox has no Docker. Tests: the PostgreSQL half collects under the engine marker; the fixture is session-scoped and sets the session time zone to UTC. Scope: `tests/support/postgres.py`, `tests/engines/test_reference_postgres.py`, `.github/workflows/ci.yml`. Acceptance: `uv run pytest --collect-only -q -m engine tests/engines/test_reference_postgres.py`; `uv run ruff check tests`. Waits on P1.
- **P3 — Chains, recipes and time buckets compose as their steps say.** Chains of up to three built-ins, recipe division over typed operands, and the marts' time buckets on both engines (row 6). Tests: a chain whose steps widen then narrow equals the composed reference; a recipe dividing two integers equals the reference's quotient at the widened dividend scale, narrowed half-up to the declared scale; the first instant of an ISO week, a quarter and a year, and a leap day, bucket to the same date on both engines and the reference. Scope: `tests/support/reference.py`, `tests/property/test_reference_chains.py`, `tests/engines/test_reference_postgres.py`. Acceptance: `HYPOTHESIS_PROFILE=ci uv run pytest tests/property/test_reference_chains.py tests/property/test_reference_transforms.py`; `uv run ruff check tests`. Waits on P2.
- **P4 — Rollup aggregates agree on every group, empty ones included.** `count`, `sum`, `min` and `max` over generated groups, an all-NULL group and an emptied group included, on both engines (row 7). Tests: a retained group whose expression is all NULL counts 0 and sums to NULL on both engines and the reference; a group the filter removes entirely has no row on either engine. Scope: `tests/support/reference.py`, `tests/property/test_reference_rollups.py`, `tests/engines/test_reference_postgres.py`. Acceptance: `HYPOTHESIS_PROFILE=ci uv run pytest tests/property/test_reference_rollups.py`; `uv run ruff check tests`. Waits on P3.

This spec was moved from torve's `S-0092` at commit 2356858e; its amendments and execution landings stay in git there.
