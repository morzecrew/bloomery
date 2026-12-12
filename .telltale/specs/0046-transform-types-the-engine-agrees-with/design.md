# Spec 0046 — Transform types the engine agrees with

- **Status:** ✅ Complete
- **Scope:** design; change fix(transforms). Moved from torve's `S-0046`.
- **Related:** none

---

## 1. Summary

Every transform declares an output logical type and separately constructs the
AST that computes it. The two were never compared. Comparing them against real
DuckDB, PostgreSQL and Trino turns up four distinct problems and one root cause.

The root cause is small and structural: **a builder is never told its input
type.** `Builder` is `(column AST, *spec args) -> AST`, while `OutputType` is
`(input type, args) -> LogicalType`. So the function that *declares*
`decimal(13, 4)` knows the input type and the function that *builds* the
expression does not — which is why no builder can narrow a result back to what
it promised.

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

### 5.1 What-was-measured

Full rows in the register; grouped here by what has to change.

### 2.1 Decimal arithmetic widens past the tracked (p, s)

| Case | Declared | DuckDB | PostgreSQL | Trino |
| --- | --- | --- | --- | --- |
| `coalesce` over `decimal(12,4)` | `decimal(12,4)` | `decimal(14,4)` | `numeric` | `decimal(14,4)` |
| `multiply` by 2 | `decimal(13,4)` | `decimal(18,4)` | `numeric` | `decimal(22,4)` |
| `round(…, 2)` | `decimal(10,2)` | `decimal(12,2)` | `numeric` | `decimal(13,4)` |
| `abs` | `decimal(12,4)` | `decimal(12,4)` | `numeric` | `decimal(12,4)` |
| `round(…, 0)` over `int` | `bigint` | `bigint` | `numeric` | `bigint` |

No value is lost — every one of these is a widening. What is lost is the
meaning of the declaration, and with it the **38-digit precision cap**: Spec 0021
§5.4 computes the cap over the numbers it tracks, and the engine is computing
over different ones. A chain the typechecker approves can exceed an engine's own
limit, and a mart column's declared type can be a number no engine holds.

PostgreSQL is the sharper case: it drops the typmod through any expression, so
the result is *unconstrained* `numeric` rather than a wider one.

### 2.2 `divide` yields a binary float, on every port

| Port | Emitted | Produced |
| --- | --- | --- |
| DuckDB | `x / 2` | `DOUBLE` |
| PostgreSQL | `CAST(x AS DOUBLE PRECISION) / 2` | `double precision` |
| Trino | `CAST(x AS DOUBLE) / 2` | `DOUBLE` |

Spec 0020 row 5 forbids a float anywhere on an emission path, and this is the
transform whose output is most often money. It is shipping: three goldens
compute `unit_price` as `CAST(CAST(total AS DOUBLE PRECISION) / qty AS
DECIMAL(12, 4))` — the outer cast is bloomery's own declared-type cast, so the
column's *type* is right and its value has been through a float.

SQLGlot's `Div(typed=True)` fixes the PostgreSQL and Trino spelling, and
**does not survive the canonical text round trip** (Spec 0020 row 2): `x / 2` carries
no flag. DuckDB has no exact decimal division at all — `/` is float division and
`//` is integer division — so on that port the repair cannot be an expression at
all.

### 2.3 PostgreSQL cannot run four transforms

| Case | Result |
| --- | --- |
| `regex_extract` | `REGEXP_EXTRACT` is not defined on PostgreSQL 16 (`42883`) |
| `strip_suffix` | `ENDS_WITH` is not defined on PostgreSQL at all (`42883`) — `STARTS_WITH` is, which is why `strip_prefix` runs |
| `to_int` over `bool` | PostgreSQL refuses `boolean` → `bigint` (`42846`); only `int4` converts |
| `to_bool` over `int` | the same refusal in reverse |

Each is loud at plan time, which is the acceptable failure mode — but a shipped
dialect refusing a whitelisted transform belongs behind a capability flag and an
emit-time refusal naming the transform (Spec 0025 row 3), not behind the engine's
own message on first run. `DialectFeature.REGEXP_EXTRACT` already exists and is
consulted only by the `pattern` quality rule; the `regex_extract` transform
never asks.

### 2.4 Two more, one per port

- **PostgreSQL, `parse_ts` with an explicit format** produces `timestamptz`:
  `to_timestamp(text, text)` returns a zone-aware value. This is the Spec 0045
  defect exactly, surviving in the branch no fixture uses — every fixture writes
  `{parse_ts: ISO8601}`.
- **PostgreSQL, `json_path` deeper than one key** produces `json` where
  `variant` is declared `JSONB`: the port lowers a multi-segment path through
  `CAST(x AS JSON)` and `json_extract_path`.
- **Trino, `coalesce` and `nullif` over non-string columns** do not plan
  (`TYPE_MISMATCH`): Trino does not coerce a varchar literal to the column's
  type, so a fallback or sentinel that runs on DuckDB and PostgreSQL fails
  here. Eight rows — every non-string input type, both transforms.

### 5.2 What-fixed-looks-like

Deleting rows from the register. It asserts set equality per port, so a repair
that lands without removing its row fails just as loudly as a regression that
adds one — the document is finished when `KNOWN` is empty on all three ports.

Two rows will not be deleted by any repair to bloomery and need a different
disposition: DuckDB's `DOUBLE` for `divide` (the engine has no exact decimal
division) and PostgreSQL's unconstrained `numeric` (the engine drops the typmod
through every expression). Both are engine properties, and the honest form for
them is a documented port note plus a narrowing cast, not a row that never goes
away.

## 6. Tests

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 7. Docs

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 8. Out of scope

**Widening the cap or changing the precision algebra.** Spec 0021 (typecheck)-stage-bloomery-typing-check-py's rules
are not in question here; what is in question is whether the emitted SQL obeys
them.

**A float type.** There is none and this document does not propose one — §2.2 is
about removing a float that arrived without anyone choosing it.

## 9. Risks

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 10. About

- **Status:** 📝 Draft — the defects are measured on all three engines and
  registered as executable rows; none of the repairs is designed yet.
- **Scope:** The 29 divergences Spec 0045 row 5's battery registered on its first
  run: places where a transform's declared output type is not what the engine
  produces, or where a whitelisted transform does not run at all on a shipped
  dialect. Touches `transforms/registry.py` (the builder protocol), all three
  ports' `render`, and every golden holding decimal arithmetic. Adds no spec
  surface.
- **Related:**
  [`tests/support/type_conformance.py`](tests/support/type_conformance.py)
  (the register — each row is one item of this document's work),
  [`src/bloomery/transforms/registry.py`](src/bloomery/transforms/registry.py)
  (`Builder`, `OutputType`), Spec 0020 row 5 (no floats in an emission path),
  Spec 0021 (typecheck)-stage-bloomery-typing-check-py (decimal precision tracking), Spec 0025 row 3 (fail loud, never
  approximate), Spec 0044 row 4 (the neutral-text marker pattern).
- **Origin:** Spec 0045 row 5 asked whether a declared-vs-produced type check
  should exist. It does now, at the engine tiers. This is what it found.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0046` at commit 2356858e; its amendments and execution landings stay in git there.
