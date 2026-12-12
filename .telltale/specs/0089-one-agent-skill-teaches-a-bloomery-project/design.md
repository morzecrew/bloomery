# Spec 0089 — One agent skill teaches a bloomery project

- **Status:** ✅ Complete
- **Scope:** design; change feat(skills). Moved from torve's `S-0089`.
- **Related:** depends on Spec 0010; informed by Spec 0078

---

## 1. Summary

An agent asked to write a bloomery project has nothing written for it. The documentation is about 10,900 lines across 45 pages written for a person reading in order, so an agent either reads too little of it and writes specs the loader refuses, or reads far too much of it. forze solved the same problem for its own consumers with `forze-skills`: one published skill whose `SKILL.md` is a routing index over reference files read only when a task needs them, guarded by a checker.

bloomery publishes `skills/bloomery-skills/` on that model, installed with `npx skills add morzecrew/bloomery`. Its `SKILL.md` gives the mental model, the rule that a task needs a bundle of references and not one, a routing table keyed by task, and an index of 25 references, each covering one job. Unit tests keep it honest. Every spec example validates against the schema of its kind, and every Python and CLI example names something bloomery has. Every spec kind, emit target and CLI command is assigned to a reference or recorded as out of scope, and the index and the files agree.

## 2. Motivation

The owner asked for it on 2026-10-05: bloomery is about to be used by people other than its author, through agents, and forze-skills is the shape that worked. forze's skills-consolidation design measured that shape. It replaced 21 skills (20 of 21 broke when installed alone, and about 1.1k tokens of descriptions were loaded into every session) with one index over 43 references, and verified that a cold agent given only the index reached every reference of all six task bundles. bloomery has no skill at all, so it adopts the end state directly, with no migration.

## 3. Current state

The documentation lives in `pages/docs/` (get-started, concepts, how-to and reference) and is published per version at `https://morzecrew.github.io/bloomery/`. The only skills in the repository are the vendored engineering skills under `.agents/skills/`. They are for people changing bloomery (Spec 0078 row 9 removed one), not for people using it. `bloomery schema` exports a JSON Schema per spec kind (Spec 0010). `bloomery.__all__` is the public surface (95 names), and the CLI has ten commands; `use-the-cli.md` still lists nine, missing `import`.

## 4. Goals / Non-goals

**Goals**

- An agent writing a bloomery project reads the few references its task needs, not the whole documentation.
- Every example in the skill is checked against the bloomery it ships with: a spec that no longer validates, or an import, command or flag that no longer exists, fails a test.
- A new spec kind, emit target or CLI command cannot ship without a decision about the skill.
- The skill installs into a consumer's repository with nothing in it that is not for the reader.

**Non-goals**

- Teaching people who change bloomery. Contributor guidance stays in `AGENTS.md` and `.agents/skills/`.
- Several installable skills, or installing one reference alone. forze measured that this leaves dangling links.
- Generating references from the documentation. The documentation is narrative for a person; a reference is a procedure for an agent, and the routing bundles cannot be derived from either.
- A scheduled check that the published documentation links still resolve. It is added when the first one breaks.

## 5. Design

### 5.1 The-one-skill

One published skill: the directory `skills/bloomery-skills/`, with frontmatter `name: bloomery-skills` naming it the same. Its contents are `SKILL.md` and `references/*.md`, and nothing else, because the installer copies the directory recursively into the consumer's `.claude/skills/`. The maintainer rules (`skills/AUTHORING.md`), the install instructions (`skills/README.md`) and the census table (`skills/coverage.toml`) sit one level up, outside what ships. A reference links to other references with plain relative links, and never outside the skill directory. Published documentation is linked as `https://morzecrew.github.io/bloomery/latest/<page>/`, with `latest` and a trailing slash. `SKILL.md` notes once how to swap `latest` for a pinned minor.

### 5.2 The-index-is-the-product

`SKILL.md` holds the frontmatter description, the mental model in four sentences, the rule "most tasks need three to five references; read the whole row", a routing table keyed by task, and an index of every reference grouped by area. The routing table at acceptance:

