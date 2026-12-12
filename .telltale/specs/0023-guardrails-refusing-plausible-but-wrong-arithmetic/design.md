# Spec 0023 — Guardrails: refusing plausible-but-wrong arithmetic

- **Status:** ✅ Complete
- **Scope:** design; change feat(guardrails). Moved from torve's `S-0023`.
- **Related:** none

---

## 1. Summary

Seven guardrails run as stage four of the pipeline, after typecheck, as a pure function
over the draft `ProjectIR`. Six raise; all violations across the whole project are
collected and raised as a single `GuardrailError` aggregate, each violation a typed leaf
(`UnitMismatch`, `TaxBasisMismatch`, `CurrencyMismatch`, `GrainMismatch`,
`AdditivityViolation`, `AssertLoweringError`, plus the mart-level `GrainViolation` and
`FanoutRisk` and the additivity leaf `NonAdditiveWithoutComponents`) with a source path. The seventh — path
conflict — never raises: it amends the IR to emit both candidate columns plus a
reconciliation audit, because there the silent choice is the failure, not the data.

## 2. Motivation

The guardrails target the bug class where the formula is right, the data is right, and
the answer is 3× wrong: an order-grain shipping cost joined to line grain and summed; a
net price subtracted from a gross cost; an average materialized as a stored number and
then re-averaged. These bugs pass every syntactic and type check, survive code review,
and surface as a finance discrepancy months later. The original spec (§5.4) calls the
grain and additivity guards the highest-value part of the package; this RFC makes all
seven refusals precise enough to implement and test to 100% branch coverage (spec §7.1).

## 3. Current state

Greenfield. Spec 0020 already reserves the carrier fields: `ColumnIR.unit`,
`ColumnIR.tax_basis`, `ColumnIR.recipe_id`, `EntityIR.audits: tuple[AuditIR, ...]`, and
`MetricIR.additivity`. Spec 0019 (error)-hierarchy declares `GuardrailError` in the hierarchy and
records that the guardrail stage batches.

## 4. Goals / Non-goals

**Goals**

**Goals**

- All seven guardrails from spec §5.4 in v0.1, as compile **errors** — never warnings,
  never config-downgradeable.
- Batched reporting: one raise listing every violation in the project, each with a
  source path, so authors fix a spec in one round-trip.
- Path-conflict handling that preserves both answers and makes the disagreement
  measurable instead of picking a winner.

**Non-goals**

- Runtime data checks — `assert:` clauses become `AuditIR` and run in the target
  engine (Spec 0025); the guardrail stage only validates them statically.
- Inferring `unit`/`tax_basis` from names or values — metadata comes from the catalog
  or it is `unknown`. Inference would make the refusals probabilistic.
- A severity/suppression knob. A knob makes "error" negotiable and the guardrails exist
  precisely because these errors get waved through.

## 5. Design

### 5.1 Stage-shape

```python
def check_guardrails(draft: ProjectIR) -> ProjectIR:
    """Stage 4. Pure. Returns the IR amended only by path-conflict handling (§5.5);
    raises one aggregated GuardrailError if any violation is found."""
```

Everything the checks need is already on the draft IR: column metadata propagated at
resolve, entity grains, relationships with cardinality, metric additivity, and lowered
expressions (`SqlExpr`, Spec 0020 (sql)-expressions-in-the-ir-sqlexpr). The checks walk each `ColumnIR.expr` and
`MetricIR.expr` AST; at every `+`/`-` (and, for currency, any arithmetic) node they
resolve leaf column references to their metadata and apply the rules below.

Error shape, consistent with Spec 0019 (error)-hierarchy:

```python
class GuardrailError(BloomeryError):
    violations: tuple[GuardrailError, ...] = ()   # non-empty on the raised aggregate

class UnitMismatch(GuardrailError): ...
class TaxBasisMismatch(GuardrailError): ...
class CurrencyMismatch(GuardrailError): ...
class GrainMismatch(GuardrailError): ...
class AdditivityViolation(GuardrailError): ...
class AssertLoweringError(GuardrailError): ...
class GrainViolation(GuardrailError): ...             # mart-level fan-out guard (§5.3)
class FanoutRisk(GuardrailError): ...                 # mart-level fan-out guard (§5.3)
class NonAdditiveWithoutComponents(GuardrailError): ...  # additivity (§5.4)
```

