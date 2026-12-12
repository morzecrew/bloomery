# Spec 0034 — The step registry: referenced implementations

- **Status:** ✅ Complete
- **Scope:** design; change feat(resolve). Moved from torve's `S-0034`.
- **Related:** none

---

## 1. Summary

Some cleansing genuinely is code — entity resolution, fuzzy matching, ML scoring.
Spec 0033's principle still governs: **specs describe, specs reference
implementations, specs never contain implementations.** A step is platform code, in
git, reviewed as code, described by a versioned manifest, referenced from tenant
specs by `use: ref@version`, and wired into the same DAG so lineage, `plan()`
diffing, and backfill still work. Bloomery receives manifests as a frozen
`StepRegistry` compile input (no dynamic loading, ever), trusts declared outputs at
compile time, and emits a wrapper that verifies the declaration at run time with a
non-optional contract assertion. Nondeterministic steps are refused at compile; a
step's pinned dependency hash is part of its identity, so a library bump restates
history exactly like a spec change.

## 2. Motivation

Every platform accumulates cleansing SQL and Python beside the generated models.
Left there, it drifts from the spec and is invisible to `plan()` — a step change
silently skips its backfill, the precise failure Spec 0033 (motivation) names. Pulled *into*
specs as code blobs, it becomes unreviewable, undeterminable, and an
arbitrary-code-execution surface fed by tenant data. Today `compile_project` has no
step input and the DAG (Spec 0022) cannot represent a node the compiler didn't lower
itself — real requirements ("resolve customers across source systems") have no home
that preserves the restatement guarantee the architecture is organized around.

## 3. Current state

- `compile_project(project, *, target, dialect, naming=None, catalog=None)` — no
  `steps` parameter ([`compile.py`](src/bloomery/compile.py) ~line 40).
- Artifacts are file-shaped text ([`emit/base.py`](src/bloomery/emit/base.py));
  `ArtifactKind` is `MODEL | AUDIT | CONFIG` — a generated `.py` wrapper fits `MODEL`
  with a `.py` path, no new kind needed (Spec 0025 row 2: artifacts as data).
- `plan()` is shipped (M9): `RESTATING` and `BackfillScope` exist
  ([`plan/model.py`](src/bloomery/plan/model.py)) — the classifier this RFC hooks
  into is real, so §12's ordering constraint is already satisfied.
- The transform whitelist (Spec 0021) is Tier 0 of the ladder; nothing above it exists.

## 4. Goals / Non-goals

**Goals**

**Goals:** every non-declarative implementation referenced, versioned,
contract-checked, and visible to `plan()`; zero dynamic loading; backfillability
preserved across steps — the load-bearing constraint.

**Non-goals**

bloomery sees manifests and macro bodies only); executing steps (bloomery emits
wrappers; SQLMesh runs them); static analysis of bodies for nondeterminism (caught
behaviorally, §6); sandboxing tenant code (structurally unnecessary — tenants cannot
supply code, D7).

## 5. Design

### 5.1 The-four-tier-ladder

Rule: **use the lowest tier that works.**

| Tier | Kind | Scope | Bloomery can | Use when |
|---|---|---|---|---|
| 0 | DSL transform | expression | typecheck fully | whitelist covers it (Spec 0021) |
| 1 | `sql_macro` | expression | **parse and typecheck** | one gnarly expression |
| 2 | `sql_model` | table | parse, infer schema | multi-step SQL, windows, recursive CTEs |
| 3 | `python_model` | table | **nothing — trust + verify** | fuzzy matching, ML, genuinely not SQL |

Tier 1 is free at runtime: the macro body is a SQL expression with named parameters;
bloomery parses it with sqlglot and splices it into the generated SELECT — the model
stays one query and column-level lineage sees straight through. Most "we need Python"
requirements turn out to be Tier 1 or 2 on inspection. Tier 3's real costs are named
and paid deliberately: data leaves the engine, becomes memory-bound, and loses
column-level lineage (`lineage: coarse`).

### 5.2 Step-manifest

Manifest and body live in the **platform** repo — not in bloomery, not in tenant specs:

