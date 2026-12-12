# Spec 0084 — A replayed parent brings its children back

- **Status:** ✅ Complete
- **Scope:** design; change fix(plan). Moved from torve's `S-0084`.
- **Related:** depends on Spec 0033, Spec 0060

---

## 1. Summary

A `referential` rule judges a child against its parent's silver rows, so a parent routed to quarantine is absent and its children are orphans: rewritten to `__unknown__`, quarantined or flagged by `on_missing`. When the parent's own rule is relaxed and the parent is replayed, nothing asks for the children: `plan()` names only the entity whose rule moved. Reproduced on DuckDB over `dirty_corpus`, the child stays `__unknown__` with its foreign key lost, its routed twin stays unresolved, and a blocking `coverage:` check on the parent fails every run from then on.

`plan()` extends the replay to the parent's dependents: an entity whose `referential` rule at `on_missing: quarantine` reaches an entity in `replay_scope` is named too, parents first, and one at `unknown_member` or `flag` is named in `backfill_scope`. No emitted SQL changes; the replay each entity already has is what brings its children back.

## 2. Motivation

Spec 0033 Q-5 asked what happens to the children of a quarantined parent, and Spec 0033 row 90 names the gap in coverage. The triage of 2026-10-01 ranked it first because it is a silent wrong answer in the shipped quality system, and the same shape follows any parent that simply arrives late.

## 3. Current state

`emit/lower/silver.py::_with_probes` LEFT JOINs the parent's silver relation on both targets and `quality/predicates.py::_referential` calls a child an orphan when the join finds nothing. `emit/lower/reconcile.py::coverage_audit_select` reports parents in silver with fewer than `min` children in silver. `plan/diff.py::_replay` names an entity only when its own change can admit rows its quarantine used to reject, such as a relaxed rule or a move to `flag` (Spec 0033 row 52), and neither `replay_scope` nor `backfill_scope` reaches a dependent. Replaying a child already works, because its re-evaluation re-runs the probe; nothing asks for it.

## 4. Goals / Non-goals

**Goals**

- A parent that comes back brings back the children it orphaned, through the replay each already has.
- The plan says which entities to replay and in which order.
- No emitted SQL changes, and no golden moves.

**Non-goals**

- Reading a reject table from silver (Spec 0033 row 12).
- Scheduling replay; bloomery executes nothing (Spec 0033 row 10).

## 5. Design

### 5.1 The-cascade

`replay_scope` grows to its dependents: any entity whose `referential` rule at `on_missing: quarantine` points, directly or through a chain, at an entity already in scope is named, ordered parents first (topologically, ties by name). A dependent at `unknown_member` or `flag` is named in `backfill_scope`: its rows in bronze's window are rebuilt, and rows bronze no longer holds keep their rewrite or flag, the documented limit of choosing those dispositions over `quarantine`. A child's replay runs after its parent's rows are admitted: after the parent's replay for type 1, after the next run for type 2.

## 6. Tests

- Relaxing a parent's rule names its quarantining child in `replay_scope` after the parent, and its `unknown_member` and `flag` children in `backfill_scope`.
- Tightening a rule names no dependent.
- Executed over `dirty_corpus` (spec text edited in the test): after the parent's replay and then the child's, the routed child is admitted and resolved.

## 7. Docs

`concepts/data-quality.md` and `how-to/add-quality-rules.md` say that replaying a parent names its children, in which order, and the limit for `unknown_member` and `flag`.

## 8. Risks

- Ordering is the caller's; a child replayed too early stays held, harmlessly, until the next replay.
- A blocking `coverage:` check on a parent fails runs between the parent's replay and the child's.
- A parent replayed in an upstream project is invisible to a downstream plan (Spec 0002 row 5).
- Found beside this and not settled here: a replayed row in a `full` entity disappears on that entity's next build once bronze has aged it out.

## 9. Alternatives

- Count a parent held in the reject table as present Rejected because it makes a reject table a silver input (Spec 0033 row 12), cannot see an upstream parent (Spec 0002 row 5), and admits a child no mart can join to
- Hold a child with its quarantined parent whatever its `on_missing` says Rejected because it breaks `unknown_member`'s promise to keep totals (Spec 0033 row 6) and forces a reject table onto entities whose specs compile today

## 10. Questions torve recorded

- **Q-1.** Is the limit acceptable, that an `unknown_member` or `flag` child outside bronze's window keeps its rewrite? The alternative is a reserved column keeping the original foreign key, so a replay can restore it; it is the only way such a parent's blocking coverage check clears without re-ingesting the rows, and it changes emitted SQL on both targets. (settled by row 5)
- **Q-2.** Should the plan mark these entities' replay as standing, a field a scheduler reads to run it every cycle, or is the documentation enough? (settled by row 6)

## 11. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** a reject table is not a semantic input (Spec 0033 row 12) and an upstream's stays upstream (Spec 0002 row 5). Cites Spec 0033 row 12, Spec 0002 row 5.
- **Row 2.** counting rows a mart cannot read would make coverage pass on data no query returns. Cites Spec 0033 row 90.
- **Row 3.** re-evaluating a child re-runs the probe, so its existing replay is the whole mechanism; Spec 0033 row 52 names an entity where rows can come back, and a child of a replayed parent is one, because the rows it orphaned can now resolve. Cites Spec 0033 row 52.
- **Row 4.** a child replayed before its parent stays held, so the order is the cascade's correctness.
- **Row 5.** those dispositions keep no reject row to replay; the limit is theirs and the docs say so. Cites Spec 0033 row 6.
- **Row 6.** replay is idempotent (Spec 0033 row 22) and bloomery executes nothing (Spec 0033 row 10). Cites Spec 0033 row 22, Spec 0033 row 10.

## 12. Phasing

- **P1 — Replaying a parent names its children.** `plan()` extends `replay_scope` to quarantining dependents, ordered parents first, and names `unknown_member` and `flag` dependents in `backfill_scope`; the CLI renders both. An execution test replays the `dirty_corpus` scenario by editing its spec text in the test. The docs say what the cascade does and its limit. No emitted SQL changes. Settles row 1 to row 6. The quality docs name the remedy for a child whose rows bronze no longer holds. Scope: `src/bloomery/plan/diff.py`, `src/bloomery/plan/model.py`, `src/bloomery/cli/render.py`, `pages/docs/concepts/data-quality.md`, `pages/docs/how-to/add-quality-rules.md`, `pages/docs/reference/api.md`, `tests/unit/test_plan/**`, `tests/property/test_plan_properties.py`, `tests/unit/test_cli.py`, `tests/execution/test_quarantine_replay.py`, `tests/unit/test_docs_floor.py`. Acceptance: `uv run pytest tests/unit/test_plan tests/property/test_plan_properties.py tests/unit/test_cli.py tests/execution/test_quarantine_replay.py tests/unit/test_docs_floor.py -q`; `uv run pytest tests/golden -q`.

This spec was moved from torve's `S-0084` at commit 2356858e; its amendments and execution landings stay in git there.