| I want to… | Read, in order |
|---|---|
| Start a project | `mental-model` → `project-and-cli` → `catalog` → `entities` → `mappings-and-transforms` |
| Bring in a new source | `entities` → `mappings-and-transforms` → `quality-rules` → `merge-sources` |
| Build a mart and its metrics | `marts` → `metrics` → `guardrails-and-evidence` → `emit-semantic-layers` |
| Ship to dbt | `emit-dbt` → `dialects` → `plan-a-change` |
| Ship to SQLMesh | `emit-sqlmesh` → `dialects` → `plan-a-change` |
| Change a spec already in production | `plan-a-change` → `history-and-reproduction` → `emit-dbt` |
| Make a refused compile go green | `errors-and-refusals` → `guardrails-and-evidence` → `mappings-and-transforms` |
| Answer a metric request at run time | `plan-a-metric-request` → `metrics` → `python-api` |
| Compose two projects | `composition` → `guardrails-and-evidence` → `emit-dbt` |

### 5.3 The-reference-map

Twenty-five references, one job each, written from the pages named. A reference must stand alone, never splits a procedure, and runs 60 to 250 lines. A shorter file records why in `AUTHORING.md`.

| Area | Reference | Job | Written from |
|---|---|---|---|
| Foundations | `mental-model` | The spec kinds and how they meet, the compile pipeline and the IR, determinism, what bloomery proves and what a target is | introduction, compile-pipeline, determinism, specs-and-catalog, what-bloomery-proves |
| Foundations | `project-and-cli` | Install, lay out a spec directory, the ten commands, exit codes, `--format json`, checking in CI | installation, quickstart, use-the-cli |
| Specs | `catalog` | Declare the vertical's domain graph | specs-and-catalog, spec-schemas |
| Specs | `entities` | Declare an entity: key, sources, SCD type, materialization, retention and arrival lag, dedupe, the key audit | spec-schemas |
| Specs | `mappings-and-transforms` | Map source fields through transform chains; casts, parses, currency, custom transforms | spec-schemas, transforms |
| Specs | `merge-sources` | Merge several sources into one entity | merge-sources |
| Specs | `resolve-identities` | Resolve identities across sources with the identity step | resolve-identities |
| Specs | `metrics` | Declare measures and metrics: additivity, derived, ratios, filters | specs-and-catalog, spec-schemas |
| Specs | `marts` | Declare a wide mart: base, joins, flatten, historical anchors, the current reading, role-playing | wide-marts, spec-schemas |
| Specs | `steps-and-macros` | Write a step or a macro: the ladder, SQL bodies, the nesting limit, `runtime_lock` | step-registry, spec-schemas |
| Specs | `exposures-and-annotations` | Declare exposures; annotate with owner, classification and grants | declare-an-exposure, annotate-a-spec |
| Specs | `composition` | Compose projects: exports, imports, upstream fingerprints, how imported facts grade | use-the-cli, emit-dbt, emit-sqlmesh |
| Correctness | `guardrails-and-evidence` | Read what a guardrail refused, what was proved, and close an OPEN decision; `requires_evidence` | guardrails, what-bloomery-proves, close-an-open-decision |
| Correctness | `quality-rules` | Field and row rules, dispositions, reject tables and replay, reconcile, the quality mart | data-quality, add-quality-rules |
| Targets | `emit-dbt` | Compile to dbt and run it, including replay and schema changes | emit-dbt |
| Targets | `emit-sqlmesh` | Compile to SQLMesh and run it, including audits and SCD2 | emit-sqlmesh |
| Targets | `emit-semantic-layers` | Emit the MetricFlow manifest and Cube | emit-cube, wide-marts |
| Targets | `dialects` | Pick a warehouse dialect and know where the dialects differ | dialects |
| Change | `plan-a-change` | Plan a spec change: change classes, renames, expand/contract, backfill and replay scope, the target's refresh | evolve-a-spec, emit-dbt |
| Change | `history-and-reproduction` | Trace a definition over time and rebuild a past artifact set | trace-a-definition-over-time, reproduce-a-past-artifact-set |
| Change | `lineage` | Walk a node's lineage upstream or downstream | trace-lineage |
| Consumption | `plan-a-metric-request` | Plan and explain a metric request, with row policies | plan-a-metric-request |
| Consumption | `python-api` | Load, compile and analyse from Python; the extension points | api |
| Consumption | `import-a-semantic-layer` | Bring an existing semantic layer in with `bloomery import` | import-a-semantic-layer |
| Running | `errors-and-refusals` | Read a refusal, its `source_path` and its fix; diagnose how far a spec got | errors, evaluate-a-spec |

