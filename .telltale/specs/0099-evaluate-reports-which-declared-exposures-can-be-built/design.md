# Spec 0099 — evaluate reports which declared exposures can be built

- **Status:** ✅ Complete
- **Scope:** `evaluate()` joins the exposures a project declares with the analysis it already
  computes, and says for each consumer whether the compiler would build everything it reads,
  and if not, what blocks it: the unreachable metrics, the open decisions that would unblock
  them, the leaves no single edit closes, and the refusals about it. One `StrEnum` and one
  frozen dataclass in `bloomery.evidence`, one field appended to `SpecEvidence`, one section in
  `bloomery resolve`'s table. No new refusal, advisory, exit code, IR field, fingerprint or
  emitted artifact; `OpenDecision` and `unresolved` are unchanged. Nothing about data:
  "ready" means the spec would build, never that rows arrived.
- **Related:** [`src/bloomery/evidence.py`](../../../src/bloomery/evidence.py),
  [`src/bloomery/cli/render.py`](../../../src/bloomery/cli/render.py),
  [`src/bloomery/guardrails/exposures.py`](../../../src/bloomery/guardrails/exposures.py);
  Spec 0039 (evidence as a value), Spec 0047 (open decisions), Spec 0057 (`bloomery check`),
  Spec 0063 (exposures).
- **Discussion:** github.com/morzecrew/bloomery/issues/439

---

## 1. Summary

`SpecEvidence.exposures` lists every declared exposure with a three-valued `state`
(`ready`, `blocked`, `undetermined`) and four join keys into the rest of the value:
`unreachable` (metric names), `decisions` (`OpenDecision.canonical`s), `undecided` (missing
leaves with no decision) and `refused_at` (refusal `source_path`s). `ready` is reported only
at `COMPLETE`. The CLI prints it as the last section of `bloomery resolve`; a CI gate is one
`jq` line over `--format json`.

## 2. Motivation

An `exposures:` document names each consumer and the metrics and marts it reads. `evaluate()`
knows which metrics are unreachable, which edit closes each gap and what was refused, and
nothing joins the two, so "which of my consumers cannot be built yet, and which edits unblock
each one" has no answer. Measured on `tests/fixtures/ecom_basic` with one exposure added:

```yaml
  margin_app:
    kind: application
    owner: finance@example.com
    depends_on:
      metrics: [gross_revenue, margin]
```

`bloomery resolve` reports `margin  missing: cogs` and `cogs  unlinked  order_item  direct
blocks: margin`, and nothing in it names `margin_app`. The project compiles by design
(`tests/unit/test_guardrails/test_exposures.py:71-81` pins that an exposure naming an
unreachable metric is not refused), and the dbt emitter writes `margin_app` with `margin`
only under `meta` (`src/bloomery/emit/dbt/__init__.py:1624-1626`). Spec 0063's motivation
names the gap: `resolve` "answers 'can this be computed', never 'does anyone compute it'".

The closest answer today is a manual join: `bloomery lineage --node exposure.margin_app
--direction upstream` reaches `canonical.cogs`, intersected by hand with
`evaluate().unresolved`. Every caller that does it restates the stage rule, the transitive
rule, the mart-measure rule and the merged-entity omission.

## 3. Current state

- `SpecEvidence` (`src/bloomery/evidence.py:347-467`) carries `stage_reached`, `reachable`,
  `unreachable`, `refusals`, `marts`, `entities`, `fingerprint`, `unresolved`, `provenance`,
  `checked`, `advisories`; nothing mentions exposures. Fields are appended, never inserted,
  because every field has a default and an insertion silently rebinds positional callers
  (`evidence.py:423-432`, S-0035/D-1).
- `OpenDecision.blocks` lists the blocked metrics, transitively and sorted
  (`evidence.py:338-341`); S-0047/D-11 leaves "which marts" to the caller. A canonical whose
  entity is built by several mappings gets no `OpenDecision` (`evidence.py:569-583`,
  S-0047/D-9); without a catalog `_unresolved` returns `()` (`evidence.py:548-549`).