```yaml
# steps/resolve_customers/manifest.yaml
ref: resolve_customers
version: 3
kind: python_model                 # sql_macro | sql_model | python_model
entrypoint: platform_steps.resolve_customers:resolve   # python_model only; imported at run time (§5.8)
determinism: pure                  # pure | seeded | nondeterministic
runtime_lock: sha256:a91f…         # hash of the pinned dependency set (§5.6)
inputs:
  raw: {grain: customer_source_row, requires: [source_system, source_id, email, name]}
outputs:
  customer:
    grain: customer
    key: [canonical_id]            # the grain's uniqueness key — what the contract enforces
    produces:
      canonical_id: {type: string, required: true}
      confidence:   {type: decimal(4,3)}
  customer_xref:
    grain: xref
    key: [source_system, source_id]
    produces: {source_system: {type: string, required: true},
               source_id: {type: string, required: true},
               canonical_id: {type: string, required: true}, method: {type: string}}
parameters:
  threshold: {type: decimal, default: 0.85, min: 0, max: 1}
lineage: coarse                    # coarse | column
```

Each output's `key` names the concrete columns over which its grain is unique — the prose
`grain` names the level; `key` is what `assert_step_contract` enforces (§5.4). `entrypoint`
(`"package.module:function"`, `python_model` only) names the platform function the
generated wrapper imports at run time (§5.8); registry build verifies it resolves (§5.3).