The map belongs to this document. Adding or removing a reference amends it, in the same change that creates or deletes the file.

### 5.4 Every-example-is-checked

`tests/unit/test_skills.py` runs in the ordinary battery and checks:
- **Structure.** The frontmatter is present, the index and the reference files
  agree in both directions, every bundle in the routing table resolves to indexed
  references, and line counts fall within bounds. Nothing under
  `skills/bloomery-skills/` is not `SKILL.md` or a reference.

- **Links.** Every relative link resolves and none leaves the skill directory.
  Every published link carries the `latest` segment and a trailing slash.

- **Examples.**

  - Every `yaml` block declares itself on its fence. `yaml spec=<kind>` validates
    against the JSON Schema `bloomery schema` exports for that kind, so a spec
    missing its version key fails rather than slipping through. `yaml fragment`
    must parse and must not validate as a complete spec of any kind, so the marker
    cannot opt a whole spec out. An undeclared `yaml` block fails.

  - A `python` block parses, and every name it imports from `bloomery` is in
    `bloomery.__all__`.

  - A `bloomery …` line in a shell block names a command and flags the CLI
    accepts.

A spec that no longer validates, or an import, command or flag that no longer exists, therefore fails the build, not a reader. A Python example is parsed and its imports resolved, not run: a call to a method that no longer exists is review's to catch.

### 5.5 The-census

`skills/coverage.toml` assigns every census unit either a reference that shows it in a checked example, or out of scope with a written reason. The census units are every spec kind `bloomery schema` knows, every emit target, every CLI command and every quality-rule kind. The test reads the units from bloomery itself, not from the file. A unit missing from the table fails, as does a covered unit whose reference holds no checked example naming it. A new kind, target or command therefore cannot ship without someone deciding what the skill says about it.

### 5.6 The-routing-works

The one check the tests cannot make: for each row of the routing table, a cold agent given only `SKILL.md` and a task from that row opens every reference the row names. This is measured once, when the skill lands, by recording the files each agent opened rather than asking it. The cases, one task per row, and the observed result sit in `skills/AUTHORING.md`, which phase 5 writes. A row added later adds a case.

## 6. Tests

- Removing a reference file, or adding one the index does not name, fails the parity check, and so does a routing-table row naming a reference not in the index.
- A `yaml spec=<kind>` block with a field its kind's schema lacks, or missing its version key, fails; a `yaml fragment` block that parses passes, one that validates as a whole spec fails, and an undeclared `yaml` block fails.
- A Python block importing a name absent from `bloomery.__all__` fails, and so does a shell line naming a CLI flag that does not exist.
- A relative link out of `skills/bloomery-skills/`, and a published link without `latest`, each fail.
- A file other than `SKILL.md` or a reference under `skills/bloomery-skills/`, such as an `AGENTS.md` written by a projection, fails.
- A spec kind or CLI command added in a test with no census entry fails; one covered in the table but shown in no checked example fails.

## 7. Docs

`pages/docs/get-started/installation.md` and the README gain the install line `npx skills add morzecrew/bloomery` and say what the skill is for. `skills/README.md` states the install and the routing table for a person; `skills/AUTHORING.md` holds the maintainer rules: audience, splitting, links, the census, and how the map changes.

## 8. Risks

- Routing by an index is model judgment where the harness's description matcher was mechanical, and an agent that reads one reference when its task needed three writes confidently incomplete specs. The bundles and the stated read-the-row rule reduce this without removing it, which is why the routing is measured once by behaviour.
- The skill and the documentation describe the same things, and the prose of one can drift from the other. The example checks and the census catch an example that no longer works and a surface nobody wrote down. They do not catch a sentence that has gone stale; review does.
- Links use `latest`, which is the newest release. Between releases the skill on `main` may describe behaviour `latest` does not have yet. The skill is installed from the repository's default branch, so an adopter pinned to an older bloomery reads newer advice.
- Twenty-five references at 60 to 250 lines is about 4,000 lines of new writing, most of it condensing pages that already exist. It is spread over four phases so each is reviewable.
- A Python example is parsed and its imports resolved, not executed, so a call to a renamed method passes the battery. Running examples needs a project for each to run against; review carries that gap until a broken call is reported.

