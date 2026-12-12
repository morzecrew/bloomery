# Spec 0086 — A replay runs only against the project it was compiled with

- **Status:** ✅ Complete
- **Scope:** design; change fix(emit). Moved from torve's `S-0086`.
- **Related:** depends on Spec 0060, Spec 0033; informed by Spec 0067, Spec 0025

---

## 1. Summary

Replay re-runs the current mapping over quarantined rows, and running it after the spec changed is what it is for. The hazard is a replay macro that does not match what is built: an operator running it from a stale checkout admits rows the deployed spec rejects and stamps them resolved for good, and on Databricks, with no transaction, a reject table one version behind the macro leaves a row admitted and unresolved. Every replay carries the project fingerprint in a header nobody compares.

On dbt, `dbt_project.yml` carries the project fingerprint as a var, and the replay macro refuses before it begins when the two differ, and refuses when the entity or its reject table lacks a column the statements write. A guard never compares against the spec that quarantined a row, which would refuse the designed path. SQLMesh's replay is a script the caller runs and stays as it is.

## 2. Motivation

Spec 0060 Q-1 asked whether replay should check the fingerprint it carries; Spec 0067 Q-2 asked for an id-only fingerprint. Research on 2026-10-01 found the question framed against the wrong thing: the spec moving since quarantine is replay's purpose, and the risk is the build and the macro disagreeing.

## 3. Current state

`emit/lower/silver.py::replay_statements` emits three statements per entity; dbt wraps them in `macros/replay_<entity>.sql` with BEGIN/COMMIT (none on Databricks) and SQLMesh in `replay/<entity>.sql`. Both carry `-- fingerprint:` and nothing compares it. `project_fingerprint` covers the whole IR, descriptions and upstreams included. `cli/io.py::write_files` never deletes, so an old replay macro survives a rename. `how-to/emit-dbt.md` says rebuild first but its example rebuilds only the reject table.

## 4. Goals / Non-goals

**Goals**

- A dbt replay refuses to run from a compile other than the one the project was built with.
- It refuses before it writes when a relation lacks a column it writes.
- The designed path, replaying after a spec change, is untouched.

**Non-goals**

- A guard on SQLMesh, whose replay is a script with nothing to compare against at run time.
- An id-only fingerprint (row 5).

## 5. Design

### 5.1 The-guard

Before its first statement, and so before `BEGIN` on a transactional target, the macro compares `var('bloomery_fingerprint')` — written into `dbt_project.yml` by the same compile — with the fingerprint it was emitted under, and checks with `adapter.get_columns_in_relation` that the entity and its reject table carry every column the statements write. Either mismatch raises a compiler error naming what differs and its fix: a fingerprint mismatch is fixed by compiling again with bloomery into the dbt project, and a missing column by `dbt build --full-refresh -s <entity> <entity>__reject` from the same checkout: an incremental dbt model ignores a new column without it, and the full refresh loses resolved reject rows, as the how-to already says. The byte fingerprint is exact here: every compile rewrites every file, so the two differ only when one is left over or the project was compiled elsewhere.

## 6. Tests

- A mismatched `bloomery_fingerprint` var makes the replay refuse and write nothing.
- A reject table missing a written column refuses, naming it.
- Replaying after a widened spec still admits the row (the designed path).
- SQLMesh replay bytes do not move.

## 7. Docs

`how-to/emit-dbt.md` names rebuilding the entity and its reject table from the same checkout, and what the guard refuses.

## 8. Risks

- The stale-checkout scenario is caught only where that checkout's compile also wrote the project file the run reads; a ledger in the warehouse would catch every case (Q-1).
- `--vars` can override the guard; that is a deliberate act.
- Column names come back upper-case on Snowflake; the comparison is case-insensitive.
- Whether SQLMesh's replay runs against a real SQLMesh warehouse at all, since SQLMesh publishes `silver.<entity>` as a view, is unsettled and comes before any SQLMesh guard.

## 9. Alternatives

- Refuse a replay when the spec changed since the rows were quarantined Rejected because it refuses replay's designed use, replaying after a relaxed rule
- Warn instead of refusing Rejected because a log line in a run-operation scrolls past while the write commits, and every remedy is cheap

## 10. Questions torve recorded

- **Q-1.** Is a bloomery-written ledger in the warehouse acceptable — a post-hook stamping each built entity's fingerprint, which the macro compares against? It is the only guard that catches a stale checkout whose own compile is self-consistent, and it would be the first artifact writing state no model owns. (settled by row 7)
- **Q-2.** Should `--out` delete files an earlier compile wrote and this one did not? Left-over replay macros and models are what row 2 catches; deleting needs a record of earlier writes and could remove hand-written files. (settled by row 8)
- **Q-3.** dbt's incremental models default to `on_schema_change: ignore`, so a field added to an entity never reaches its dbt table without `--full-refresh`, which loses resolved reject rows. This is wider than replay: a plan that calls the addition ADDITIVE leaves the dbt table without the column. Should every emitted incremental model carry `on_schema_change: append_new_columns`? (settled by row 9)

