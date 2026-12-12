# Spec 0002 — Multi-project composition

- **Status:** ✅ Complete
- **Scope:** design; change feat(resolve). Moved from torve's `S-0002`.
- **Related:** informed by Spec 0001

---

## 1. Summary

One project reading entities, marts or metrics that another project publishes: what may
cross the boundary, and what a compile means once something does. The boundary is an
explicit export list somebody wrote; what crosses is the upstream's compiled IR, handed
to `compile_project` as an argument the way a `StepRegistry` already is; and the
downstream fingerprint takes the upstream fingerprint whole, which is the decision the
rest follows from. Two of the five phases have landed — the export list and the import
declaration with its refusals — and the three that remain are resolution and lineage,
the composed fingerprint, and the emitted reference.

## 2. Motivation

**The single-project assumption is load-bearing in three places and stated in none.**
`load_project` reads one directory; `build_project_ir` resolves every reference within
one `ProjectIR`; `project_fingerprint` hashes one project's IR. Each is correct and none
of them says "one project" as a decision, so a platform team publishing conformed
dimensions and a domain team building marts on them have to be one spec directory or two
disconnected ones.

**The refusals get better, which is the part worth building for.** Without composition a
domain project declaring its own `customer` beside the platform's is two entities that
happen to share a name, and nothing notices. With it, that is a collision the guardrail
stage refuses — and `plan()` can answer the question a platform team actually has: which
downstream projects does changing the platform's `customer` grain break.

**A compiler whose guarantee is byte-identical artifacts from identical inputs has to say
what the inputs are** once one project reads another. That is the whole design, and the
reason a dictionary lookup is not the answer.

## 3. Current state

**Implemented (2026-09-28).** Every phase landed through #172, #188 and #204; the landing records
under `execution/` are the evidence, and `implementation: complete` above is the
status. What follows is the state as the design was accepted, kept as written.

