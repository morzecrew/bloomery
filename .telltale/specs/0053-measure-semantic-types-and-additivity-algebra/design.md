# Spec 0053 — Measure semantic types and additivity algebra

- **Status:** ✅ Complete
- **Scope:** design; change feat(semantic). Moved from torve's `S-0053`.
- **Related:** none

---

## 1. Summary

A measure is not fully described by a SQL expression plus an aggregation function. Correct
aggregation depends on where the value originates and over which dimensions it is additive.

bloomery should model a measure conceptually as:

```text
Measure<ValueType, OriginGrain, AggregationSemantics, Unit>
```

This turns several existing guardrails into instances of semantic type checking and creates
a foundation for future safe planning.

## 2. Motivation

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 3. Current state

Verified against the tree at `db0253e`. The vocabulary is **partly present and scattered**,
which is the finding that decides this RFC's shape:

- `Additivity` and `SemiAdditiveRule` are IR enums, carried on the *metric*.
- `Unit` and `TaxBasis` are IR enums, carried on the *column* — catalog metadata, reaching
  the IR through `ColumnIR`.
- Currency conversion shipped as a transform plus a refusal, not as a proof-producing rule.
- `AdditivityViolation` and `NonAdditiveWithoutComponents` police the metric layer;
  nothing joins them to a measure's origin grain.

So this RFC is largely a **consolidation with a type discipline**, not a greenfield model.
Where it adds genuinely new information, §7 says so.

## 4. Goals / Non-goals

**Goals**

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

**Non-goals**

_Stated with the goals above; the RFC did not separate them._

## 5. Design

### 5.1 Minimum-semantic-type

Each resolved measure must expose: value/logical type; origin grain; aggregation semantics;
unit, if declared; currency, if monetary; expression dependencies for derived measures; and
time semantics where aggregation depends on time.

These fields must be target-independent IR.

### 5.2 Additivity-algebra

Initial closed set.

**`Additive`** — may be aggregated with its declared associative aggregation across any
proven rollup dimension not otherwise restricted. Item quantity, order revenue, shipping
amount at its true grain.

**`SemiAdditive`** — carries excluded axes:

```text
balance@{account, day}
aggregation: last
additive_over: account
non_additive_over: time
```

The planner may sum balances across accounts at one snapshot, and may not sum daily
balances across time.

**`NonAdditive`** — no generic rollup rule exists. A request requires a specific derived
operation or is refused.

**`Ratio`** — stores numerator and denominator semantics rather than treating the
materialized ratio as additive. Correct rollup is generally `SUM(numerator) /
SUM(denominator)`, not `AVG(materialized_ratio)`.

**`DistinctCount`** — carries the counted identity. Never additive across partitions unless
a later proof rule establishes disjointness.

**`Snapshot`** — point-in-time state, requiring explicit time-selection semantics
(first/last/as-of) before cross-time aggregation.

The implementation may stage these classes across releases, but the IR must not encode
future classes as arbitrary strings with target-specific interpretation.

### 5.3 Units-and-currency

Units are semantic types, not labels. The compiler must reject arithmetic that combines
incompatible units without an explicit declared conversion.

```text
Money<USD> + Money<EUR>     -> refusal without conversion
Distance<km> + Distance<m>  -> refusal or explicit conversion
Count<Order> / Count<Visit> -> Ratio with named operands
```

Existing currency conversion behaviour should become one proof-producing conversion rule
rather than a waiver that suppresses a mismatch.

### 5.4 Derived-measures

Derived measures must retain dependency structure:

```text
conversion_rate = Ratio(numerator=converted_orders, denominator=sessions)
```

The resolved IR must make it possible for a later planner to aggregate operands
independently and apply the ratio after aggregation. A derived measure must not be lowered
so early that only opaque SQL remains.

### Type-checking rules

Incompatible units cannot be added or subtracted; compatible units may require an explicit
conversion; a ratio cannot inherit additive semantics merely because its result is numeric;
semi-additive restrictions survive aliases and derived expressions; aggregation cannot move
a measure to a finer grain; rollup permission depends on both Spec 0017's grain proof and
this RFC's aggregation semantics.

### 5.5 Backward-compatibility

Existing authored specifications resolve to the new semantic type where their current
meaning is unambiguous. Where current syntax lacks information, the migration policy
prefers conservative semantics over guessing.

**No existing accepted project silently acquires a stronger additivity claim.** The
direction that needs watching is the opposite one: a project accepted today may be refused
once a measure carries an origin grain it did not previously declare, and that is a
breaking change requiring a migration note, not a silent tightening.

### 5.6 Diagnostics

Errors describe the semantic mismatch:

```text
metric gross_margin cannot be proven:
  revenue: Money<USD>
  cost:    Money<EUR>

No declared EUR -> USD conversion is available at the required time grain.
```

```text
metric account_balance cannot be summed across day:
  account_balance is semi-additive
  forbidden axis: time
```

## 6. Tests

Golden and type tests cover: additive rollup; forbidden refinement; currency mismatch;
explicit currency conversion; semi-additive time refusal; ratio preservation;
distinct-count non-additivity; derived metric dependency retention.

Property tests verify that wrapping or aliasing a measure never drops semantic
restrictions.