- Every tuple is empty both when nothing was found and when the stage that finds it never
  ran (`evidence.py:351-356`, S-0039/D-5); only `checked` avoids it by being `None`
  (`evidence.py:446-455`).
- `_partial` (`evidence.py:818-874`) has three widths: refused before a resolution (refusals
  only), refused with a resolution but no IR (reachability and `unresolved`), refused with a
  draft IR (`_from_ir`). `_advisories()` is called at each.
- `load_project` refuses an exposure whose `depends_on` names nothing
  (`src/bloomery/spec/exposures.py:126-147`). `Project.exposures` is `ExposureSet | None`
  (`src/bloomery/spec/project.py:77`); `ExposureDependsOn` has `metrics` and `marts`
  (`spec/exposures.py:60-61`); a mart's authored `measures` is `spec/marts.py:205`.
- Refusal addresses are literals the guardrails write: a dangling name at
  `exposures: exposures.<name>` (`guardrails/exposures.py:110`); an unmet
  `requires_evidence` at `exposures: exposures.<name>.requires_evidence`
  (`guardrails/evidence.py:538, 550, 570`) or `marts: marts.<name>.requires_evidence`
  (`:475, 486`); a mart the flattener refuses under `marts: marts.<name>` (`marts/flatten.py:781`),
  including an unreachable measure at `marts: marts.<mart>.measures.<metric>`
  (`flatten.py:584-595`); metric-level guards at `metrics: metrics.<name>`
  (`guardrails/grain.py:263`, `additivity.py:401`, `metrics.py:727`, `arithmetic.py:281`).
  A mart with an unreachable measure is therefore refused at the guardrail stage, never
  reported at `COMPLETE`.
- Imported names never appear in reachability: resolution runs without the upstream, and the
  import guard refuses an imported name the upstream does not carry
  (`guardrails/imports.py:283-303`).
- The CLI's exit rule is a function of the stage alone (`cli/__init__.py:337-353`); `check`
  passes a project with an unreachable metric or an open decision
  (`cli/__init__.py:374-379`, `tests/unit/test_cli.py:1734`).
- `render_evidence` (`cli/render.py:280-350`) prints `Open decisions` and `Marts` only when
  non-empty, and `Refusals` last.

## 4. Goals / Non-goals

**Goals**

- One entry per declared exposure, at every stage, that a caller reads instead of
  re-deriving the join.
- A partial analysis can never read as ready.
- Each entry references the evidence it rests on by a key the value already uses.

**Non-goals**

- Anything about data: freshness, arrival, a dashboard working (S-0039/D-6).
- Per-target answers: whether a target serves a reachable metric no mart lists.
  `evaluate()` stops before emission (`evidence.py:913-916`).
- A new refusal, advisory code or exit code; ranking or recommending decisions
  (S-0047/D-2, D-4); changing `OpenDecision` or lifting the merged-entity omission.

## 5. Design

### 5.1 The value

```python
class Readiness(StrEnum):
    #: Analysis reached COMPLETE and found no blocker.
    READY = "ready"
    #: At least one blocker was found, at any stage.
    BLOCKED = "blocked"
    #: Analysis stopped before COMPLETE, and the stages that ran found no blocker.
    UNDETERMINED = "undetermined"


@dataclass(frozen=True, slots=True)
class ExposureReadiness:
    name: str
    state: Readiness
    unreachable: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()
    undecided: tuple[str, ...] = ()
    refused_at: tuple[str, ...] = ()
```

`SpecEvidence` gains `exposures: tuple[ExposureReadiness, ...] = ()` after `advisories`,
sorted by `name`; the class docstring's sort-key table gains `exposures → name`.