Measured against `main` at c11040d0 (#172, 2026-09-23). Every phase has landed;
`implementation` stays `partial` because row 10 — the producer's dbt project name on
the exports document — is an author's row with no phase behind it yet: the dbt
target's two-argument `ref()` and `dependencies.yml` still name the local alias, and
resolve only where the upstream's dbt project happens to be named so. row 9's guards
are landed.

Before that, as measured on 2026-09-18:

- **The upstream half exists.** `src/bloomery/spec/exports.py` carries `Exports` and
  `ExportSet`; `src/bloomery/guardrails/exports.py` refuses a name the project does not
  declare with `DanglingExport` (`src/bloomery/errors.py`). `ExportsIR` reaches
  `ProjectIR` — the field that took `bloomery_ir_version` to 17, since moved on to 19 by
  later work (`src/bloomery/ir/nodes.py`). `tests/fixtures/ecom_basic/exports.yaml`
  carries a real list, and every artifact that fixture emits is byte-identical but the
  fingerprint.
- **The downstream declaration exists and refuses.** `src/bloomery/spec/imports.py`
  carries `Imports` keyed by a local alias; `src/bloomery/guardrails/imports.py` raises
  `UnknownUpstream`, `UnexportedImport` and `ImportCollision`
  (`src/bloomery/errors.py`). `upstream: Mapping[str, ProjectIR]`
  threads `compile_project` → `build_project_ir` → `pipeline` → `check_guardrails`
  (`src/bloomery/compile.py`). There is no `ProjectIR.imports`: an import list is
  local, read by this project's own guardrails and never by a further downstream.
- **Nothing consumes an import yet.** `build_project_ir` still resolves every reference
  against the IR it is building, so a mart cannot name an imported entity. Lineage node
  ids are `<kind>.<name>` with no project component
  (`src/bloomery/resolve/graph.py`), and `check_lineage_names` knows the kind
  prefixes and nothing about a project one. `project_fingerprint` hashes one `ProjectIR`
  and is called with one argument (`src/bloomery/compile.py`). No emitter has a
  cross-project reference shape.
- **The fixture that proves the downstream side is deliberately unreachable.**
  `tests/fixtures/cross_project/downstream/imports.yaml` is nested one level deeper than
  every other fixture and named in `NON_SPEC_FIXTURES`
  (`tests/support/compiling.py`), because a project carrying an imports document
  cannot compile without an upstream and must not be swept by the sweeps that compile
  every top-level fixture directory.
- **The CLI cannot compile an importing project.** `bloomery compile` calls
  `compile_project` with no `upstream`, and there is no value for it to pass: no IR
  deserializer exists in the tree.

## 4. Goals / Non-goals

**Goals**

A project may declare a dependency on another project's published surface and reference
entities, marts and metrics from it. The surface is explicit, and a reference to
something not exported is refused naming the export list. Determinism holds, with the
upstream input named in the fingerprint. Cross-project name collisions and grain
conflicts become refusals. `plan()` answers "what does changing this break" across the
boundary.

**Non-goals**

A registry, a package manager or distribution: how the upstream artifact reaches the
downstream compile is the caller's problem — a path, a checkout, a CI artifact — and
bloomery reads what it is handed. Reading over a network, of any kind. Resolving cycles:
two projects importing each other is refused, not resolved. Cross-project quality
composition: an upstream entity's reject table stays upstream, and the downstream reads
the entity, never its quality surface. Runtime federation: both projects still compile
to relations in one warehouse.

## 5. Design

### 5.1 What-crosses

An **export list**, declared upstream, and never "everything public by default": a
project that exports its whole spec has no boundary, and its first refactor breaks
four teams. What may be exported is an entity, a mart or a metric — never a mapping,
a step or a quality surface, because those are how a thing is built rather than what
it is.

The rule needs no check, and that is the point of grouping by kind: there is no key
to put a mapping under. The grouping also disambiguates, since the three namespaces
are separate and a bare list would make `revenue` mean a metric or a mart depending
on who read it.

A rollup is on neither list. Execution settled it as unexportable for now and said
why in `logs/T-0059.md`: admitting one is a grammar change with legs into the dbt
emitter's reference lowering and into `plan()`'s change subjects, which is exactly
the shape the last phase gives an export.

### 5.2 How-it-is-handed-over

A compiled artifact of the upstream project — its IR — passed to `compile_project` as
an argument, the way a `StepRegistry` already is. Not a path bloomery opens, and not
the upstream's spec documents: re-resolving those downstream would make the
downstream compile depend on the upstream's mappings, which the boundary says are not
part of it.

This is the same shape as dbt's manifest and for the same reason: the boundary is
what was built, not what was written.

In the tree the upstream arrives as an in-process `ProjectIR` keyed by the local
alias, because there is no IR deserializer — `ir/fingerprint.py` hashes a `ProjectIR`
and nothing reads one back. A wire format is a separate feature the caller owns, and
until it exists the CLI has no value to pass.

### 5.3 The-fingerprint

"Same specs in, byte-identical artifacts out" needs "specs" to include the upstream.
So the downstream fingerprint is over its own IR **and** the upstream fingerprint.
That value is already computed, already in every upstream artifact header, and
already exactly what the upstream compiled to.

Both being *IR* fingerprints is what makes composing them meaningful rather than
merely possible: an upstream whose documents were reformatted, but whose IR did not
move, disturbs nothing downstream.

The consequence, stated because it will surprise someone: an upstream change that
alters nothing the downstream reads still moves the downstream fingerprint. That is
the honest answer — a fingerprint is an identity, not a diff — and the alternative,
hashing only the exports the downstream touched, makes the fingerprint depend on
analysis and stop being a cheap identity.

### 5.4 Node-ids-and-refusals

Lineage node ids gain a project component for imported nodes only. Local ids keep
their spelling, so every existing id and every published citation stays valid —
`bloomery lineage --node metric.gross_revenue` is a documented invocation, and
re-spelling the ids the whole ecosystem stores to make room for a new kind of node is
the change the namespace guard already refused to make once.

`check_lineage_names` extends to refuse a local name colliding with an imported one,
which is the refusal the motivation names as the payoff. Two upstreams supplying one
name is the same ambiguity and worse, because each upstream's file is correct on its
own; the landed import guard already refuses it, ahead of any row saying so.

Grain conflict is the second refusal: a downstream mart over an imported entity is at
that entity's grain, and the grain rule applies across the boundary unchanged. It
belongs to the resolution phase rather than to the declaration phase, because until
an imported entity is nameable by a mart the refusal has no reachable input — a mart
naming one fails earlier, as an unresolved reference.

### 5.5 Targets

- **dbt**: `ref('upstream_project', 'model')`, plus the `dependencies.yml` entry that
  makes it resolvable. A different call shape from the local `ref()`, so the reference
  map gains a project component rather than a special case.
- **SQLMesh**: the imported relation is named directly. SQLMesh has no cross-project
  reference and composes by config, so the relation exists in the warehouse under the
  naming policy both projects share — which is a constraint worth stating rather than
  a mechanism.
- **Cube and MetricFlow**: an imported mart is a mart. Nothing special.

## 6. Tests

- **Unit.** Export-list enforcement and collision refusal already stand in
  `tests/unit/test_spec/test_exports.py`, `tests/unit/test_spec/test_imports.py`,
  `tests/unit/test_guardrails/test_exports.py` and
  `tests/unit/test_guardrails/test_imports.py`. What remains is the grain conflict across
  the boundary, in `tests/unit/test_guardrails/test_grain.py`, and the imported-node
  refusals in `tests/unit/test_guardrails/test_lineage.py`.
- **Resolution and lineage.** `tests/unit/test_resolve/test_build.py` for an imported
  name resolving, `tests/unit/test_resolve/test_graph.py` and
  `tests/unit/test_resolve/test_lineage.py` for the project component on an imported node
  id and for local ids keeping their spelling.
- **Fingerprint.** `tests/unit/test_ir/test_fingerprint.py`: the downstream moves when
  the upstream does, and is byte-identical when neither moves. That is the composed-
  fingerprint decision as a test rather than as a paragraph.
- **Golden.** A two-project fixture under `tests/fixtures/cross_project/`, both projects'
  artifacts, beside the `downstream/` half that already exists.
- **The corpus is the regression.** A single-project compile must stay byte-identical:
  `uv run pytest tests/golden -q` over every fixture that carries neither document is the
  claim most worth pinning in a change this size, and it is why the export list's arrival
  was measured as a fingerprint-only golden diff rather than asserted.
- **e2e, out of a sandbox's reach.** `dbt parse` over the pair with `dependencies.yml`,
  because a cross-project reference that resolves in bloomery and not in dbt is the
  failure mode that matters. It needs Docker, so it is CI's, never a phase's acceptance.

## 7. Docs

A how-to on publishing a surface and consuming one — the second half has no subject until
resolution lands, which is why the landed phases added no page. The determinism page
gains the composed fingerprint's consequence, in the section that defines what "same
specs" means. The naming page gains the shared-policy constraint. Every error class the
phases add is owed a row in `pages/docs/reference/errors.md` by the docs floor gate, and
the four that exist already have theirs.

## 8. Out of scope

Registries, packaging, and versioning of the exported surface beyond the fingerprint.
Network access of any kind. Cross-project quality surfaces. A serialized form for the IR
— without one the CLI cannot hand an upstream to a compile, which is a real gap this
document names and does not close.

## 9. Risks

- **Fingerprint churn.** Composing the upstream fingerprint whole makes every upstream
  change move every downstream fingerprint, including changes to nothing the downstream
  reads. Acceptable and surprising; the mitigation is the docs meeting it head on rather
  than a cheaper rule, because the cheaper rule makes a fingerprint depend on analysis.
- **Naming-policy coupling.** Two composing projects must agree on a naming policy and
  nothing enforces it. A refusal is possible only if the upstream IR records the policy
  it was compiled under — worth deciding at build time rather than discovering at run
  time, and left open below.
- **Scope creep into a package manager.** "How do I get the upstream artifact" is a real
  question with a tempting answer. The non-goal is the mitigation and it will be tested.
- **The blast radius is the whole compiler.** Loading, resolution, lineage,
  fingerprinting, planning, three emitters. That is the risk that argues for the phasing
  below — refusals before references — and the two landed phases are evidence the
  ordering works: neither moved an existing artifact except by an IR version bump.

## 10. Provenance

This document is a backfill. Its source is the accepted design record
`rfcs/0059-multi-project-composition.md`, numbered 0059, whose status row in
`rfcs/INDEX.md` reads "In progress". Every decision row below is that document's own
table carried across with the grade its owner gave it; no grade was raised, and the
row texts are its sentences tightened rather than rewritten. The prose sections are
its summary, motivation, current state, goals, tests, docs, out-of-scope and risks,
with the current state re-measured against the tree rather than copied.

Two of its five phases have landed, which is why `implementation` reads `partial`:

- **P1, the export list**, landed 2026-09-16 in pull request 124, commit `ff6e6fe2`,
  executed as task T-0059 with its log at `logs/T-0059.md`. Drift 0.
- **P2, the import declaration and its refusals**, landed in pull request 125, commit
  `fb4c6aca`, executed as task T-0061 with its log at `logs/T-0061.md`. Drift 0. The
  source document's own header was not updated for it and still names only P1; the
  tree and the log are the record, and this section is where they are reconciled.

The rows governing those two phases are carried here in full, because a landed phase's
rows still govern their paths. Only the phasing is limited to what has not landed, so
it begins at 3.

Execution proposed four rows across the two logs that the source document's owner has
neither accepted nor refused. They are not written into the decision list — appending
a row nobody accepted would launder a proposal into a decision — and are carried
below as open questions instead, each naming the log that forced it.

## 11. Alternatives

- Everything public by default, with no export list Rejected because A project that exports its whole spec has no boundary at all, and its first refactor breaks every consumer. The surface has to be a list somebody wrote, so that a name absent from it is not exported however public it looks from inside.
- Handing the upstream's spec documents to the downstream compile Rejected because Re-resolving them downstream would put the upstream's mappings, steps and quality surfaces inside the boundary — all three of which are how a thing is built rather than what it is. The boundary is what was built, not what was written.
- A path the downstream compile opens and reads Rejected because Compilation is a pure function of its inputs and performs no I/O; the upstream is a value passed to `compile_project`, exactly as a step registry is.
- Hashing only the exports the downstream actually touched Rejected because It removes the churn and costs the property that makes a fingerprint worth having: it would depend on analysis rather than on identity, and two compiles that read the same upstream differently would disagree about what the upstream was.
- Resolving import cycles rather than refusing them Rejected because A cycle among projects is a modelling mistake, not a scheduling problem, and the resolution would have to invent an order nobody wrote.
- Letting a downstream project extend an imported entity by adding fields Rejected because It is what people will want, and it makes the boundary a subclassing relationship — a much larger claim than a dependency needs. Left open below rather than closed for good.
- A registry, a package manager, or any form of distribution Rejected because How the upstream artifact reaches the compile is the caller's, and a tempting answer to a real question is how this design grows into a different project.

## 12. Questions torve recorded

- **Q-1.** Should the upstream IR carry the naming policy it was compiled under, so a mismatch between two composing projects is a refusal rather than a run-time surprise? (settled by Spec 0085 row 6)
- **Q-2.** May a downstream project extend an imported entity — adding fields — or only read it? Extension makes the boundary a subclassing relationship. (settled by row 11)
- **Q-3.** Should `bloomery resolve` report imported-but-unused exports? It is the upstream's dead code, visible only downstream. (open)
- **Q-4.** Accept or refuse the row execution proposed in `logs/T-0061.md`: a name supplied by two upstreams is a collision, proposed LOCKED. The guard already refuses it; the source document's text names only the local-against-imported case. (settled by row 12)
- **Q-5.** Accept or refuse the row execution proposed in `logs/T-0061.md`: grain conflict belongs to the resolution phase, proposed ASSUMED, because it has no reachable input until an imported entity is nameable by a mart. The phasing below already places it there; the row is what would make that a decision rather than an arrangement. (settled by row 13)
- **Q-6.** Accept or refuse the row execution proposed in `logs/T-0061.md`: the cycle refusal is satisfied by construction for a fresh compile, proposed ASSUMED, and a stale cycle is out of reach until a project has an identity. (settled by A-5)
- **Q-7.** Accept or refuse the row execution proposed in `logs/T-0061.md`: the CLI cannot compile an importing project until an IR has a serialized form, proposed OPEN. The out-of-scope section names the gap; no row carries it. (settled by A-5)

## 13. Invariants

- **I-1.** A project carrying neither an exports nor an imports document compiles byte-identically to what it compiled before composition existed; the golden corpus is that test, and only a deliberate IR version bump may move a fingerprint in it Governs `tests/golden/**`, `src/bloomery/emit/**`. Checked by `uv run pytest tests/golden -q`.

## 14. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Carried from row D1 of the source design record. The landed phase made the rule the document's shape as well as a check — there is no key to put a mapping under — and the fixture exports four of its six eligible names so that a lowering which exported everything would be visible.
- **Row 2.** Carried from row D2 of the source design record. Execution checked the "serialized" wording against the tree and found no IR deserializer: the point of the row is what crosses, which an in-process `ProjectIR` satisfies exactly, and a wire format is a separate feature the caller owns.
- **Row 3.** Carried from row D3 of the source design record. A fingerprint is an identity, and making it depend on which exports were touched makes it depend on analysis — two compiles that read the same upstream differently would then disagree about what the upstream was.
- **Row 4.** Carried from row D4 of the source design record. Execution recorded that the refusal is satisfied by construction for a fresh compile — an upstream arrives as a built IR, so neither of two mutually importing projects can be built first — and that the stale case needs a project identity the tree does not have; the row stands and the check is not yet written. See the open questions.
- **Row 5.** Carried from row D5 of the source design record. A quality surface is how a thing is built rather than what it is, which is the same argument that keeps mappings and steps off the list.
- **Row 6.** Carried from row D6 of the source design record, which grades it ASSUMED. The namespace guard already refused to re-spell the ids the ecosystem stores once, and that is the precedent this follows; the alias is held to a bare identifier so a project component needs no quoting.
- **Row 7.** Carried from row D7 of the source design record, which grades it ASSUMED and defers the enforcement question. It is the first open question below, and it is the one the emitting phase makes live.
- **Row 8.** Carried from row D8 of the source design record. "How do I get the upstream artifact" is a real question with a tempting answer, and the non-goal is what keeps this design from growing into a different project.
- **Row 9.** Raised on #172 by the reviewer against the tree phase 3 built, where every guard but three read the draft on the reasoning that an imported node was judged upstream. That holds for the node and not for the local declaration that reads it.
- **Row 10.** Raised on #172 by the reviewer: `_project_artifact` names every project `bloomery` while `dependencies.yml` and the two-argument `ref()` name the alias, so dbt cannot resolve the dependency the emitted files declare. A name is identity, which row 2 says a bloomery project does not have — and a dbt project does.
- **Row 11.** The alternatives rejected extension as a subclassing relationship yet left it open, and the code closes it: `_check_mapping` resolves a mapping target against the local entity model only, and `test_a_local_name_colliding_with_an_imported_one_is_refused` pins the redeclaration as a collision. Cites row 2, row 5.
- **Row 12.** The T-0061 self-audit measured two upstreams both exporting `gross_revenue` compiling clean with every later reference going to whichever lookup ran first, the local case's ambiguity made worse because each upstream's file is correct on its own.
- **Row 13.** The T-0061 log found the refusal had no reachable input before resolution, since a mart naming an imported entity failed earlier as an unresolved reference, so a guard written then could only be reddened by neutering the resolver.

## 15. Phasing

- **P3 — Imported nodes in the graph.** Make an imported name resolvable. Today `build_project_ir` resolves every reference against the IR it is building and an unknown name is refused as though it should have been local, so an import list declares a dependency nothing can read through. This phase lets a mart, a metric or a derivation name an imported entity, mart or metric; puts the imported nodes into the dependency graph with a project component on their ids while local ids keep their `<kind>.<name>` spelling; extends the namespace guard to refuse a local name colliding with an imported one; and adds the grain refusal, which belongs here rather than with the other refusals because until an imported entity is nameable by a mart the refusal has no reachable input. The upstream's identity has to reach `ProjectIR` in this phase, because the next one composes the fingerprint from it. Scope: `src/bloomery/compile.py`, `src/bloomery/resolve/build.py`, `src/bloomery/resolve/graph.py`, `src/bloomery/resolve/lineage.py`, `src/bloomery/resolve/refs.py`, `src/bloomery/spec/imports.py`, `src/bloomery/guardrails/imports.py`, `src/bloomery/guardrails/lineage.py`, `src/bloomery/guardrails/grain.py`, `src/bloomery/guardrails/stage.py`, `src/bloomery/ir/__init__.py`, `src/bloomery/ir/nodes.py`, `src/bloomery/errors.py`, `pages/docs/reference/errors.md`, `tests/unit/test_resolve/**`, `tests/unit/test_ir/test_nodes.py`, `tests/unit/test_guardrails/test_imports.py`, `tests/unit/test_guardrails/test_lineage.py`, `tests/unit/test_guardrails/test_grain.py`, `tests/fixtures/cross_project/**`. Acceptance: `uv run pytest tests/unit/test_resolve tests/unit/test_ir/test_nodes.py tests/unit/test_guardrails/test_imports.py tests/unit/test_guardrails/test_lineage.py tests/unit/test_guardrails/test_grain.py -q`; `uv run mypy src`.
- **P4 — The composed fingerprint.** Compose the downstream fingerprint from its own IR and the upstream fingerprint whole, so that "same specs in, byte-identical artifacts out" keeps meaning something once one of the specs is another project. The upstream identity reaches `ProjectIR` in the previous phase, so this one is the hash function and its test: the downstream moves when the upstream does, is byte-identical when neither moves, and is undisturbed by an upstream whose documents were reformatted without its IR moving. The surprising half is deliberate and belongs in the determinism page: an upstream change that touches nothing the downstream reads still moves it. Scope: `src/bloomery/ir/fingerprint.py`, `tests/unit/test_ir/test_fingerprint.py`, `pages/docs/concepts/determinism.md`. Acceptance: `uv run pytest tests/unit/test_ir/test_fingerprint.py -q`; `uv run mypy src`. Waits on P3.
- **P5 — The emitted reference.** Emit a cross-project reference, which is where the boundary becomes something a warehouse sees. dbt needs `ref('upstream_project', 'model')` and the `dependencies.yml` entry that makes it resolvable — a different call shape from the local `ref()`, so the reference map gains a project component rather than a special case. SQLMesh has no cross-project reference and names the imported relation directly, which is what makes the shared naming policy a constraint rather than a preference. Cube and MetricFlow read an imported mart as a mart. The phase's second deliverable is the corpus-wide assertion that a single-project compile did not move, which is the claim most worth pinning in a change this size. Scope: `src/bloomery/emit/**`, `src/bloomery/naming.py`, `tests/unit/test_emit/**`, `tests/golden/**`, `pages/docs/how-to/**`. Acceptance: `uv run pytest tests/unit/test_emit tests/golden -q`; `uv run mypy src`. Waits on P4.
- **P6 — The producer's dbt project name.** Implement row 10. `exports.yaml` gains an optional `name` — the producer's dbt project name, the one identity a bloomery project carries and only because one target needs it; `Exports` and `ExportSet` parse it, `ExportsIR` carries it across, and `_bind_imports` puts it on `UpstreamIR` beside the alias. The dbt target then spells the two-argument `ref()` and the `dependencies.yml` entry with the upstream's name, and names the project in `dbt_project.yml` after its own export name when it has one and `bloomery` otherwise; an upstream that exports no name is refused at the import guard on the dbt target rather than emitted as files dbt cannot resolve, and every other target is untouched — SQLMesh names the relation, Cube and MetricFlow read a mart. The `ecom_basic` fixture exports a name so the cross-project tests and the goldens show it; the corpus pin moves for that fixture's `dbt_project.yml` and nothing else, which is the assertion to keep. The alias stays what keys the compile input and the resolver (row 2). Scope: `src/bloomery/spec/exports.py`, `src/bloomery/ir/nodes.py`, `src/bloomery/resolve/build.py`, `src/bloomery/guardrails/imports.py`, `src/bloomery/emit/dbt/__init__.py`, `pages/docs/how-to/emit-dbt.md`, `tests/unit/test_spec/test_exports.py`, `tests/unit/test_ir/test_nodes.py`, `tests/unit/test_emit/**`, `tests/unit/test_guardrails/test_imports.py`, `tests/fixtures/ecom_basic/exports.yaml`, `tests/golden/**`. Acceptance: `uv run pytest tests/unit/test_spec/test_exports.py tests/unit/test_ir/test_nodes.py tests/unit/test_emit tests/unit/test_guardrails/test_imports.py tests/golden -q`; `uv run mypy src`. Waits on P5.
- **P7 — The CLI compiles an importing project.** Composition is reachable from Python and from nothing else: `compile_project` takes `upstream={alias: ProjectIR}` (row 2) and `bloomery compile` has no way to hand one over, so a project with an imports document is refused at the command line with `UnknownUpstream`. Give the IR a file form and the command a way to read it. The compiled IR gains a canonical JSON dump and a loader — `ir_json(ir)` and `ir_from_json(text)` under `bloomery.ir` — over the same type-driven walk the fingerprint takes, so the bytes are a function of the IR and nothing else and the loader refuses a `bloomery_ir_version` other than its own with the message `plan()` already uses for the same mismatch. `bloomery compile --emit-ir <path>` writes it beside the artifacts; `bloomery compile --upstream <alias>=<path>` (repeatable) reads one back per alias and passes the mapping through unchanged, so the resolver, the guards and the fingerprint see exactly what the Python caller passes. The path is the caller's (row 8): no discovery, no registry, no relative lookup beside the spec directory. A how-to shows the two commands end to end on the `cross_project` fixture, and the CLI test compiles the downstream from an upstream it wrote a moment earlier. Scope: `src/bloomery/ir/__init__.py`, `src/bloomery/ir/json.py`, `src/bloomery/cli/__init__.py`, `src/bloomery/errors.py`, `pages/docs/how-to/emit-dbt.md`, `pages/docs/how-to/use-the-cli.md`, `tests/unit/test_ir/test_json.py`, `tests/unit/test_cli.py`, `tests/fixtures/cross_project/**`. Acceptance: `uv run pytest tests/unit/test_ir tests/unit/test_cli.py tests/unit/test_emit/test_cross_project.py -q`; `uv run mypy src`. Waits on P6.
- **P8 — An import cycle is refused.** Write the check row 4 locks and execution left "satisfied by construction". A cycle cannot form in one compile because an upstream arrives compiled, but two projects that each name the other's export are exactly what row 4 refuses, and the CLI of phase 7 makes that arrangement one command away. Two things the compile lacks. First an identity that survives recompilation: a fingerprint is not one — A's moves the moment A imports anything — so the identity is the export `name` and nothing else, and a project that both imports and exports must declare one, refused as `NamelessImporter` at the import guard when it does not ("a project that imports and is imported is identified by its export name; declare `name:` on the exports document"). A project that exports without a name may still be imported, as today; it may not import, because nothing could ever recognise it in a chain. Second the closure: `ProjectIR.upstream` names the direct upstreams and an `UpstreamIR` carries no ancestry of its own, so A → B → A is visible and A → B → C → A is not. The IR therefore gains `UpstreamIR.ancestry`, the export names of every project above that upstream, filled when the upstream is bound from its own `upstream` tuple and their ancestries, so the serialized artifact of phase 7 carries the whole chain and a downstream needs nothing it was not given (row 8); fingerprints ride beside the names for the message only. `bloomery_ir_version` moves to 23 for the new field and every fingerprint moves with it, once. The guard then refuses, as `ImportCycle` in `bloomery.errors`, any upstream whose ancestry carries this project's own export `name`, and the message names the chain alias by alias and ends with row 4's fix: decide which project owns the shared concept. Nothing is resolved and no order is invented. The error table gains both rows; the `cross_project` fixture gains the three-project loop; and the tests cover the two-project loop, the three-project loop, and the sequence that would slip a fingerprint check — an unnamed A compiled and imported by B, then A importing B — which is refused for the missing name before any chain is walked. Scope: `src/bloomery/guardrails/imports.py`, `src/bloomery/ir/nodes.py`, `src/bloomery/ir/json.py`, `src/bloomery/resolve/build.py`, `src/bloomery/errors.py`, `pages/docs/reference/errors.md`, `pages/docs/concepts/determinism.md`, `tests/unit/test_guardrails/test_imports.py`, `tests/unit/test_ir/**`, `tests/fixtures/cross_project/**`, `tests/golden/**`. Acceptance: `uv run pytest tests/unit/test_guardrails/test_imports.py tests/unit/test_ir tests/unit/test_docs_floor.py tests/golden -q`; `uv run mypy src`. Waits on P7.

This spec was moved from torve's `S-0002` at commit 2356858e; its amendments and execution landings stay in git there.
