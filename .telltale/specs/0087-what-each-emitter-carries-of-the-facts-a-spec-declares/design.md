# Spec 0087 — What each emitter carries of the facts a spec declares

- **Status:** ✅ Complete
- **Scope:** design; change feat(emit). Moved from torve's `S-0087`.
- **Related:** depends on Spec 0061, Spec 0062, Spec 0063, Spec 0064

---

## 1. Summary

Four questions asked whether an emitter should carry a fact its target can hold. Checked against the pinned dbt-core 1.12.3, metricflow 0.213.0 and sqlmesh 0.236.2, one is a gap: a mart's and a metric's `owner` never reach the MetricFlow manifest, whose slot is `config.meta`, not the `owners` list the docs claim. The other three are recorded no's: an unstated SQLMesh cron makes a project late, never wrong; an exposure is a consumer, not a saved query; and a freshness `filter:` only saves scan time on a partition column no spec declares.

Settling the cron question surfaced two that are not about cron: a row arriving after its interval ran is never loaded, which an optional `arrival_lag` answers, and a daily interval over a monthly partition might overwrite the month, which a measurement on Trino found it does not.

## 2. Motivation

Spec 0061 Q-2, Spec 0062 Q-2, Spec 0063 Q-1 and Spec 0064 Q-1, grouped by the triage of 2026-10-01 as small target-local calls.

## 3. Current state

`emit/metricflow/__init__.py` passes `config=None` to every semantic model and metric, while the IR carries `owner` on marts and metrics and the dbt, SQLMesh and Cube emitters write it. `emit/sqlmesh/__init__.py::_config_artifact` writes `dialect` and `start`. The MetricFlow manifest carries no saved queries. `spec/mapping.py`'s `Freshness` has `warn_after` and `error_after`. `how-to/annotate-a-spec.md` says an owner becomes a MetricFlow `owners` list, which the pinned version does not have.

## 4. Goals / Non-goals

**Goals**

- An owner declared on a mart or metric reaches MetricFlow.
- Each no is a row, so the next reader does not re-ask.

**Non-goals**

- **A schedule.** No `cron` is emitted anywhere (row 2); a cadence is the operator's.
- **A saved query per exposure.** An exposure stays a consumer (row 3).
- **A freshness filter.** It changes scan time, never the answer (row 4).
- **A coarser interval unit.** The measurement found no overwrite to prevent (row 6).
- **Late arrivals on dbt.** Its incremental entity already re-merges its whole select (row 5).

## 5. Design

### 5.1 Owner-in-metricflow

MetricFlow 0.213.0's semantic model and metric take `config: {meta: {...}}` and nothing named `owners`. A mart's owner reaches its semantic model and a metric's owner its metric as `config.meta.owner`, the spelling dbt's `meta.owner` already uses; with no owner, `config` stays null. An entity has no MetricFlow node to carry one.

## 6. Tests

- A mart owner and a metric owner appear as `config.meta.owner` in the manifest; a node without one keeps `config: null`.
- The manifest's `saved_queries` is empty for a project with exposures.
- The canary asserts `config` among the fields the emitter populates.

## 7. Docs

`how-to/annotate-a-spec.md` says MetricFlow carries the owner as `config.meta.owner`.

## 8. Risks

- `test_a_metric_owner_reaches_cube_alone` stays green while its claim turns false; it is rewritten, not left.

## 9. Questions torve recorded

- **Q-1.** A row that lands after its SQLMesh interval ran is never loaded: lookback defaults to zero and the time column is business time. Should an entity declare an arrival lag that becomes `lookback`? (settled by row 5)
- **Q-2.** A `months(...)` or `years(...)` partition with SQLMesh's default daily interval may let one day's run overwrite the whole partition on a Hive catalog. Measure first; if it reproduces, derive `interval_unit` from the partition transform? (settled by row 6)
- **Q-3.** Do BigQuery and Databricks accept the plural transforms bloomery hands SQLMesh? Both emit `days(...)` as Trino did, and neither has been run on a live account; their live lanes answer it. (open)