Leaf instances are constructed as values and collected across the whole project; if any
exist, the stage raises the base `GuardrailError` whose `violations` are sorted by
`(source_path, type name)` (Spec 0020 determinism) and whose message lists every one.
This matches Spec 0019 row 6's batching doctrine: one round-trip per stage.

### 5.2 Metadata-provenance-unit-tax-basis-currency

`unit` and `tax_basis` originate **only** on catalog canonical fields (spec §3.2) and
propagate to entity columns through the `canonical:` link at resolve (Spec 0022). A
tenant-native monetary column — no `canonical:` link — has no metadata and is treated
as `unknown`. The rules:

- **Unit coherence** (`UnitMismatch`): operands of `+`/`-` must share `unit`.
  Currency + count is an error. `unknown` in any `+`/`-` is an error — unknown poisons
  additive arithmetic rather than silently passing (spec §3.2). Multiplication and
  division are exempt (currency × count is how extensive quantities work).
- **Tax basis** (`TaxBasisMismatch`): `net` and `gross` may not meet in `+`/`-`;
  `unknown` in any `+`/`-` with a monetary operand is likewise an error. Multiplying by
  a dimensionless factor preserves basis.
- **Currency** (`CurrencyMismatch`): canonical fields may carry an ISO-4217
  `currency:` code. Two operands with *distinct declared* codes require an explicit
  `convert` transform in the chain. Unlike tax basis, an absent code is compatible with
  anything: single-currency tenants are the common case and forcing declaration
  everywhere would train authors to paste a constant, destroying the signal. Declared ≠
  declared is the bug worth refusing.

### 5.3 Grain-the-fan-out-guard

Every operand of a derivation resolves to a column of some entity, each entity has a
grain, and relationships carry cardinality (Spec 0020). The rule: **all operands of a
derivation must share the derivation's grain, or the expression must contain an
explicit aggregation step over the finer grain.** An operand reached through a
`many_to_one` relationship sits at a coarser grain; joined down without aggregation it
is duplicated once per fine-grained row, and any downstream `SUM` overstates it. There
is no "distribute evenly" auto-fix — allocation is a modelling decision the author must
write as an explicit expression.

**Mart-level checks (compile time).** With marts as IR objects (Spec 0027,
`_bloomery-changes.md` D2), the fan-out guard also runs where
fan-out would actually be built: over each mart definition. Two leaves:

- `GrainViolation` — a measure whose grain is **coarser** than the mart's grain listed
  in that finer-grain mart's `measures` (order-grain `shipping_cost` on an item-grain
  mart). Flattened in at build time it is duplicated once per fine-grain row and every
  downstream `SUM` overstates it — the same arithmetic this section refuses in
  derivations, caught at the declaration site.
- `FanoutRisk` — a `flatten:` step whose `via:` relationship is not `many_to_one` or
  `one_to_one`. A `one_to_many` flatten multiplies the mart's own rows.

Both are `GuardrailError` leaves, batched with the rest (§5.1). Mart structure
(`grain`, `flatten:`, `measures`) is defined in Spec 0027; this stage only checks it.

The `fanout_trap` fixture (Spec 0026) therefore now fails at **compile** time with
`GrainViolation`, where previously the wrong number appeared only at execution. The
execution-level assertion is kept — per D2, "it documents *why* the compile error
exists": the unguarded shipping-cost SQL (spec §7.4) still runs against DuckDB to show
the 3×-wrong sum the guard refuses.

### 5.4 Additivity

Checked at IR build over `MetricIR.additivity`:

- A `non_additive` metric (e.g. a ratio) may **never** be materialized as a stored
  number — not as an entity column, not as a stored aggregate. Only its additive
  components may be stored; the ratio is a calculated measure at query time.