Decisions are referenced by `canonical`, not embedded and not by index. `canonical` is unique
in `unresolved` and is its sort key; an index silently repoints when the sort changes, and
embedding copies `options` and `blocks` into every exposure that shares the decision, N
copies that can drift. `refused_at` uses `source_path` for the same reason: it is the
address the CLI and docs already join on, and a `BloomeryError` has no other key. No `kind`:
under the signature-closure rule (`tests/unit/test_signature_closure.py`) it would export
`ExposureKind` from the root, and readiness does not need it.

### 5.2 Rules

1. **What an exposure reads:** its `depends_on.metrics`, plus the authored `measures` of every
   local mart in `depends_on.marts`. Imported and undeclared names add nothing (the import
   guard and `DanglingExposure` cover them). `requires_metrics` is not walked:
   `UnreachableMetric` is already transitive, with leaves in `missing` and the chain in `via`.
2. **`unreachable`:** the metrics of rule 1 named in `SpecEvidence.unreachable`.
3. **`decisions`:** the `canonical` of each `unresolved` entry whose `blocks` shares a metric
   with `unreachable`. **`undecided`:** the union of `missing` over `unreachable`, minus
   `decisions`; today that is a leaf on a merged entity (S-0047/D-9), or every leaf when no
   catalog was given.
4. **`refused_at`:** the `source_path` of every refusal equal to, or starting with followed
   by `.`, one of `exposures: exposures.<name>`, `marts: marts.<m>` for each `m` in
   `depends_on.marts`, `metrics: metrics.<x>` for each `x` of rule 1. The `.` boundary keeps
   `order_items_v2` from matching `order_items`.
5. **`state`:** `BLOCKED` if `unreachable` or `refused_at` is non-empty; otherwise `READY` if
   `stage_reached is COMPLETE`; otherwise `UNDETERMINED`.
6. **Every declared exposure appears at every stage.** Before a resolution, `unreachable`,
   `decisions` and `undecided` are empty because they were not computed, and `state` is
   `UNDETERMINED` unless rule 4 attributes a refusal. `exposures == ()` means exactly "no
   `exposures:` document", at every stage.

| Case | Stage | `state` | Fields |
|---|---|---|---|
| No `exposures:` document | any | — | `exposures == ()` |
| Everything it reads is reachable | `COMPLETE` | `ready` | all empty |
| Reads an unreachable metric, directly or via another | `COMPLETE` | `blocked` | `unreachable=("margin",)`, `decisions=("cogs",)` |
| Blocked only on a merged entity's leaf | `COMPLETE` | `blocked` | `decisions=()`, `undecided=("leaf",)` |
| Names a mart measuring an unreachable metric | `GUARDRAILS` | `blocked` | `refused_at=("marts: marts.order_items.measures.margin",)`, `decisions=("cogs",)` |
| Names a mart another guard refuses | `GUARDRAILS` | `blocked` | `refused_at` holds the mart path(s) |
| Names an undeclared metric or mart | `GUARDRAILS` | `blocked` | `refused_at=("exposures: exposures.<name>",)` |
| `requires_evidence: locked` not met | `GUARDRAILS` | `blocked` | `refused_at=("exposures: exposures.<name>.requires_evidence",)` |
| Nothing attributed, project refused elsewhere | before `COMPLETE` | `undetermined` | all empty |
| Names an imported metric or mart | `COMPLETE` | `ready` | the import guard covers it |

### 5.3 Where it is computed

One pure `_exposures(project, stage, unreachable, unresolved, refusals)` in `evidence.py`,
called wherever a `SpecEvidence` is built: `_from_ir` and both narrower branches of
`_partial`. It reads the authored `project.exposures` and `project.marts`, never the draft IR
(which before `GUARDRAILS` does not exist, and which lacks a mart that failed to flatten). It
adds no analysis and touches neither `pipeline()`, the IR, an emitter nor a guardrail.
`ExposureReadiness` and `Readiness` join `bloomery.evidence.__all__` and `bloomery.__all__`.
`SpecEncoder` already writes frozen dataclasses as objects and a `StrEnum` as its value;
only the enum count in its docstring (`cli/serialize.py:18`) moves.

