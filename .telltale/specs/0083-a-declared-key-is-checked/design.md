# Spec 0083 — A declared key is checked

- **Status:** ✅ Complete
- **Scope:** design; change feat(emit). Moved from torve's `S-0083`.
- **Related:** depends on Spec 0017, Spec 0033, Spec 0080; informed by Spec 0058, Spec 0070

---

## 1. Summary

The grain closure proves rollups from declared entity keys: a key determines its entity's columns (Spec 0017 row 3), and since Spec 0080 a type2 entity read at its current version is admitted at its key's grain. Nothing checks that the data agrees. A table that holds two rows for one key, or a type2 relation with two current versions of one key, turns every rollup the compiler proved over it into a plausible wrong number, the failure the proofs exist to prevent.

Every entity whose key nothing enforces gets one generated, blocking audit: no two rows share the declared key, among the current versions on a type2 entity and among all rows otherwise. An entity that declares `dedupe` guarantees one row per key by construction and gets no audit. The declared key stays what it is on the claims page, a `LOCKED` premise, and the build now checks it.

## 2. Motivation

Raised by the review of bloomery #228 (Spec 0080's close-out): `closure.py` admits the key grain of a current-read type2 entity while the mart filters only `valid_to IS NULL`, and no blocking audit covers duplicate keys. The same gap is older and wider: the closure has always trusted a type1 entity's declared key, and a generated project audits uniqueness only by `_source_row_id` (the D21 metadata audit) and never by the entity key. `ecom_basic`'s silver models carry `not_null` audits and nothing else. A dbt project's most common test is `unique` on its primary key; bloomery knows the key and generates none.

## 3. Current state

`emit/sqlmesh/__init__.py::_entity_audits` and its dbt counterpart generate, per entity, a source collision audit (merged entities), an ingestion-metadata audit (entities with dedupe or quarantine), a conservation audit (entities with a reject table) and one audit per `on_fail: fail` rule; all block the run. Entity-level `dedupe` lowers to `ROW_NUMBER() OVER (PARTITION BY <entity key>)` and keeps one row per key. The `unique` quality rule is per field and per partition slice (Spec 0033 row 5), and leaves cross-partition duplicates to dedupe by its own statement. `emit/lower/predicates.py::current_version` is the one `valid_to IS NULL` predicate the silver audits and Spec 0080's marts share.

## 4. Goals / Non-goals

**Goals**

- A build whose data breaks a declared key stops before anything reads it.
- Type2 entities are checked over their current versions, with the predicate Spec 0080's marts use.
- An entity whose key is enforced by construction pays no audit.
- The claims page says the declared key is checked.

**Non-goals**

- Checking relationship cardinality in the data. That is a different premise and a different audit.
- A new IR field. The audit is derived at emit time from the key, the `scd` kind and `dedupe`, all already in the IR, so `bloomery_ir_version` does not move.

## 5. Design

### 5.1 The-audit

`<entity>_key_unique` returns the key values held by more than one row: `SELECT <key> FROM <model> [WHERE valid_to IS NULL] GROUP BY <key> HAVING COUNT(*) > 1`. On SQLMesh it is a generated audit like the metadata audit; on dbt, a generated singular test beside the others. It is emitted for every entity with a declared key and no `dedupe`, and it blocks the run as every generated audit does.

### 5.2 What-enforces-a-key

`dedupe` partitions by the entity key and keeps one row per key, so an entity that declares it cannot hold a duplicate and gets no audit. The `unique` rule does not count: it runs per field and per partition slice, and cross-partition duplicates are dedupe's by Spec 0033 row 5. An incremental merge on the key upserts, but a batch that delivers one key twice is engine-dependent, so it does not count either.

## 6. Tests

- An entity with a declared key and no `dedupe` emits `<entity>_key_unique` on both targets; one with `dedupe` emits none.
- On a type2 entity the audit reads `valid_to IS NULL` through `current_version`.
- Executed on DuckDB: two rows sharing a key fail the build; two versions of one key with one current pass.
- Goldens gain the audit, and nothing else moves.
- A SQLMesh `incremental_by_partition` entity's audit reads only the run's range of the time column joined back to the whole model; `full`, `incremental_by_key`, `scd: type2` and every dbt entity's audit reads the whole model.

## 7. Docs

`concepts/what-bloomery-proves.md` says a declared key is a `LOCKED` premise the build checks; `concepts/data-quality.md` lists the generated audit and how `dedupe` removes it.

## 8. Out of scope

- A run-scoped audit on dbt, which has no run window in a test (row 6).

## 9. Risks

- A fixture or example whose data repeats a key fails its execution tier. That is a finding in the fixture, fixed there, not a reason to weaken the audit.
- On SQLMesh, history written before the audit existed is never inside a run's range, so the run-scoped audit does not re-check it; the changelog's upgrade note says to run the audit's query once over the whole model.
- dbt's incremental entities pay the whole-model scan every run (row 6).