- A `semi_additive` metric may only be aggregated over dimensions *other than* its
  `over:` dimension (Spec 0019 (spec)-model-surface). The bare `over:` annotation is replaced by
  `SemiAdditivePolicy(over, rule)` with `rule ∈ {last, first, avg, max, min}`
  (`_bloomery-changes.md` D4); the guard checks the same
  invariant against `policy.over`, while the query-time lowering of `rule` is
  Spec 0028's. A metric that sums an inventory balance across time is an
  `AdditivityViolation`; the `semi_additive_inventory` fixture (Spec 0026) covers it.
- A `non_additive` metric declared without a `RatioSpec` (or an equivalent additive
  decomposition) is a `NonAdditiveWithoutComponents` error: with nothing additive to
  recompute from at query time, the metric could only ever be answered by storing
  it — which the first rule forbids.

Defense in depth: the IR-level check is authoritative, but emitters (Spec 0025)
additionally refuse to render a stored non-additive measure and propagate
`meta.additivity` into Cube output. Two independent refusals because this is the
failure mode that silently corrupts every dashboard built on the stored number.

### 5.5 Path-conflict-the-guardrail-that-does-not-raise

When a field has both a direct source column and a satisfiable recorded derivation
(spec §5.4), any silent choice is wrong: the two can disagree, and whichever the
compiler picks, the discrepancy becomes invisible. So the compiler emits **both**:

- the derived column under the field's name (the recipe is the recorded, auditable
  decision — Spec 0019's doctrine that resolution is decided upstream);
- a `<name>__direct` shadow column carrying the direct value;
- an `AuditIR(kind=RECONCILE)` comparing them, lowered to a target-native audit
  artifact that surfaces row-level disagreement.

This is still a guardrail — the invariant is "never pick one silently" — but the
correct refusal is refusing the *silence*, not the spec: both paths are individually
valid, so there is nothing for the author to fix at compile time. Raising here was
considered and rejected: it would force authors to delete information (the direct
column or the recipe) to make the error go away, which is strictly worse than
measuring the disagreement.

### 5.6 Range-sanity

Optional per-field `assert:` clauses — `min`, `max`, `not_null`, `enum` membership,
`regex` — lower into `AuditIR` entries (Spec 0020) that emitters render as
target-native audits (Spec 0025). The guardrail stage validates only that each clause is
**well-typed against the field's `LogicalType`** (Spec 0021): `min`/`max` require a
numeric or temporal field, `regex` a string field, `enum` members must be castable to
the field type. An ill-typed clause is an `AssertLoweringError` — batched with the
rest, because a range assertion that can never run is a silent hole in the audit net.

### 5.7 Worked-examples

Four violations and their exact messages (message format: leaf class, document-prefixed
source path per Spec 0019 (source)-paths, then the finding and the fix):

**Fan-out (spec §7.4).** `order_item.landed_cost = unit_price + shipping_cost`, where
`shipping_cost` lives on `order`, reached via `item_of_order` (`many_to_one`):

```
GrainMismatch at entity_model: entities.order_item.fields.landed_cost
  '+' combines 'unit_price' (grain: one row per line on an order) with
  'shipping_cost' from entity 'order' (grain: one row per order), reached via
  relationship 'item_of_order' (many_to_one) with no aggregation step.
  Joined to line grain, shipping_cost is duplicated once per line; any SUM over
  landed_cost overstates shipping by the line count.
  Fix: add an explicit aggregation/allocation over 'order_item', or declare the
  derivation on entity 'order'.
```

**Mart-level fan-out (D2).** `marts.order_items` (grain: `order_item`) lists
`shipping_cost` (grain: `order`) in its `measures`:

```
GrainViolation at entity_model: marts.order_items.measures.shipping_cost
  measure 'shipping_cost' has grain 'order' (one row per order), coarser than the
  mart's grain 'order_item' (one row per line on an order). Flattened into the mart
  it is duplicated once per line; any SUM overstates shipping by the line count.
  Fix: remove it from this mart's measures, or serve it from an order-grain mart
  (e.g. marts.orders).
```

