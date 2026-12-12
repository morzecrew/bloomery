# Spec 0080 — A mart may read the current version of a type2 entity

- **Status:** ✅ Complete
- **Scope:** design; change feat(marts). Moved from torve's `S-0080`.
- **Related:** depends on Spec 0040, Spec 0017; informed by Spec 0027, Spec 0076

---

## 1. Summary

A mart based on an `scd: type2` entity is refused as `HistoricalFanout` (Spec 0040 row 2), and nothing an author writes lifts the refusal. Its only way out today is a second, type1 entity built from the first, which needs a Tier-2 step because a mapping has no row filter. The commonest thing an author wants from a history table, the current version of each key, is one predicate away: `valid_to IS NULL`.

A mart declares `reading: current` on its base, and a flatten step may declare it on its `via:` in place of `as_of:`. The mart then reads only the current version of each key, so its grain is the entity's key again and every measure over it counts keys, not revisions. The default is unchanged: a type2 base with no reading is refused as it is today.

## 2. Motivation

Spec 0040 Q-1 asked for this escape and guessed at a version-grained mart; the validity columns it needed have since shipped as the shared IR constants `VALID_FROM` and `VALID_TO`, and `emit/lower/silver.py` already writes the current predicate for its own audits. The point-in-time half of the problem is built (`as_of:` on a flatten `via:`, Spec 0040 §5.3); the current half is not, and the workaround costs a step and a second relation per history table. Spec 0040's own alternatives rejected "filter to current" as a default and kept it "available as something the author writes explicitly", which is what this document gives.

## 3. Current state

`src/bloomery/marts/flatten.py` refuses a type2 base unconditionally at `marts.<m>.base` with `HistoricalFanout`, whose fix text points at a type1 current-view entity. A flatten hop onto a type2 entity is qualified through `semantic/historical.py::qualify_as_of`, whose states are the one reading the mart guard and the closure share (Spec 0017 row 4). `semantic/closure.py` gives a type2 entity no grain and `can_roll_up` refuses a type2 source with `HISTORICAL_GRAIN`; Spec 0017 row 3 (LOCKED) closes the list of dependency kinds. `MartJoinIR.as_of` carries the point-in-time anchor, and `emit/lower/predicates.py::as_of_conditions` renders it. The IR version is 24.

## 4. Goals / Non-goals

**Goals**

- An author can base a mart on the current version of a type2 entity, and flatten one, with one declared key.
- Every measure over such a mart counts keys, and the compiler can prove its grain.
- A type2 base with no declared reading is refused exactly as today.

**Non-goals**

- A version-grained mart (one row per key per version). It needs grain vocabulary this compiler does not have.
- A mart read at a fixed instant. The anchor is the author's column on a flatten hop; a literal instant is a separate design.
- Closing keys deleted in the source. Whether a hard delete ends a version is the ingestion's, and neither target is configured to do it.

## 5. Design

### 5.1 The-reading

A mart's `base` gains a sibling key, `reading: current`, and a flatten step's `via:` gains the same key as an alternative to `as_of:`. It is a separate key, not a sentinel value of `as_of:`, because `as_of:` names a column and a base column named `current` would collide. `reading:` is refused on a non-historical entity (there is only one version) and beside `as_of:` on the same hop (the two readings contradict).

### 5.2 What-it-lowers-to

The current predicate is `valid_to IS NULL` over the shared `VALID_TO` column. On the base it is a `WHERE` on the mart's select; on a flatten hop it joins the join condition, the way `as_of_conditions` does. `emit/lower/silver.py::_current_version` is lifted into `emit/lower/predicates.py` so the audit and the mart read one definition. `MartIR` and `MartJoinIR` carry the reading, so `bloomery_ir_version` moves to 25 and every fingerprint with it, once.

### 5.3 Materialization

A mart that reads current versions is rebuilt whole. Under incremental materialization an old partition keeps the version that was current when it was written, so the mart would disagree with itself. A current-reading mart declared incremental is refused, naming the reading and the materialization.

### 5.4 The-grain

`qualify_as_of` gains a `CURRENT` state, so the mart guard and the closure keep one reading (Spec 0017 row 4). The closure gives a current-read type2 entity its key's grain, which lets a rollup over the mart prove as it would over a type1 entity. That is a new dependency kind, and Spec 0017 row 3 closes the list of kinds: the owner accepted amending it, which Spec 0017 A-1 records, and phase 2 implements it. Until phase 2 lands, a rollup over a current-reading mart is refused with `HISTORICAL_GRAIN` as it is today, and the mart itself compiles.

## 6. Tests

- A type2 base with `reading: current` compiles, and its select carries `valid_to IS NULL`; executed on DuckDB, a key with three versions counts once.
- A flatten `via:` with `reading: current` joins only current versions; `reading:` beside `as_of:` is refused, and on a type1 entity is refused.
- A current-reading mart declared incremental is refused.
- A type2 base with no reading is still refused as `HistoricalFanout` (`scd2_mart_refusal` keeps its golden).
- After phase 2, a rollup over a current-reading mart proves its grain.
- Until phase 2, the `HistoricalFanout` fix text is unchanged; after it, the text leads with `reading: current`.