## 10. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** `config.meta` is the slot the pinned MetricFlow offers; `owners` does not exist in it. Cites Spec 0062 row 2.
- **Row 2.** a cron written by bloomery would be overwritten by the next compile, the trap Spec 0061 names. Cites Spec 0061 row 8.
- **Row 3.** `ecom_basic`'s own exposures cannot be carried faithfully: one names a metric the manifest omits and one names only marts. Cites Spec 0063 row 4.
- **Row 4.** the stake is cost, measurable before it is designed. Cites Spec 0064 row 8.
- **Row 5.** `lookback` defaults to zero and the time column is business time, so SQLMesh loses late rows silently; the field is optional, which keeps the change additive within `spec_version: 1`.
- **Row 6.** SQLMesh's Trino adapter sets `insert_existing_partitions_behavior=OVERWRITE` only on a Hive catalog, where a transform cannot be declared, and uses DELETE then INSERT by time range everywhere else; two backfilled days kept every row after the third day's interval ran.
- **Row 8.** Measured on 2026-10-01: Trino's Iceberg connector refuses `DAYS`, `MONTHS`, `YEARS` and `HOURS` (`Invalid partition field declaration`) and accepts the singular forms. The engine tier runs on the memory connector, which creates no partitions, so no test saw it. The spelling is the dialect port's, as every per-engine spelling is (Spec 0025 row 1).

## 11. Phasing

- **P1 — The owner reaches MetricFlow.** `_semantic_model` and `_metric` build `config.meta.owner` when an owner is set; the canary asserts `config`; a test pins `saved_queries` empty for a project with exposures; the MetricFlow goldens and the corpus hash move; `annotate-a-spec.md` loses the false `owners` claim and the changelog notes the change. Settles row 1 and records row 2 to row 4. Scope: `src/bloomery/emit/metricflow/__init__.py`, `tests/unit/test_ownership.py`, `tests/unit/test_metricflow_canary.py`, `tests/unit/test_emit/test_metricflow.py`, `tests/golden/**`, `pages/docs/how-to/annotate-a-spec.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_ownership.py tests/unit/test_metricflow_canary.py tests/unit/test_emit/test_metricflow.py tests/golden -q`.
- **P2 — A late row reaches SQLMesh.** `Entity` gains an optional `arrival_lag` in the retention grammar, refused off `incremental_by_partition`; the SQLMesh model pins `interval_unit 'day'` and carries `lookback` as the lag in whole days, rounded up, and a test shows an `@hourly` cron on such a model refused by SQLMesh; `EntityIR` gains the lag in hours, lowered in `resolve/build.py`, which moves the fingerprint header of every emitted golden; beyond that header, no lag changes no golden, and the entity-model schema golden gains the field. The spec reference and the changelog name it. Settles row 5. Scope: `src/bloomery/spec/entity.py`, `src/bloomery/emit/sqlmesh/__init__.py`, `tests/unit/test_spec/**`, `tests/unit/test_emit/**`, `tests/golden/**`, `pages/docs/reference/**`, `CHANGELOG.md`, `src/bloomery/ir/nodes.py`, `src/bloomery/resolve/build.py`, `tests/unit/test_resolve/**`, `src/bloomery/resolve/facets.py`. Acceptance: `uv run pytest tests/unit/test_spec tests/unit/test_emit tests/unit/test_resolve tests/golden -q`. Waits on P1.
- **P3 — A partition transform builds on Trino.** The Trino dialect port spells a partition transform in the singular, `day`, `month`, `year` or `hour`, and the SQLMesh emitter asks the port for it; every other dialect keeps its output. A unit test pins the Trino spelling for all four transforms, the Trino goldens move, and the partitioning docs say a Hive catalog takes a date column, not a transform. Settles row 8. Scope: `src/bloomery/dialects/**`, `src/bloomery/emit/sqlmesh/__init__.py`, `tests/unit/test_dialects/**`, `tests/unit/test_emit/**`, `tests/golden/**`, `pages/docs/concepts/specs-and-catalog.md`, `pages/docs/reference/spec-schemas.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_dialects tests/unit/test_emit tests/golden -q`. Waits on P2.

This spec was moved from torve's `S-0087` at commit 2356858e; its amendments and execution landings stay in git there.