## 10. Alternatives

- Grade the key `ASSUMED` in evidence instead of auditing it Rejected because the author did declare it, which is what `LOCKED` means; the gap is that nothing checks the data, and a grade cannot stop a build
- Refuse at compile an entity with a key and no `dedupe` Rejected because most sources are unique per key and correct; refusing them would force a dedupe nobody needs, while an audit costs one scan and stops only real duplicates

## 11. Questions torve recorded

- **Q-1.** Blocking only, or a per-entity `warn`? The draft is blocking only: an author who knows the source repeats keys declares `dedupe`, which also says which duplicate survives. (settled by row 1)
- **Q-2.** Should an incremental entity's audit read only the keys this run wrote, to bound the scan? The draft reads the whole model: correct in every case, and the cost has not been measured. (settled by row 6)

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** the closure proves rollups from declared keys, so an unchecked key is an unchecked premise under every proof built on it; blocking only, with no `warn`, because a build that carried on would publish marts whose rollups are reported proved on a premise the data breaks — an author whose source repeats keys declares `dedupe`, and a project upgrading onto the audit is told so by the changelog. Cites Spec 0017 row 3, Spec 0080 row 4.
- **Row 2.** dedupe partitions by the entity key; `unique` is per partition slice (Spec 0033 row 5), and a merge's handling of one key delivered twice depends on the engine. Cites Spec 0033 row 5.
- **Row 3.** two readings of `current` would let the audit pass on data the mart reads wrongly. Cites Spec 0080 row 2.
- **Row 4.** every fact the audit needs is already carried, and an IR bump would move every artifact for nothing.
- **Row 5.** Spec 0058 lets the docs claim only what the build does. Cites Spec 0058 row 1.
- **Row 6.** Measured 2026-09-30 on bloomery's generated `silver.order_item`: over a full build the audit is 14–15% of the build on DuckDB (10M, 50M rows) and 19–29% on PostgreSQL 16 (5M, 20M); on a daily incremental run of 20M rows with a 1% slice, PostgreSQL built the slice in 6.05s, the whole-model audit took 9.95s and the run-scoped one 2.41s (2.15s indexed). Scoping is sound because a new duplicate must involve a key the run wrote, earlier runs having checked the rest. A dbt test has no notion of the run's window, so dbt cannot scope without run metadata not every entity carries; the range is the run's write set only where SQLMesh confines a run's writes to it, which is the time-range kind — a key-incremental run can write a late or back-dated key outside any window (bloomery #231 review). Cites row 1.

## 13. Phasing

- **P1 — The key audit, on both targets.** `silver.py` builds the key-uniqueness select for an entity with a declared key and no `dedupe`, reading `current_version` on type2; `_entity_audits` and the dbt emitter emit it as `<entity>_key_unique` beside the generated audits, scoped on a SQLMesh `incremental_by_partition` entity to the keys the run wrote in `@start_ds`..`@end_ds` and whole-model everywhere else. An execution test on DuckDB fails a build with a repeated key and passes two versions with one current. Goldens gain the audit. A fixture whose data repeats a key is fixed in the fixture. Settles row 1 to row 4 and row 6. Scope: `src/bloomery/emit/lower/silver.py`, `src/bloomery/emit/lower/predicates.py`, `src/bloomery/emit/sqlmesh/**`, `src/bloomery/emit/dbt/**`, `tests/unit/test_emit/**`, `tests/golden/**`, `tests/execution/**`, `tests/fixtures/**`. Acceptance: `uv run pytest tests/unit/test_emit tests/golden tests/execution -q`.
- **P2 — The docs say the key is checked.** `what-bloomery-proves.md` says the declared key is a `LOCKED` premise the build checks; `data-quality.md` lists `<entity>_key_unique` and how `dedupe` removes it. The changelog's Unreleased section adds the audit under Added, with the upgrade note: a source that repeats keys now stops the build (declare `dedupe` or fix the source), and on SQLMesh the audit's query runs once over the whole model to cover history written before it. `how-to/resolve-identities.md`'s "What comes out" listing, which a test compares with the compiled `identity_resolution` output, names the generated key audits. Settles row 5. Scope: `pages/docs/concepts/what-bloomery-proves.md`, `pages/docs/concepts/data-quality.md`, `CHANGELOG.md`, `pages/docs/how-to/resolve-identities.md`. Acceptance: `uv run pytest tests/unit/test_docs_floor.py tests/unit/test_docs_snippets.py -q`. Waits on P1.

This spec was moved from torve's `S-0083` at commit 2356858e; its amendments and execution landings stay in git there.