## 7. Docs

`concepts/wide-marts.md` gains the reading beside `as_of:`; `reference/errors.md` names the two new refusals; `reference/spec-schemas.md` carries the key; the `HistoricalFanout` fix text names `reading: current`.

## 8. Out of scope

- Semantic corpus case 003's `unanchored` arm stays what it is: a flatten with no reading and no anchor is refused.
- A `reading:` on a mapping. The reading is a mart's choice about a history, not a property of the history.

## 9. Risks

- The IR bump moves every golden's fingerprint header, as v7 and v24 did.
- A current reading hides history an author may have wanted; the refusal stays the default, so the choice is written.
- The grain proof waits on a LOCKED row's amendment; until then rollups over these marts are refused.

## 10. Alternatives

- `as_of: current` as a sentinel value of the existing key Rejected because `as_of:` names a column of the base, and a column named `current` would silently change meaning
- A version-grained mart, Spec 0040 Q-1's own guess Rejected because a measure's grain must equal its mart's grain (Spec 0027 row 2), and the grain vocabulary has no version component; it is a larger design with no user waiting on it

## 11. Questions torve recorded

- **Q-1.** Should the `HistoricalFanout` fix text lead with `reading: current` and keep the type1-entity route as the second option, or stay as it is until phase 2 lands? (settled by row 5)

## 12. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** Spec 0040 kept filter-to-current available as something the author writes explicitly, and the validity columns it needs have shipped. Cites Spec 0040 row 2.
- **Row 2.** `_current_version` already writes this predicate for audits; a second definition is a second thing to drift.
- **Row 3.** an incremental mart over a moving current reading disagrees with itself across partitions.
- **Row 4.** the current reading restores one row per key, which is exactly the grain the entity key states. Cites Spec 0017 row 3, Spec 0017 row 4, Spec 0017 row 16.
- **Row 5.** until the closure proves a current-reading mart's grain, a rollup over one is refused with `HISTORICAL_GRAIN`, so advice that led there would trade the author's refusal for a second one. Cites row 4.

## 13. Phasing

- **P1 — A mart reads the current version of a type2 entity.** `reading: current` on a mart's base and on a flatten `via:`, validated in `marts/flatten.py` (refused on a non-historical entity, beside `as_of:`, and on an incremental mart), carried on `MartIR`/`MartJoinIR` (IR version 25), lowered to `valid_to IS NULL` through a predicate lifted from `emit/lower/silver.py` into `emit/lower/predicates.py`. A new fixture with a three-version key executes on DuckDB and counts it once; `scd2_mart_refusal` still refuses. Goldens move for the IR version. Settles row 1, row 2 and row 3. Scope: `src/bloomery/spec/marts.py`, `src/bloomery/marts/flatten.py`, `src/bloomery/ir/**`, `src/bloomery/emit/lower/**`, `src/bloomery/semantic/historical.py`, `tests/unit/test_marts/**`, `tests/execution/test_as_of_join.py`, `tests/fixtures/scd2_current/**`, `tests/golden/**`, `src/bloomery/resolve/facets.py`, `tests/unit/test_resolve/**`, `tests/unit/test_ir/test_nodes.py`, `tests/unit/test_planner/test_parity.py`, `tests/unit/test_planner/parity_baseline.tsv`. Acceptance: `uv run pytest tests/unit/test_marts tests/execution/test_as_of_join.py tests/golden -q`.
- **P2 — The closure proves a current-reading mart's grain.** `qualify_as_of`'s `CURRENT` state reaches the closure, which gives a current-read type2 entity its key's grain, and `can_roll_up` proves a rollup over such a mart. The `HistoricalFanout` fix text then leads with the current reading, and its refusal goldens move with it. Implements Spec 0017 A-1, the owner's amendment of row 3. Settles row 4 and row 5. Scope: `src/bloomery/semantic/**`, `tests/unit/test_semantic/**`, `src/bloomery/marts/flatten.py`, `tests/unit/test_guardrails/test_stage.py`, `tests/golden/refusals/**`. Acceptance: `uv run pytest tests/unit/test_semantic -q`; `uv run pytest tests/golden/test_refusal_messages.py tests/unit/test_guardrails/test_stage.py tests/unit/test_examples.py -q`. Waits on P1.
- **P3 — The docs name the reading.** `concepts/wide-marts.md`, `reference/errors.md` and `reference/spec-schemas.md` carry `reading: current`, its two refusals and its materialization rule. Scope: `pages/docs/concepts/wide-marts.md`, `pages/docs/reference/errors.md`, `pages/docs/reference/spec-schemas.md`. Acceptance: `uv run pytest tests/unit/test_docs_floor.py tests/unit/test_docs_snippets.py -q`. Waits on P1.

This spec was moved from torve's `S-0080` at commit 2356858e; its amendments and execution landings stay in git there.
