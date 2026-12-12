# Spec 0029 — CompiledSemantic: serializable planner artifact

- **Status:** ⛔ Superseded by Spec 0031
- **Scope:** design. Moved from torve's `S-0029`.
- **Related:** none

---

## 1. Summary

A frozen, deliberately narrow projection of `ProjectIR` that the planner consumes at request
time, serializable to canonical JSON bytes with `loads(dumps(cs)) == cs`, byte-deterministic
`dumps`, a hard `IncompatibleArtifact` refusal on version mismatch, and a CI-asserted
hydration budget of `loads` < 5 ms for a realistic model.

## 2. Motivation

This is the change that decides whether the platform reaches thousands of tenants (D5).
Cube's scaling ceiling comes from keeping every tenant's compiled model resident in memory —
single-digit to dozens of MB per tenant for compile/SQL/result caches, ~1–10 rps per API
node — forcing a sharded API + refresh-worker topology at hundreds of tenants. If the
compiled artifact is cheap to serialize and rehydrate, per-tenant state becomes a
**per-request LRU entry instead of resident memory**, and the ceiling moves by an order of
magnitude. The budget is load-bearing: per assumption #3 of the changes doc, `loads` at
50 ms instead of 5 ms kills the per-request LRU model. Size drives hydration time, so
`CompiledSemantic` carries everything the planner reads and nothing else — no source specs,
no catalog, no mapping lowering, no emit envelopes.

## 3. Current state

Greenfield module. Spec 0020 pins `ProjectIR`, `SqlExpr`, `project_fingerprint`, and the
determinism rules; its §4 non-goal excludes IR (de)serialization — specs are the durable
artifact, an IR is always recomputable. Spec 0028 defines `NativePlanner.plan` and defers
whether the hot path takes the full `ProjectIR`. Spec 0026 reserves the `perf` marker with no
benchmarks yet; `tests/bench/` does not exist; `errors.py` has no artifact error.

## 4. Goals / Non-goals

**Goals**

**Goals**

- `CompiledSemantic` + `compile_semantic` / `dumps` / `loads` in `bloomery/ir/semantic.py`,
  all four public API (spec §8 grows by exactly these).
- Round-trip and determinism contracts, property-tested ( tier 3).
- `loads` < 5 ms for ~30 entities / ~60 measures / ~8 marts, asserted in CI.
- Fail-closed versioning: `IncompatibleArtifact` on mismatch, never a migration.

**Non-goals**

- A stable cross-version wire format — same stance as the IR (Spec 0020 non-goal); the layout
  may change any release, which is exactly why `loads` refuses instead of migrating.