**Unknown tax basis.** `order_item.margin = unit_price - supplier_cost`, where
`supplier_cost` has no `canonical:` link:

```
TaxBasisMismatch at entity_model: entities.order_item.fields.margin
  '-' combines 'unit_price' (tax_basis: net) with 'supplier_cost'
  (tax_basis: unknown — the field has no canonical: link, so no metadata
  propagates). Arithmetic combining unknown with any basis is refused.
  Fix: link 'supplier_cost' to a catalog canonical field carrying tax_basis,
  or add the field to the catalog.
```

**Stored non-additive metric.** A `MetricSet` materializes `average_order_value`:

```
AdditivityViolation at metrics: metrics.average_order_value
  metric is non_additive (ratio: net_revenue / order_count) and may not be
  materialized as a stored number — a stored average re-aggregates wrongly.
  Fix: store the additive components (net_revenue, order_count) and emit the
  ratio as a calculated measure; the Cube emitter does this automatically.
```

## 6. Tests

- Unit: 100% of guardrail branches (spec §7.1) — every rule's trigger and its nearest
  non-trigger (shared unit passes; declared-vs-absent currency passes; aggregated
  coarse operand passes), asserting leaf type, source path, and batching (two seeded
  violations → one aggregate carrying both, sorted).
- Execution (Spec 0026): `fanout_trap` now fails closed at compile time
  (`GrainViolation`), and its execution-level assertion is kept — the unguarded SQL is
  executed against DuckDB to show the 3×-wrong sum the compile error exists to prevent;
  `semi_additive_inventory` covers the `over:` rule; a path-conflict fixture executes
  both columns and the reconciliation audit.
- Property: guardrail output is deterministic — same draft IR twice yields
  byte-identical aggregate messages (violation ordering is load-bearing).

## 7. Docs

Explanation page `pages/explanation/guardrails.md`: one section per guardrail with the
failing spec, the exact error, and the fix — the worked examples above are the seed.
Must state plainly that guardrails cannot be downgraded to warnings, and why path
conflict produces two columns instead of an error (readers will file that as a bug
otherwise).

## 8. Out of scope

- **Cross-entity unit algebra** (deriving that currency/count is a valid `ratio` unit
  for division results) — v0.1 checks `+`/`-` coherence only; derived-unit inference
  can be added to the same walk if `ratio`-typed canonical fields appear in practice.
- **Configurable reconciliation tolerance** for path-conflict audits — v0.1 emits exact
  comparison; tolerance is an `AuditIR` parameter to add when a real catalog needs it.

## 9. Risks

- *False positives on legitimate coarse-grain arithmetic* (e.g. intentional per-line
  allocation) forcing verbose explicit aggregations. Accepted: the explicit expression
  is the audit trail; verbosity is the price of the guarantee, and the error message
  names the fix.
- *Path-conflict shadow columns read as clutter* and get manually dropped, silently
  restoring the single-path world. Mitigation: the reconciliation audit is emitted
  unconditionally with the shadow — removing one without the other is visible in
  `plan()` (Spec 0024) as a BREAKING drop.
- *`unknown`-poisons rule frustrates early adoption* (unmapped monetary fields refuse
  arithmetic). Accepted deliberately: the frustration is the feature — it forces
  catalog linkage exactly where money math happens.

## 10. About

- **Status:** ✅ Complete — shipped 2026-08-07 (M4, mart-level grain/fan-out and
  additivity checks with M5): all seven guardrails batched as designed, including the
  path-conflict double-emission with its reconciliation audit
  (`bloomery/guardrails/`).