## 11. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Spec 0033's replay re-runs the current mapping by design, and the tests replay after widening a rule.
- **Row 2.** the byte fingerprint is exact between files one compile wrote together, and a refusal is cheap to clear by recompiling. Cites Spec 0060 row 3, Spec 0025 row 4.
- **Row 3.** without a transaction a half-applied replay is the state Spec 0060 row 14 exists to prevent. Cites Spec 0060 row 14.
- **Row 4.** a script the caller runs has nothing at run time to compare against.
- **Row 5.** Spec 0067's ids cover no entity, and a downstream fingerprint includes its upstream's whole (Spec 0002 row 3). Cites Spec 0002 row 3, Spec 0067 row 1.
- **Row 6.** the current example rebuilds only the reject table.
- **Row 7.** row 2 and row 3 catch the mismatches a compile can see; a ledger would be the first state no model owns, with its own permissions and a design per target, for the one case they cannot see.
- **Row 8.** Deleting needs a record of earlier writes and can remove files bloomery did not write; the case it would clean up is already refused.
- **Row 9.** dbt's default `ignore` drops a new column without a word. `append_new_columns` and `sync_all_columns` fill the new column with NULL for every earlier row, where SQLMesh recomputes it, so a consumer of the dbt target would undercount silently; `fail` is the only mode that keeps the targets agreeing, at the cost of a full refresh per schema change. The owner chose it on 2026-10-01.
- **Row 10.** Spec 0024 row 1 classes an optional new field ADDITIVE (document §5.5's presence rule), which promises no backfill; on dbt under row 9 it needs one, and a promise the plan does not keep is worse than a cost it states.

## 12. Phasing

- **P1 — The dbt replay refuses another compile.** `dbt_project.yml` carries `bloomery_fingerprint`, and the replay macro refuses before its first statement on a mismatch; the guard does not use the `{% set statement_` prefix the property test splits on; SQLMesh replay bytes stay. The docs name the rebuild order. Goldens move for the dbt project files and replay macros. Settles row 1, row 2, row 4 and row 6. The how-to also says to compile into a clean directory. Scope: `src/bloomery/emit/dbt/__init__.py`, `pages/docs/how-to/emit-dbt.md`, `tests/golden/**`, `tests/unit/test_emit/**`, `tests/property/test_compile_properties.py`, `tests/e2e/test_dbt_quality.py`, `examples/targets/out/**`. Acceptance: `uv run pytest tests/unit/test_emit tests/property/test_compile_properties.py tests/golden -q`; `uv run pytest tests/e2e/test_dbt_quality.py -q`.
- **P2 — The dbt replay refuses a relation missing a column it writes.** Measure `adapter.get_columns_in_relation(ref())` on the oldest and newest dbt-core bloomery supports, then check before its first statement that the entity and its reject table carry every column the statements write, case-insensitively, refusing with the missing names and the rebuild. Settles row 3 and row 5. Scope: `src/bloomery/emit/dbt/__init__.py`, `src/bloomery/emit/lower/silver.py`, `tests/golden/**`, `tests/unit/test_emit/**`, `tests/e2e/test_dbt_quality.py`. Acceptance: `uv run pytest tests/unit/test_emit tests/golden -q`; `uv run pytest tests/e2e/test_dbt_quality.py -q`. Waits on P1.
- **P3 — A schema change fails loudly on dbt.** Every incremental dbt model, entity and reject alike, carries `on_schema_change='fail'` in its config header. `bloomery plan` appends the dbt full refresh to every field added to or dropped from an entity whose new `EntityIR.materialization` is incremental, in both its text and JSON renderings, without changing the change's class. The dbt goldens move; the end-to-end dbt test shows a field added between two builds failing the second build, and `--full-refresh` recovering it. The how-to's schema-change section says what fails, why, and the command. Settles row 9 and row 10. Scope: `src/bloomery/emit/dbt/__init__.py`, `src/bloomery/plan/diff.py`, `src/bloomery/plan/model.py`, `src/bloomery/cli/render.py`, `tests/unit/test_emit/**`, `tests/unit/test_plan/**`, `tests/unit/test_cli.py`, `tests/golden/**`, `tests/e2e/test_dbt_quality.py`, `pages/docs/how-to/emit-dbt.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_emit tests/unit/test_plan tests/unit/test_cli.py tests/golden -q`; `uv run pytest tests/e2e/test_dbt_quality.py -q`. Waits on P2.

This spec was moved from torve's `S-0086` at commit 2356858e; its amendments and execution landings stay in git there.