- IR serialization — `CompiledSemantic` is a *projection*; `ProjectIR` never touches disk.
- A caching tier or LRU implementation — the control plane owns storage and eviction;
  bloomery ships the value object and the codec (hard invariant #1, no I/O).

## 5. Design

### 5.1 Shape

Frozen slotted dataclasses per Spec 0020 row 1, with Spec 0020 row 4's ordering rules applied — a
deliberate divergence from D5's sketch, which used `Mapping[str, ...]` for measures and
dimensions. Mappings are banned in IR-adjacent value objects: sorted tuples of
`(name, value)` pairs keep the artifact hashable, `==`-comparable, and trivially canonical.

```python
# bloomery/ir/semantic.py

@dataclass(frozen=True, slots=True)
class CompiledSemantic:
    """Everything the planner needs, and nothing else. No source specs, no catalog."""
    marts: tuple[CompiledMart, ...]                          # sorted by name
    measures: tuple[tuple[str, CompiledMeasure], ...]        # sorted by name
    dimensions: tuple[tuple[str, CompiledDimension], ...]    # sorted by name
    fingerprint: str        # project_fingerprint of the source ProjectIR (Spec 0020 row 3)
    bloomery_version: str   # importlib.metadata version at compile time

def compile_semantic(ir: ProjectIR) -> CompiledSemantic: ...
def dumps(cs: CompiledSemantic) -> bytes: ...
def loads(data: bytes) -> CompiledSemantic: ...   # raises IncompatibleArtifact
```

What the leaves carry — the planner's working set from Spec 0028's algorithm (validate →
select → lower → build), nothing more:

- `CompiledMart`: name, physical relation, grain, `cost_hint: int` (selection tie-breaking),
  flattened column names + `LogicalType`s — Spec 0027's post-flatten reality, joins burned in.
- `CompiledMeasure`: name, grain, agg, additivity policy — `Additivity` plus
  `SemiAdditivePolicy` / `RatioSpec` where applicable (D4) — and the measure expression as
  dialect-neutral `SqlExpr` text (Spec 0020 (sql)-expressions-in-the-ir-sqlexpr), re-parsed at plan time.
- `CompiledDimension`: name, type, role-qualified column names per mart (`ordered_month`,
  `shipped_month` — D3), so `AmbiguousDimension` errors can name the available roles.

Deliberately stripped: transform chains, mapping provenance, audits, unreachable metrics,
relationships (flattening already consumed them), partition specs, emit envelopes. The
planner reads none of these; every stripped field is hydration time saved.

### 5.2 Serialization-canonical-json

`dumps` emits canonical JSON: keys sorted, compact separators (`(",", ":")`), UTF-8, one
trailing `\n` never (bytes, not an artifact file). No floats exist (Spec 0020 row 5): `Decimal`
serializes as strings, ints as ints. `loads` rebuilds the frozen dataclasses; tuple sort
order is re-imposed on load so equality never depends on producer behavior.

**Alternatives considered.** *pickle* — rejected on D5's reasoning: not safe across versions
(arbitrary code on load) and not deterministic (memoization, protocol drift). *msgpack* —
allowed by D5 and faster to parse, but a runtime dependency for an unproven need; JSON is
stdlib, human-diffable in a cache inspector, and expected to clear the budget for an
artifact this narrow. **msgpack is the named escape hatch**: if the §6 benchmark cannot meet
5 ms on JSON, the codec swaps behind the same `dumps`/`loads` signatures — a codec change
invalidates caches like any release (§5.3), by design.

### 5.3 Versioning-refusal-cache-key

```python
class IncompatibleArtifact(BloomeryError): ...   # declared in errors.py (Spec 0019 row 3)
```

`loads` compares the artifact's `bloomery_version` against the running package version;
mismatch raises `IncompatibleArtifact` naming both versions. It **never migrates**. The
caller's contract: specs are the durable artifact, compiled semantics are cache — on
mismatch, recompile from specs (parse → resolve → `compile_semantic`) and overwrite the
entry. Cache key recipe for the control plane, documented with the API:

```python
cache_key = sha256(spec_fingerprint + bloomery_version + "semantic")
```

(the `"semantic"` suffix reserves the namespace for future artifact kinds).

### 5.4 Planner-input

`NativePlanner.plan` accepts `ProjectIR | CompiledSemantic` (settles Spec 0028's deferred
question). Given a `ProjectIR` it calls `compile_semantic` internally — the convenience path
for tests and small callers. The hot path takes `CompiledSemantic` directly: the control
plane hydrates from cache and never touches the IR at request time. The planner reads only
`CompiledSemantic` fields internally, so the convenience path cannot drift from the hot one.

## 6. Tests

- **Property ( tier 3):** for generated valid projects: `loads(dumps(cs)) == cs`
  (structural equality); `dumps(cs)` byte-identical for a given `cs`;
  `dumps(compile_semantic(ir))` byte-identical for a given `ir`. Cross-process determinism
  joins the Spec 0020 (determinism)-tests-the-enforcement subprocess test: differing `PYTHONHASHSEED` values must produce
  identical `dumps` bytes.
- **Unit:** version-mismatch → `IncompatibleArtifact`; truncated/garbage bytes → typed error,
  never a bare `json.JSONDecodeError`; stripped fields provably absent from the bytes.
- **Benchmark (M6 gate):** `tests/bench/test_hydration.py` — `bench` is a new directory in
  the Spec 0026 row 2 tree, marked `perf` so it runs in the scheduled job, not the inner loop
  (Spec 0026 row 3). The realistic-model fixture (~30 entities / ~60 measures / ~8 marts) is
  generated programmatically, not authored YAML. Measure `loads` via `time.perf_counter`
  over N=50 iterations, assert on the **median**: ceiling 5 ms locally, a documented relaxed
  multiplier (3×) on shared CI runners. A regression fails CI.

## 7. Docs

API reference for the four public names with the cache-key recipe and the
recompile-on-mismatch contract, worded honestly: the byte format is *not* stable across
bloomery versions and must never be treated as an export format. The determinism explanation
page (Spec 0020 (docs)) gains a paragraph on artifact determinism.

## 8. Out of scope

- **msgpack codec** — named escape hatch (§5.2), built only if the benchmark forces it.
- **Artifact compression** — the control plane may gzip entries; bloomery hands over bytes.
- **Cross-version migration** — would require freezing the layout (non-goal); revisited only
  if recompile-on-miss is ever measured too slow at fleet scale.

## 9. Risks

- *JSON parse dominates hydration; the 5 ms budget fails.* Mitigation: the artifact is
  deliberately narrow (§5.1) and the bench gate catches bloat the day it lands; msgpack is
  the pre-named fallback with no API change.
- *Version-string coupling to release cadence — every release invalidates every cached
  artifact.* Accepted: recompile from specs is cheap, and silent cross-version reuse is the
  failure mode this design refuses.
- *CI timing flakiness on the bench.* Mitigation: median over 50 iterations plus the
  documented 3× CI multiplier; the assertion tests a regression cliff, not a microsecond.

## 10. About

- **Status:** ❌ Superseded by Spec 0031 — the MetricFlow pivot (_bloomery-metricflow-pivot.md R5) replaced the bespoke CompiledSemantic artifact with MetricFlow's transformed manifest; the surviving principles (deterministic serialization, never-migrate, LRU scaling) carry over to Spec 0031.
- **Scope:** `bloomery/ir/semantic.py`: the `CompiledSemantic` artifact — everything the
  `NativePlanner` (Spec 0028) needs and nothing else — plus `compile_semantic(ir)`,
  `dumps(cs) -> bytes`, `loads(data) -> CompiledSemantic`, the `IncompatibleArtifact` error
  (declared in `errors.py` per Spec 0019 row 3), the widening of `NativePlanner.plan` to accept
  `ProjectIR | CompiledSemantic` (settling the input question Spec 0028 defers), and the
  hydration benchmark `tests/bench/test_hydration.py`. Does not cover mart modelling
  (Spec 0027), planning itself (Spec 0028), or IR serialization for external consumers — the
  Spec 0020 non-goal stands; this artifact is a private cache format.
- **Related:** `_bloomery-changes.md` D5 (source), D1, D10 M6;
  Spec 0019 (errors), Spec 0020 (fingerprint, determinism), Spec 0026 (markers, property tier),
  Spec 0027 (mart IR), Spec 0028 (planner).
- **Origin:** D5 of the implementation-changes document; the Cube rejection analysis in its §0.

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

Ships as milestone M6 (D10): `semantic.py`, `IncompatibleArtifact`, the property contracts,
and the hydration benchmark land together — M6 is done when `loads` is under 5 ms, asserted
in CI. Depends on Spec 0027 (mart IR) and Spec 0028 (planner); the §5.4 planner widening
amends the Spec 0028 port in the same PR.

## 13. Questions torve recorded

- **Q-1.** None blocking. Implementation is free to settle the exact JSON field spelling and the `CompiledMart`/`CompiledMeasure`/`CompiledDimension` field lists, provided §5.1's carried/stripped split and the §11 contracts hold. (open)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

This spec was moved from torve's `S-0029` at commit 2356858e; its amendments and execution landings stay in git there.