## 7. Docs

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 8. Out of scope

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 9. Risks

_The RFC carried no such section; converted from the retired corpus on 2026-09-18._

## 10. About

- **Status:** ✅ Complete — §12's phases have all landed. `Additivity` is closed at six
  members and `additivity: additive` is checked rather than trusted, converting corpus
  cases 002 and 005 from `unguarded` to `refused` (Spec 0056 (corpus)-as-design-gate); `Ratio` is minted (D7,
  D8); `DistinctCount` is minted, with corpus case 007 as the case it converts, and
  `Snapshot` is answered — its declaration is `semi_additive` with a `rule`, so it stays in
  the closed set and out of the authored one (D11). D6 closed as derived, and §3's
  consolidation and §10's `Unit` question closed as met by the fields in place (D12).
  Execution's findings and the rows it proposed are in `logs/T-0019.md` (`logs/T-0019.md`, in history),
  `logs/T-0023.md` (`logs/T-0023.md`, in history), `logs/T-0024.md` (`logs/T-0024.md`, in history) and
  `logs/T-0028.md` (`logs/T-0028.md`, in history); nothing below has been amended to agree with what
  was built. **D3 is superseded in part** — its currency clause by D9 and its unit clause
  by D10, both proposed from T-0024, where executing it halted: the waiver it replaces was
  already deleted, and the fact a currency rule would read does not exist in the spec
  language. That fact is Spec 0066's.
  **Stays in the tree** as the root of a live sequence (`INDEX.md`): Spec 0065 argues in its
  aggregation-class vocabulary, and it is retired with it.
  Second in the semantic-correctness sequence; depends on
  Spec 0017.
- **Scope:** Give measures explicit semantic types over value domain, origin grain,
  aggregation behaviour, units/currency, and derived-metric structure, and establish the
  minimum algebra needed for safe rollup decisions. Target-independent IR only.
- **Related:** [`src/bloomery/errors.py`](src/bloomery/errors.py) —
  `AdditivityViolation`, `NonAdditiveWithoutComponents`, `CurrencyMismatch`;
  [`src/bloomery/ir/nodes.py`](src/bloomery/ir/nodes.py) — `Additivity`,
  `SemiAdditiveRule`, `Unit`; Spec 0028 (native planner, retired), Spec 0040 (currency
  conversion, retired).
- **Non-goal:** Query planning. This RFC defines what must be proven, not how to build a
  plan.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

The classes may land in order of demand — `Additive` and `Ratio` first, since Spec 0054's
planner needs exactly those two, and `DistinctCount`/`Snapshot`/`SemiAdditive` behind the
gate Spec 0055 (cost)-is-secondary-to-soundness sets. What may not be staged is D1: the enum is closed from the first
commit even where a member has no lowering yet.

- **P1 — A ratio declares no measure of its own (#449). ✅ Built.** A metric that is a ratio by either half (its `ratio:` block or `additivity: ratio`) and also declares `agg:` or `expr:` is refused as `InvalidMetricShape`, naming each extra key, in `guardrails/metrics.py::_check_shape` beside the `derived:` refusal it mirrors (Spec 0050 row 1). Measured on main at 65c67973: all three combinations compile, and the MetricFlow manifest carries the ratio's operands only, so the extra key reaches no artifact and only a reader of `MetricIR.agg` sees it (#448 was one). Settles row 13. Tests: `agg:` alone, `expr:` alone, both, a ratio missing its block, a template that supplies the keys, and an unchanged `derived:` refusal. Docs: the guardrails page and the `InvalidMetricShape` entry in the error reference, and a Changed entry in the changelog. Acceptance: `uv run pytest tests/unit/test_guardrails -q`; `just test`.
- **P2 — An `expr` is not a decomposition (#455). ✅ Built.** `_check_non_additive` in `guardrails/additivity.py` refuses a `non_additive` metric with neither a `derived:` nor a `ratio:` block, dropping `_has_decomposition`'s `expr`-over-dependencies branch, which Spec 0050 row 16 made unsatisfiable: a served metric's `expr` names mart columns, never metrics. Measured on main at e46465e2: `agg: median` over `expr: amount` with `requires_metrics: [revenue]` builds; MetricFlow compiles without it, Cube raises `UnsupportedByTarget`, and the planner raises a `PlannerError` saying the guardrail should have refused it. Settles row 14. Tests: that metric refused at the guardrail stage with the remedy naming `derived:`, and the same project refused before any target compiles. Docs: the guardrail's module docstring and message, the Cube emitter's comments that call the `expr` form admitted, the `NonAdditiveWithoutComponents` entries, and a Changed entry with a migration note. Acceptance: `uv run pytest tests/unit/test_guardrails -q`; `just test`.

## 13. Questions torve recorded

- **Q-1.** **Where the origin grain is authored.** A measure's grain is today implied by the entity it is defined on. Whether it becomes explicit syntax or stays derived decides how much of §7's migration is mechanical. (settled by row 6)
- **Q-2.** **Whether `Unit` moves from the column to the measure, or is read through it.** Both reach the same check; only one avoids two places to declare it. (settled by row 12)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0053` at commit 2356858e; its amendments and execution landings stay in git there.