## 9. Alternatives

- One skill per area, each installable alone Rejected because forze shipped that shape and measured it: 20 of its 21 skills had dangling links when installed alone, and every session paid for every description
- Point agents at the published documentation, or an llms.txt of it Rejected because that is the narrative for a person, read over the network, with no bundles and no check that its examples still load
- Generate the references from the documentation pages Rejected because a page and a job are different units; generation would split procedures across files or pack several jobs into one, and the routing bundles cannot be generated

## 10. Questions torve recorded

- **Q-1.** Retrieval (`RetrievalSpec`, vectors and encoder identities) has a concept page and no reference in this map. The draft records it in the census as out of scope until a project outside bloomery's own examples declares one. Should it get a reference now? (settled by row 10)

## 11. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** the installer copies the skill directory recursively, and forze measured that installing one of several cross-linked skills leaves its links dangling.
- **Row 2.** the two audiences need different things, and a skill that serves both ships maintainer detail to every adopter. Cites Spec 0078 row 9.
- **Row 3.** routing by index trades the harness's description matching for model judgment, and the way that judgment fails is reading one file and stopping.
- **Row 4.** forze's measured bounds; its two 300-to-450-line files did many jobs and cost every cross-link their full size.
- **Row 5.** the index is what an agent routes by, so its file set is a design decision, not an editing detail.
- **Row 6.** an installed skill lives outside this repository, and the docs are versioned with mike.
- **Row 7.** an agent copies examples, so a stale example is the skill's most expensive defect; the schemas and `__all__` already define what is valid. Cites Spec 0010 row 1.
- **Row 8.** naming something in prose proves nothing a test can see; a checked example does.
- **Row 9.** the routing is the risk this shape concentrates, and no unit test can judge it.
- **Row 10.** no adopter declares retrieval yet, and a reference written before one does is written without the questions an adopter would ask.

## 12. Phasing

- **P1 — The skill's shell and its checks.** `skills/README.md`, `skills/AUTHORING.md` and `skills/bloomery-skills/SKILL.md` with its frontmatter, mental model, read-the-row rule, the versioned-docs note and empty index sections. `tests/unit/test_skills.py` carries every structure, link and example check, with its own fixtures proving each one fails, and passes over the shell. Settles row 1 to row 7. Scope: `skills/**`, `tests/unit/test_skills.py`. Acceptance: `uv run pytest tests/unit/test_skills.py -q`.
- **P2 — Foundations and the spec references.** The twelve references of the Foundations and Specs areas, written from the pages the map names, each with checked examples, indexed in `SKILL.md`, with the routing rows they complete (start a project, bring in a new source). Scope: `skills/**`. Acceptance: `uv run pytest tests/unit/test_skills.py -q`. Waits on P1.
- **P3 — The correctness and target references.** The six references of the Correctness and Targets areas, indexed, with the routing rows they complete (build a mart and its metrics, ship to dbt, ship to SQLMesh). Scope: `skills/**`. Acceptance: `uv run pytest tests/unit/test_skills.py -q`. Waits on P2.
- **P4 — The change, consumption and running references.** The seven references of the Change, Consumption and Running areas, indexed, with the remaining routing rows; the index now names all twenty-five and every row resolves. Scope: `skills/**`. Acceptance: `uv run pytest tests/unit/test_skills.py -q`. Waits on P3.
- **P5 — The census, and the install line in the docs.** `skills/coverage.toml` and its test, reading the spec kinds, targets, CLI commands and quality-rule kinds from bloomery. The installation page and the README gain the install line, and the CHANGELOG an Added entry. Settles row 8 and row 10, with retrieval recorded out of scope and its trigger. `skills/AUTHORING.md` gains the routing-verification section: one task per routing row and what counts as reaching the row. The check runs when this phase lands, and its observed result is recorded there, which settles row 9. Scope: `skills/coverage.toml`, `tests/unit/test_skills.py`, `skills/AUTHORING.md`, `pages/docs/get-started/installation.md`, `README.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_skills.py tests/unit/test_docs_floor.py -q`. Waits on P4.

This spec was moved from torve's `S-0089` at commit 2356858e; its amendments and execution landings stay in git there.