- **Scope:** The guardrail stage (`bloomery/guardrails/`) — the compile-time checks that
  refuse arithmetic that parses, typechecks, and produces a number that is wrong: unit
  coherence, tax basis, currency, grain (fan-out), additivity, path conflict, and range
  sanity. Covers the checks' rules, the metadata they run on, the batched
  `GuardrailError` shape, and the one guardrail that emits instead of raising (path
  conflict). Does not cover how `unit`/`tax_basis`/grain reach the IR (resolution —
  Spec 0022; IR shape — Spec 0020), transform typing (Spec 0021), how `AuditIR` becomes
  target-native audits (Spec 0025), mart structure itself (Spec 0027), or the planner's
  query-time additivity lowering (Spec 0028).
- **Related:** `rfcs/_original-smelter-spec.md` §3.2, §5.4,
  §7.4; `rfcs/_bloomery-changes.md` D2, D4, D10; Spec 0019 (error)-hierarchy
  (error hierarchy, batching doctrine), Spec 0020 (`ColumnIR` metadata fields,
  `AuditIR`), Spec 0025 (emitter-side refusal), Spec 0026 (`fanout_trap`,
  `semi_additive_inventory` fixtures), Spec 0027 (mart structure the mart-level checks
  run on), Spec 0028 (query-time additivity lowering).

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

Ships in M4 (_bloomery-changes.md D10): "done when `fanout_trap`,
`semi_additive_inventory` fail closed with useful messages" —
`semi_additive_inventory` joins `fanout_trap` as the acceptance fixture. Metadata
carriers land earlier (M1, Spec 0020; propagation M3, Spec 0022), as do the mart spec
models the mart-level checks read (M1 spec layer, Spec 0027); emitter-side additivity
refusal lands with the M2/M8 emitters (Spec 0025).

## 13. Questions torve recorded

- **Q-1.** None blocking. Implementation is free to settle the AST-walk mechanics (visitor vs. pattern match on `exp` node types) and the exact `RECONCILE` audit SQL shape, as long as messages and batching semantics match this RFC. (settled by row 12)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 12.** Settled at implementation: `find_all` yields exactly the binary nodes a unit, tax or currency rule judges, and `audit_predicate` builds the SQLMesh violation form and the dbt assertion form of the reconcile check side by side so the two targets cannot drift. Cites row 2, row 7.
- **Row 13.** Until this row nothing said what `over` names: the guardrail stage checked only that the policy existed and that the expression did not aggregate `over` away, and the MetricFlow emitter alone looked the name up, by the date role's source column and on the owning mart only. Every listing mart rather than the owner for Spec 0050 row 9's reason — ownership is the cheapest mart, so checking it alone would let a `cost_hint` edit flip validity. `MartMissingTimeDimension` rather than a new class: the mart lacks the date role a measure on it needs, which is that class's case narrowed to one column. Cites row 6, row 11, Spec 0050 row 9.
- **Row 14.** #367. The catalog's units were `currency` and `count`, so a percentage had no unit to declare, and as an undeclared operand it was the unknown basis row 3 refuses beside money. The issue also offered a second fix: at `+`/`-`, skip leaves that appear only as factors of `*` or `/` beside a monetary operand. That would change what the guard accepts for every undeclared operand. It would pass `gross / unknown_money - cost`, where the quotient is not money at all. A declared unit is opt-in and says what the number is. Cites row 3.
- **Row 15.** #366. A many-to-one join multiplies no rows, but it copies the parent's value onto each child row. A SUM of a copied amount overstates it (`fanout_trap`'s 27.00 for 9.00), and a SUM of a rate times the child's quantity is the right number. The two have the same expression shape, so the guard cannot tell them apart without being told. The issue's proposal was to refuse only the one-to-many direction, which would compile the `fanout_trap`. The owner chose a catalog declaration over a per-metric acknowledgement (2026-10-29), so one declaration covers every template that reads the field. The guard first admitted one hop only. Each many-to-one hop reads one parent row per child row, so a chain of them reads one row of the far entity and copies its rate as one hop does; the shortest chain is what a refusal names. Cites row 5, row 3, Spec 0022 row 12.

This spec was moved from torve's `S-0023` at commit 2356858e; its amendments and execution landings stay in git there.