### 5.4 Not a refusal, not an advisory, same exit codes

A refusal would make an exposure's validity depend on whether some other document supplies a
leaf (`test_exposures.py:71-81`), and `check` already declines to fail on an unreachable
metric or open decision (`cli/__init__.py:374-379`); a blocked exposure is those two facts
grouped by consumer. An advisory is prose and not API (`evidence.py:127-130`), and the join is
the point. `_evidence_exit` stays a function of the stage. A gate is one line, with no new
flag and no second exit contract:

```bash
bloomery resolve specs/ --format json | jq -e '[.exposures[] | select(.state != "ready")] == []'
```

### 5.5 CLI

`bloomery resolve` prints `Exposures (N)` after `Refusals`, only when `exposures` is
non-empty: the sections above say what is wrong, this one says who it reaches. Each row is the
name, the state, then `unreachable: …`, `decisions: …`, `no single edit: …` (the `undecided`
leaves) and `refused at: …`, each only when non-empty.

```console
Exposures (3)
  finance_extract        ready
  margin_app             blocked  unreachable: margin  decisions: cogs
  weekly_revenue_review  ready
```

`bloomery check`'s table is unchanged (S-0057/D-5 restricts it to checked surfaces); its
`--format json` carries `exposures` because it dumps the same value.

## 6. Tests

- **Unit, `tests/unit/test_exposure_readiness.py`:** `ecom_basic` as shipped (both
  exposures `ready`); `margin_app` (`blocked`, `("margin",)`, `("cogs",)`, the decision is a
  canonical in `unresolved`); transitive (a derived metric over a blocked one); merged entity
  (`undecided`); a mart with an unreachable measure (`GUARDRAILS`, the mart path, a sibling
  exposure `undetermined`); a dangling name; `requires_evidence: locked`; prefix boundary
  (`order_items` / `order_items_v2`); a refusal before resolution (every exposure listed);
  imports (`ready`); no document (`()` at `COMPLETE` and after a refusal); a corpus sweep
  over loadable fixtures checking sort order, `READY ⇒ COMPLETE` and every key resolving.
  Extend `test_a_field_added_to_the_value_does_not_rebind_a_positional_caller`.
- **Unit, `tests/unit/test_cli.py`:** the section prints last and only when declared, with
  `undetermined` rows before `COMPLETE`; `check`'s table unchanged; a `COMPLETE` project with
  a blocked exposure exits `0` from `resolve` and `check`.
- **Property:** `exposures` is invariant under permuting the `exposures:` mapping and each
  `depends_on` list.
- **Golden:** none added; none moves.

## 7. Out of scope

- **Attributing a refusal on a metric reached only through `requires_metrics`.** Such an
  exposure reads `undetermined` where `blocked` would be more precise; it never reads
  `ready`. Walking the closure would duplicate reachability's own walk.
- **A structured subject on `GuardrailError`** to replace the `source_path` prefix rule. It
  would touch every guard; the literals are stable and pinned by one test per family.
- **A summary line in `check`'s table** (S-0057/D-5).
- **Rollups:** an exposure cannot name one (`guardrails/exposures.py:68-81`).

## 8. Risks

- **A guard that writes a new path shape** escapes rule 4, and the exposure reads
  `undetermined` instead of `blocked`. Never a false `ready`: rule 5 requires `COMPLETE`,
  where there are no refusals.
- **Read as "the data is there".** The docs say "the compiler would build everything it
  reads" in the first sentence of the section.

## 9. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

## 10. Phasing

- **P1 — the value, the CLI section, docs.** One PR: `evidence.py`, exports, `render.py`,
  tests, `pages/docs/how-to/evaluate-a-spec.md`, `declare-an-exposure.md`, `use-the-cli.md`,
  `reference/api.md`, the shipped skill's exposures and errors references, `CHANGELOG.md`.