A tenant spec wires it and nothing more — `use: ref@version`, input/output bindings,
parameters within declared bounds, and optionally Spec 0033 quality rules on outputs
(the reason the two RFCs ship as a pair — quality applies at the escape hatch's edge):

```yaml
steps:
  - use: resolve_customers@3
    inputs:  {raw: silver.customer_raw}
    outputs: {customer: silver.customer, customer_xref: silver.customer_xref}
    parameters: {threshold: 0.9}
    quality:
      - {rule: expression, expr: "confidence >= 0.8", on_fail: flag, applies_to: customer}
```

### 5.3 Purity-the-registry-is-a-compile-input

Bloomery must not read step files from disk — that breaks hard invariant #1. The
caller assembles:

```python
@dataclass(frozen=True)
class StepRegistry:
    steps: Mapping[tuple[str, int], StepManifest]   # (ref, version) -> manifest
    macro_bodies: Mapping[tuple[str, int], str]     # sql_macro bodies, for parsing
    sql_bodies: Mapping[tuple[str, int], str]       # sql_model bodies, parsed at compile like macro_bodies

def compile_project(project, *, target, dialect, naming=None, catalog=None,
                    steps: StepRegistry = EMPTY_REGISTRY) -> tuple[EmittedArtifact, ...]: ...
```

A spec referencing `resolve_customers@3` when the registry holds only `@2` — or
nothing — is `UnknownStep` at compile time, **naming the available versions**. There
is **no dynamic loading path**: no import hooks, no entry points, no paths in specs.
That absence is what keeps tenant specs from ever becoming an
arbitrary-code-execution surface. The rule's scope is **compile time**: bloomery never
imports or executes step code while compiling — it consumes manifests and SQL text,
nothing else. Runtime import of platform-owned code by the generated model (§5.4's wrapper
importing the manifest `entrypoint`) is the normal SQLMesh execution path, not an
exception; and registry **build** — caller-side tooling — verifies each `entrypoint`
resolves before the registry ever reaches `compile_project`.

The constructor snapshots its mappings into an immutable, canonically sorted internal form
(tuple-of-pairs over a copied dict) at construction, and `StepManifest` — with every type
it nests (inputs, outputs, parameters) — is itself a frozen model, so the shallow snapshot
is sufficient: the copied structure blocks dict-level mutation, and frozen leaves block
value-level mutation. Together (and only together) they make compilation independent of
anything the caller does after construction; a snapshot over mutable manifests would not.

### 5.4 Trust-the-declaration-verify-at-runtime

Bloomery cannot infer a Python function's output schema, so: **compile time** trusts
`outputs.*.produces` and typechecks downstream models against it — the DAG stays
complete and `plan()` computes backfills across the step; at **run time** the
generated wrapper asserts reality matches the declaration:

```python
# generated python_model wrapper (an EmittedArtifact, models/silver/customer.py)
@model("silver.customer", kind="FULL", columns={...from manifest...})
def execute(context, **kwargs):
    from platform_steps.resolve_customers import resolve  # manifest `entrypoint`, imported at run time
    raw = context.fetchdf("SELECT * FROM silver.customer_raw")
    out = resolve(raw, threshold=Decimal("0.9"))
    assert_step_contract(out, MANIFEST)     # generated — not optional, not configurable
    return out["customer"]                  # this wrapper's declared output; customer_xref has its own (§5.8)
```

`assert_step_contract` checks, in order: every declared output present; no undeclared
outputs; column set matches exactly; types assignable; `required: true` columns
null-free; declared grain unique — uniqueness enforced over the output's declared
`key` columns (§5.2). **The assertion is non-optional and
non-configurable** — without it, `produces` decays into stale documentation within a
quarter: a claim that is checked is a commitment, a claim that isn't is a comment.
The checker lives in `bloomery/steps/contract.py`, a dependency-light module the
generated wrapper imports at target runtime (the only bloomery module intended for
import outside compilation). pandas does **not** join bloomery's runtime
dependencies: `contract.py` is emitted-code-facing and imports pandas lazily, inside
the generated wrapper's runtime path only; callers executing `python_model` steps
install the `bloomery[steps]` extra (pandas and nothing else), and compile-time use
of the registry needs no pandas. New errors, declared in `errors.py` per Spec 0019 row 3:
`UnknownStep` (compile), `StepDeterminismError` (compile), `StepContractViolation`
(runtime, raised only by generated code).

### 5.5 Determinism-tiers

| Tier | Meaning | Bloomery behaviour |
|---|---|---|
| `pure` | same inputs → byte-identical outputs | backfillable freely |
| `seeded` | deterministic given an explicit seed | seed **required** in the spec wiring (`StepDeterminismError` if absent); recorded |
| `nondeterministic` | reads clock, network, or unseeded RNG | **compile error** (`StepDeterminismError`) |

A nondeterministic step makes backfills disagree with original runs, which destroys
the ability to restate — the one capability the whole architecture is organized
around. Refusing it is not conservatism; it is the load-bearing constraint.

### 5.6 Runtime-pinning

A step's behaviour depends on its libraries — `rapidfuzz` changing a scorer between
minor versions silently changes entity-resolution output, and nothing in any spec
would show it. `runtime_lock` (a hash of the step-runtime dependency set, computed at
registry build time) is **part of step identity**: a dependency bump changes the step
fingerprint, which `plan()` classifies `RESTATING`, which triggers a backfill
(Spec 0024 amendment, appended when this ships). Correct behaviour, and invisible
without the lock.

The mechanism, precisely — this is how `plan()` sees a step change without
special-casing. Steps enter the IR as `StepIR` nodes (`ref`, `version`, `kind`,
`determinism`, `runtime_lock`, typed inputs/outputs — plus the **resolved parameters** as
canonically sorted `(name, value)` pairs with `Decimal`-as-str per the canon-bytes
doctrine, the recorded **seed** for seeded steps, and the input/output **wiring** as sorted
pairs) and the resolution DAG as
first-class nodes — an Spec 0022 amendment adds the node kind `step.<ref>`. That makes
them fingerprint-covered: an Spec 0020 amendment gives `ProjectIR` a `steps` tuple, so
any manifest change — including `runtime_lock` alone — changes `project_fingerprint`,
and `plan()` sees it as an ordinary structural IR diff; a parameter, seed, or wiring
change in the tenant spec is therefore a `RESTATING` diff exactly like a `runtime_lock`
bump. The hydration cache
(Spec 0031) self-invalidates by the same route: `HydrationKey.spec_fingerprint` shifts
automatically, so no new key component is needed — stated explicitly because it is
the part that would otherwise look like an omission.

### 5.7 Multi-tenant-rule-parameterize-never-fork

Steps are platform code. A tenant configures parameters; a tenant never supplies a
body. When a tenant needs something the library can't do, the step is generalized
into a parameterized form — never `resolve_customers_acme`. A requirement that
genuinely cannot generalize is a useful signal: it is bespoke consulting, not
product; knowing that explicitly beats discovering it in a directory of
near-identical step files. The payoff is the compounding-library loop: "tenant 1
needs custom matching → a parameterized step is written → tenant 2 sets
`threshold: 0.9` and reuses it. The library grows; the bespoke surface shrinks."

### 5.8 Emission-and-the-dag

> **Amended 2026-08-10 (D52):** "for SQLMesh only" is true of Tier 3 and of nothing
> else. Tier 1 was never target-specific — it is spliced at *lowering*, so by the time
> any emitter sees the IR it is already inside whichever model reads it. Tier 2 is a
> SELECT, and dbt is made of SELECTs: it emits there too, through the same
> parameter-substituted body, in a `config(materialized='table')` envelope. Cube is
> asked nothing, because it builds nothing.

`sql_macro` splices into the entity SELECT — still one query, lineage-transparent.
`sql_model` emits an ordinary model artifact from the registry `sql_bodies` entry (parsed
at compile like `macro_bodies`, schema-checked against `produces`). `python_model` emits a
**generated** SQLMesh
Python-model artifact — `.py` text, consistent with Spec 0025 row 2's file-shaped
artifacts — importing the manifest `entrypoint` at run time and wrapping it with the §5.4
contract assertion.

**Multi-output emission** (resolved; supersedes the draft's execute-exactly-once
constraint — see decision 16): each declared output gets its **own generated wrapper
model**; each wrapper imports the entrypoint, executes the step, and returns its own
output. Re-execution across the output models is semantically safe **for correctly
declared steps**: nondeterministic steps are compile-refused and seeded steps re-execute
with the same recorded seed, so pure/seeded ⇒ identical results. **Residual risk, stated
honestly:** the determinism declaration is trusted at compile and caught *behaviorally*
(§6's backfill-equivalence gate), so a step misdeclared as pure can slip through — and
where exactly-once would still have produced one internally consistent result per run,
N independent executions can produce *disagreeing sibling outputs within a single run*
(e.g. a `customer_xref` that references canonical ids the `customer` execution never
minted), which a per-table gate does not detect. Accepted for v1 with the mitigation
named: a cross-output referential consistency audit between sibling step outputs is the
demand-gated companion of the staging optimization — either lands if misdeclaration is
observed in practice. *(Amended by D40: the audit is built. The staging
optimization is not.)* `assert_step_contract` runs in **every** wrapper against **all**
declared outputs — cheap, and it catches a partial-output lie wherever the run starts.
The cost — N executions for N outputs — is documented; a single-execution staging
optimization is a demand-gated, named escape hatch, not built.

Step
outputs are entities in the DAG, grain taken from the manifest: downstream mappings,
marts, and metrics reference them like any silver entity, and Spec 0033 quality rules
attach at that boundary. Two steps declaring the same output relation is a compile
error (settles Document 5 §11.5 — explicitly refused, not implicitly assumed).

## 6. Tests

- **The adversarial fake-step battery** (Document 5 §8.7) — every liar fails loudly:
  extra column, omitted column, wrong type, null in `required`, duplicate grain keys,
  undeclared output table → each a named `StepContractViolation` at run time.
- **Nondeterminism is caught behaviorally**: a fake step reading `datetime.now()`
  passes the contract check but fails Spec 0033's backfill-equivalence merge gate —
  static analysis of bodies is explicitly out of scope, which is why that gate must
  stay merge-blocking.
- **Step golden fixtures live in the platform repo**, versioned with the step
  (`fixtures/v3/input_raw.csv`, `expected_*.csv`), runnable with no tenant, no
  catalog, no bloomery. Out of bloomery's suite; the registry owner's documented
  obligation, with the review rule: **a version bump requires new fixtures** — a `@4`
  reusing `@3`'s expected outputs is a review failure, because unchanged outputs
  should not have been a version bump.
- Bloomery-side units: `UnknownStep` naming available versions,
  `StepDeterminismError` both arms, wrapper-artifact goldens per kind, macro splice
  parse/typecheck, duplicate-output refusal.

## 7. Docs

A how-to on the migration path (Document 5 §9): **wrap, don't refactor** (manifest,
register `@1`, `lineage: coarse`, claim `pure` and *verify* it via the
backfill-equivalence gate rather than assuming) → get it into the DAG (`plan()` sees
it, backfills stop being manual) → push down the ladder (most SQL scripts collapse to
Tier 2; a surprising number of Python ones are Tier 1 expressions wearing a
dataframe) → extract declared rules as you go. The ladder explanation names Tier 3's
real costs; the reference page states parameterize-never-fork as policy.

## 8. Out of scope

- **A step SDK / decorator package** (`@step(...)`) — platform-repo tooling; bloomery
  consumes manifests, not decorators. Escape hatch: extract `steps/contract.py` into
  a micro-package if the runtime-import dependency chafes.
- **Registry build tooling** (computing `runtime_lock`, validating fixtures) — the
  registry owner's; bloomery validates what it is handed.
- **Steps depending on steps** — a step's inputs are entities; chains already express
  themselves through the DAG.

## 9. Risks

- *`produces` drift between manifest and body* — the exact risk the non-optional
  runtime assertion exists for; residual window is one run, not one quarter.
- *Runtime-import coupling*: generated wrappers import `bloomery.steps.contract`, so
  the step runtime must have bloomery installed. Accepted — dependency-light by
  construction; the §8 escape hatch is named.
- *Ladder erosion* — everything lands as Tier 3 because it's easiest. Mitigated by
  review policy (lowest tier that works) and Tier 3's visible costs.
- *Seeded steps misdeclared as `pure`* — caught behaviorally by the
  backfill-equivalence gate, not before one bad backfill; accepted, stated in docs.

## 10. About

- **Status:** ✅ Complete
- **Scope:** The escape hatch for logic that cannot be declared: the four-tier
  implementation ladder, the `StepManifest` contract, the frozen `StepRegistry`
  compile input (`compile_project` gains a `steps:` parameter), compile-time trust of
  declared outputs with a generated non-optional runtime contract assertion,
  determinism tiers (`nondeterministic` is a compile error), and `runtime_lock` in
  step identity so dependency bumps classify `RESTATING`. New package:
  `bloomery/steps/`. Amends Spec 0020 (`ProjectIR` gains a `steps` tuple —
  fingerprint coverage, §5.6), Spec 0022 (new DAG node kind `step.<ref>`, §5.6), and
  Spec 0024 (RESTATING trigger set); adds three errors to the Spec 0019 hierarchy. Step *bodies* live in the platform repo — never in
  bloomery, never in tenant specs — so this RFC covers the contract surface only.
  Ships as a pair with Spec 0033: the escape hatch is only safe because quality rules
  apply at its boundary.
- **Related:** `rfcs/_bloomery-quality-and-steps.md`
  (Document 5, §6, §8.7–§8.8, §9–§11); RFCs 0002, 0004 (Tier 0), 0007, 0008 (D2
  file-shaped artifacts), 0009 (backfill-equivalence gate), 0016;
  [`src/bloomery/compile.py`](src/bloomery/compile.py),
  [`src/bloomery/emit/base.py`](src/bloomery/emit/base.py),
  [`src/bloomery/plan/model.py`](src/bloomery/plan/model.py).
- **Origin:** Document 5 §6 (its M9.5 slot corresponds to this RFC's M13).

## 11. Decision-notes

_(Decision rows from here on are this document's row 1…; see `decisions.yaml`.)_

## 12. Phasing

Lands as **M13**, after Spec 0033 (M12) — quality rules must exist before the escape
hatch they guard — and depending on shipped `plan()`: the `RESTATING` machinery
exists since M9, so Document 5's "build steps after the classifier" rule is already
satisfied (its M9.5 label corresponds to this milestone). Order within M13: manifest
models + `StepRegistry` + `UnknownStep`/determinism checks; the three emission kinds
with wrapper goldens; then the `runtime_lock`/`plan()` amendment. Done when all §8.7
adversarial steps are refused loudly, a `runtime_lock` bump alone produces a
`RESTATING` plan, and step goldens are green in the platform repo.

## 13. Questions torve recorded

- **Q-1.** Exact `StepManifest` Pydantic surface (parameter-bounds grammar, `requires` strictness) — implementation settles within §5.2's shape. (settled by row 58)
- **Q-2.** ~~Whether `sql_model` bodies take parameters via Jinja or sqlglot placeholder substitution~~ — **settled 2026-08-09 by D47: sqlglot placeholders.** Left open, it was not a choice pending a decision but a silent hole: nothing substituted, and nothing refused a body that expected it. (settled by row 47)

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 57.** `StepInput` documented the bound as checked and nothing read it; the owner decided it is enforced (2026-09-29). An unknown relation passes because its columns are nobody's to know here, and the reserved columns a silver relation carries depend on its quality configuration, which the lowering decides. Cites row 3, Spec 0025 row 3.
- **Row 58.** The `_check_parameters` docstring calls bounds the enforcement half of parameterize-never-fork, a contract only if a value outside them is an error, and `Decimal` keeps floats out as Spec 0020 row 5 requires; the `requires` half of the question is settled by Spec 0034 row 57. Cites row 2, row 7, Spec 0020 row 5, row 57.
- **Row 59.** row 36 made a step output an entity that marts and downstream models reference like any other, and the reference check was the one place still reading only authored entities (#362). The columns are split from the name for row 49's reason: only the manifest says what an output produces. The refusal is the cycle and not the step, since a referential rule is a LEFT JOIN inside the dependent's model and a coverage audit declares the referenced side in its `depends_on` (Spec 0033 row 90): a parent computed from elsewhere builds first, and one computed from the dependent cannot. Cites row 36, row 49, row 57, Spec 0033 row 90.
- **Row 60.** #403. A free string compiled any typo, and an integer code bounded by row 58 was checked but unreadable in the spec, a diff or an agent's edit. Checking in the platform before saving a revision misses a spec edited by hand. The default is checked in the manifest because the compile checks only wired values, so every wiring that leaves the parameter out would run with a name the step never handles. Cites row 7, row 15, row 58.
- **Row 61.** A required input is found in the body by the relation its wiring binds, and an unbound one has none, so its name is the only mark left (#402). The empty relation needs the types the columns are cast to, and the bound relation has to take them because the body is one text for both. A python_model's wrapper reads every input from a bound relation, so it has nowhere to put an empty one. Cites row 11, row 57.

This spec was moved from torve's `S-0034` at commit 2356858e; its amendments and execution landings stay in git there.
