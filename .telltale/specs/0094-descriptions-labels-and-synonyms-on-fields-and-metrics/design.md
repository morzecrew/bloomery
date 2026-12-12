# Spec 0094 — Descriptions, labels and synonyms on fields and metrics

- **Status:** ✅ Complete
- **Scope:** design; change feat(spec). Moved from torve's `S-0094`.
- **Related:** depends on Spec 0024; informed by Spec 0011, Spec 0027, Spec 0030, Spec 0062, Spec 0079

---

## 1. Summary

Descriptions, labels and synonyms as annotations that route to their targets' own slots. An entity field gains `description:`, `label:` and `synonyms:`, a metric gains `label:` and `synonyms:`, and each reaches the slot its target has for it: MetricFlow's `description`, `label` and `config.meta`, Cube's `description`, `title` and `meta`, dbt's column `description`. None of them changes a SELECT, and a change to any of them is metadata-only in a plan.

Today a field's description arrives only through a bound `canonical:` field, which restates the column's history to add a sentence, and Cube receives no description at all, not even a metric's.

## 2. Motivation

**A dimension has nowhere to say what it is (#313).** `Field` refuses `description:` (`SpecModel` is `extra="forbid"`, `spec/common.py:469`), so a wide mart carries `product_brand` and `customer_kind` with nothing a catalog page, a chart axis or an agent choosing dimensions can show. Metrics have `description` (`spec/metrics.py:364`); the dimensions they are grouped by do not.

**The workaround restates history.** The one way a column gets a description today is binding a catalog canonical field that has one (`resolve/build.py:585`). Binding `canonical:` is a RESTATING change, which adds the entity to the backfill scope (Spec 0024 row 4): a project pays a backfill to attach a sentence.

**Synonyms are written into prose (#311).** A front end that maps a question to a `MetricRequest` matches the user's words to metric names. Users say «продажи», «оборот» or «сколько заработали» for `revenue`, and today the reporter writes them into the description, `Выручка по заказам, с НДС, по дате заказа. Синонимы — продажи, оборот, сколько заработали`. That mixes two things in one string, and MetricFlow and Cube receive the synonyms as prose.

**Cube emits no description.** Searching `emit/cube/__init__.py` and the Cube goldens finds no `description` and no `title`: a metric's authored description reaches MetricFlow and stops there.

## 3. Current state

- **Spec.** `Field` (`spec/entity.py:67`) carries `type`, `required`, `canonical`, `renamed_from`, `assert`, `classification` and `determines`. `Metric` carries `description` (`spec/metrics.py:364`), merged from a template with the authored value first (`resolve/metrics.py:99`). Neither has a label or synonyms.
- **IR.** `ColumnIR.description` already exists (`ir/nodes.py:661`) and is filled from the bound canonical field only (`resolve/build.py:585`, `:657`, `:667`). `MetricIR.description` exists (`ir/nodes.py:1061`). Neither node has a label or synonyms. `bloomery_ir_version` is 26 (`ir/nodes.py:1797`), and the canonical encoder writes every dataclass's field names and count (`ir/fingerprint.py:65`).
- **MetricFlow.** Dimensions take their source column's description through `(source_entity, source_column)` (`emit/metricflow/__init__.py:843`, `:360`), so a prefixed mart column and a date role's day bucket already inherit it. Metrics carry `description` (`:676`, `:700`). The semantic interfaces at 0.213.0 offer `description`, `label` and `config` on both `PydanticDimension` and `PydanticMetric`; `config.meta` already carries `owner` (`_config`, `:458`, Spec 0087 row 1).
- **Cube.** `_dimensions` (`emit/cube/__init__.py:226`) and `_measures` (`:336`) write no `description` and no `title`. A measure's `meta` carries `additivity`, `owner`, `grain` and the semi-additive policy (`_metric_meta`, `:158`).
- **dbt.** `schema.yml` lists an entity model's columns when they carry tests or a classification (`emit/dbt/__init__.py:1223`), with the classification under `meta`. No `description` is written.
- **SQLMesh.** No description is written.
- **Plan.** A change to `ColumnIR.description` is already ADDITIVE, "description changed (metadata only)", with no backfill (`plan/diff.py:763`).

## 4. Goals / Non-goals

**Goals**

- A field states its own description, label and synonyms, and a metric its label and synonyms, without binding a catalog field.
- Each reaches every target that has a slot for it, through that slot and no other, and Cube gains the descriptions it has never had, metrics' included.
- A mart column carries its source field's description, label and synonyms, as MetricFlow already does for descriptions.
- No SELECT changes, and a change to any of the three is metadata-only in a plan.

**Non-goals**

- **A free `meta:` passthrough.** Spec 0062 row 3 (LOCKED) prefers routed keys to an open map, because a key nobody routes cannot be refused when a target has no slot for it.
- **A per-mart override of a column's description.** A mart has no per-column authoring surface (Spec 0027 row 6), and a description belongs to the data, which is the same column under any prefix.
- **Localisation.** One label and one description per field or metric; a translated catalog is a different design.
- **Embedding or ranking descriptions.** That is retrieval (Spec 0011).

## 5. Design

### 5.1 The-spec-surface

```yaml
# entity_model.yaml
fields:
  brand:
    type: string
    description: The brand printed on the product, as the supplier spells it
    label: Brand
    synonyms: [бренд, марка, производитель]

# metrics.yaml
metrics:
  revenue:
    grain: order
    additivity: additive
    agg: sum
    expr: total
    description: Order revenue including VAT, by order date
    label: Revenue
    synonyms: [продажи, оборот, сколько заработали]
```

`description`, `label` and `synonyms` are optional on `Field`; `label` and `synonyms` are optional on `Metric`, beside its existing `description`. Each string is refused empty after stripping, and `label` is refused if it holds a line break, because every target renders it as a single-line title. `synonyms` is a list of distinct non-empty strings, refused when two are equal. The IR stores it sorted, so the authored order never reaches an artifact's bytes (Spec 0020). A metric template (`MetricTemplate`, in `spec/catalog.py`) gains the same two keys, and they merge like its `description`: the authored value wins, and an absent one takes the template's. For `synonyms` absence is `None`, not an empty list, so a metric can write `synonyms: []` to drop a template's.

### 5.2 Precedence-with-the-catalog

`ColumnIR.description` is the field's own `description:` when it has one, and the bound canonical field's otherwise. That is the order metrics already use, authored over template. A project can then describe a column without binding a canonical field, and a project that binds one keeps the catalog's text unless it writes its own. The label has no catalog counterpart and comes from the field alone.

### 5.3 Where-each-lands

| Annotation | MetricFlow | Cube | dbt `schema.yml` | SQLMesh |
|---|---|---|---|---|
| field `description` | dimension `description` (as today) | dimension `description` | column `description` | — |
| field `label` | dimension `label` | dimension `title` | — | — |
| field `synonyms` | dimension `config.meta.synonyms` | dimension `meta.synonyms` | column `meta.synonyms` | — |
| metric `description` | metric `description` (as today) | measure `description` | — | — |
| metric `label` | metric `label` | measure `title` | — | — |
| metric `synonyms` | metric `config.meta.synonyms` | measure `meta.synonyms` | — | — |

A metric has no dbt schema entry and no SQLMesh model of its own (the `_metric_meta` comment says so), so those columns stay empty. The dbt emitter writes a model's `schema.yml` entry today only for a column with tests or a classification (`emit/dbt/__init__.py:1223`), and a mart's only when it has an owner or grants, so an annotated column is a third reason for an entry and a mart's columns are listed for the first time. SQLMesh has `column_descriptions` and is left out until someone asks for it, since no consumer of the SQLMesh artifacts has. Synonyms never go into `label` or `description`: `label` is one display string, and the complaint in #311 is exactly that prose and synonyms share one slot.

### 5.4 Through-the-flatten

A mart column carries the description, label and synonyms of the column it was flattened from, prefixed or not, and a date role's buckets carry their source column's. MetricFlow already does this for descriptions by looking the column up through `(source_entity, source_column)`, and Cube and dbt marts use the same lookup. This is not the inheritance Spec 0062 row 2 refuses for `owner`. An owner is a claim about who answers for a relation, and a mart is a different relation; a description is a claim about the data, and a prefixed column is the same data.

### 5.5 The-ir-and-the-plan

`ColumnIR` gains `label: str | None` and `synonyms: tuple[str, ...]`, and `MetricIR` gains `label: str | None` and `synonyms: tuple[str, ...]`. `bloomery_ir_version` moves by one with them, because the canonical encoder writes field names and counts, so every fingerprint moves whether or not a project declares anything (Spec 0079 row 2's reasoning). In `plan/diff.py`, a change to a column's `label` or `synonyms`, or to a metric's `description`, `label` or `synonyms`, joins the column description's existing branch: ADDITIVE, metadata only, no backfill. Moving a description from a canonical binding to the field's own key is a metadata change. Only the `canonical:` link itself moving is RESTATING (Spec 0024 row 4).

## 6. Tests

- Load: each new key is accepted where it belongs and refused elsewhere, an empty string and a label with a line break are refused, duplicate synonyms are refused, and a template's label and synonyms merge under the authored ones (row 2, row 3).
- IR: a field's own description wins over its canonical field's, synonyms are sorted, and `bloomery_ir_version` is the bumped value (row 2, row 4).
- dbt: an entity whose only column metadata is an annotation, and an unowned mart without grants, both get `schema.yml` entries listing the annotated columns (row 5).
- Emit: one fixture declaring every annotation compiles for every target, and each value appears in exactly the slots of the routing table. Every existing golden's SQL is byte-identical, which is the assertion row 1 makes, not an assumption (row 1, row 5, row 6).
- Cube: a fixture's metric description now reaches its measure (row 6).
- Flatten: a prefixed mart column and a day bucket carry their source's description, label and synonyms on MetricFlow, Cube and dbt (row 7).
- Plan: a description, label or synonyms change is ADDITIVE metadata-only with an empty backfill, and moving a description off a canonical binding without changing the link restates nothing (row 8).

## 7. Docs

- `spec-schemas.md`: the new keys on `Field` and `Metric`.
- `annotate-a-spec.md`: the routing table, beside owner and classification.
- `emit-cube.md` and `emit-dbt.md`: what each annotation becomes there; the MetricFlow slots go in `annotate-a-spec.md`'s table, since no page is the MetricFlow target's own.
- The agent skill's metrics and entity references: synonyms on a metric or a field instead of in its description.
- A changelog entry naming the IR version bump.

## 8. Out of scope

- SQLMesh `column_descriptions`, until a consumer of the SQLMesh artifacts asks.

## 9. Risks

- **Every Cube golden whose fixture describes a metric moves**, gaining a `description:` line. That is the row 6 change landing, not drift, and the review should read it as such.
- **Every fingerprint moves once** with the IR version, and `plan()` refuses to diff across it. A project's first plan after upgrading cannot be shown as metadata-only.
- **No target reads `meta.synonyms` by itself.** A front end reads it from the artifact; a reader expecting Cube or MetricFlow to match synonyms natively will be disappointed, and the docs say so.
- **A description is a claim nothing checks.** bloomery carries the text; whether it is true is the author's, as with `owner`.

## 10. About

Raised by #311 (synonyms) and #313 (field descriptions), from a project that generates fields from source profiles and wants the reason an analyst approved to travel with the column. Triaged against `main` at `89185408`.

## 11. Alternatives

- An open `meta:` map on fields and metrics, passed to every target. Rejected because Spec 0062 row 3 rejected it for classification: a key nobody routes cannot be refused where a target has no slot for it, and it cannot be checked. Three routed keys cost three rows of the routing table.
- Synonyms written into `label` or into `description`. Rejected because `label` is a single display string, and the description is prose for a reader; #311's complaint is that the two uses already share one slot.
- Keep descriptions on the catalog's canonical fields only. Rejected because It is today's workaround, and binding `canonical:` is RESTATING with a backfill (Spec 0024 row 4) for a change that alters no value.
- Let a mart override a flattened column's description. Rejected because A mart has no per-column authoring surface (Spec 0027 row 6), and two marts describing one column differently is a disagreement about the data with nowhere to resolve it.

## 12. Questions torve recorded

- **Q-1.** Whether synonyms belong on entity fields and mart dimensions too, and if so where. Either Spec 0011's retrieval kind carries them, or `Field` does and Spec 0011 row 1 (LOCKED) is amended to say lexical aliases are not retrieval semantics. The owner's reading to make. (settled by row 9)

## 13. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** The rule Spec 0062 row 1 gives owner, classification and grants, for the same reason: an annotation that changed a query would be a semantics change wearing a documentation key. Locked by the owner, like its Spec 0062 counterpart: reversing it reaches every artifact a described project emits. Cites Spec 0062 row 1.
- **Row 2.** Authored over inherited is the order metrics already use against their templates (`resolve/metrics.py:99`). Binding `canonical:` only to get a description is RESTATING with a backfill (Spec 0024 row 4), which #313 reports as the workaround. Cites Spec 0024 row 4, Spec 0062 row 13.
- **Row 3.** The authored order carries no meaning and must not reach an artifact's bytes (Spec 0020). A duplicate in an author's list is a typo the loader can name. The merge cannot test the list for truth, as `description`'s does, because an empty list is then indistinguishable from an absent one and a metric could never drop a template's synonyms; absence is `None`. The metric set is its own spec kind, so the key does not touch the entity model that Spec 0011 row 1 keeps retrieval semantics off. Cites Spec 0011 row 1.
- **Row 4.** The canonical encoder writes each dataclass's field names and count, so a field with a default still moves every fingerprint, and every IR addition of this shape has bumped the version (Spec 0079 row 2). `ColumnIR.description` already exists, so descriptions add no field. Cites Spec 0020 row 3, Spec 0079 row 2.
- **Row 5.** Routed keys rather than a passthrough, as Spec 0062 row 3 decided for classification. `config.meta` and `meta` are where `owner` already goes on these targets (Spec 0087 row 1, `_metric_meta`), and neither target has a synonyms slot of its own. Cites row 1, Spec 0062 row 3, Spec 0087 row 1.
- **Row 6.** A search of the Cube emitter and its goldens finds no `description` and no `title`. A metric's description has reached MetricFlow since it was introduced and Cube never, which is the gap #313 names for dimensions, and it is the same one. Cites row 5.
- **Row 7.** Not the inheritance Spec 0062 row 2 refuses for `owner`. An owner is a claim about who answers for a relation, and a mart is another relation; a description is a claim about the data, and a prefixed column is the same data. Cites Spec 0062 row 2, Spec 0027 row 6.
- **Row 8.** The column description's branch in `plan/diff.py` already classifies its own change this way, and the new keys change no value any more than it does. The vocabulary stays Spec 0024 row 1's five members. Cites Spec 0024 row 1, Spec 0024 row 4.
- **Row 9.** Q-1 asked whether Spec 0011 row 1 (LOCKED) forbids the key, since it keeps retrieval semantics off the entity model. Spec 0011 row 15 says what row 1 means: how a corpus is embedded, indexed and ranked. The names a person uses for a column are annotations, the same kind of key as `classification:` (Spec 0062 row 13). A field has no template to merge from, so absence and an empty list mean the same thing here. Cites row 3, row 5, row 7, Spec 0011 row 15.
- **Row 10.** #343: the planner used the description as the label, so a front end guessed the name by cutting the sentence at its first comma. The fallback keeps every project that has only descriptions where it is. Cites row 3, row 5.
- **Row 11.** #364. The issue proposed `higher` as the default. Absent is kept undeclared instead, because a default written into every metric's metadata would state `higher` for a stock level or a pipeline count whose author never said so, and a consumer could no longer tell a declared `higher` from no declaration. Inferring it from a ratio's parts fails on the first ratio of two costs whose quotient is good news when it falls, or when it rises, depending on which cost is on top. Cites row 3, row 5, row 8.
- **Row 12.** #373. row 2 and row 3 labelled fields and metrics and left out the two things a person browses first, so a front end kept a dictionary beside the spec that drifted from it. Synonyms were left out, which the issue offered as optional: no consumer matches a question to a mart or an entity by another name yet, and each is a second key to keep honest. Cites row 1, row 2, row 5, row 8.
- **Row 13.** #373. The manifest declared a produced column's type and nullability only, so `customer_profile.segment` had no label though the same column on a mapped entity would. The issue suggested a wiring might override it, because the manifest is the platform's and the words may be the tenant's. That waits for a tenant who needs it: the override would be a second source for one value, with a precedence rule to decide. Cites row 2, row 5, row 7, row 8, Spec 0034 row 11.

## 14. Phasing

- **P1 — The keys, the IR fields and the version.** `Field.description`, `Field.label` and `Field.synonyms`, and `Metric.label` and `Metric.synonyms`, with their load-time refusals (row 2, row 3, row 9). `ColumnIR.label`, `ColumnIR.synonyms`, `MetricIR.label` and `MetricIR.synonyms`, filled by `build_project_ir`: a field's own description wins over its canonical field's, and a metric template's label and synonyms merge under the authored ones. `bloomery_ir_version` moves by one (row 4). Tests drive `load_project` and `build_project_ir`, and the JSON schema goldens change with the models. Scope: `src/bloomery/spec/entity.py`, `src/bloomery/spec/metrics.py`, `src/bloomery/spec/catalog.py`, `src/bloomery/resolve/build.py`, `src/bloomery/resolve/metrics.py`, `src/bloomery/ir/nodes.py`, `tests/unit/test_spec/**`, `tests/unit/test_ir/**`, `tests/unit/test_resolve/test_build.py`, `tests/golden/schema/**`. Acceptance: `uv run pytest tests/unit/test_spec tests/unit/test_ir tests/unit/test_resolve/test_build.py tests/golden/test_spec_schemas.py -q`; `uv run mypy src`.
- **P2 — Every target routes the annotations to its own slots.** `compile_project` routes each annotation by the table in `where-each-lands` (row 5): MetricFlow dimension and metric `description`, `label` and `config.meta.synonyms`; Cube `description`, `title` and `meta.synonyms`, with metric descriptions reaching Cube for the first time (row 6); dbt column `description` and `meta.synonyms`, with an entity's or a mart's schema entry written for annotation-only columns too. Mart columns and date buckets take their source column's annotations (row 7). Tests compile one fixture declaring every annotation for every target, and assert each existing golden's SQL unchanged (row 1). Scope: `src/bloomery/emit/metricflow/__init__.py`, `src/bloomery/emit/cube/__init__.py`, `src/bloomery/emit/dbt/__init__.py`, `tests/unit/test_emit/**`, `tests/golden/**/cube/**`, `tests/golden/**/metricflow/**`, `tests/golden/**/dbt/**`. Acceptance: `uv run pytest tests/unit/test_emit tests/golden -q`; `uv run mypy src`. Waits on P1.
- **P3 — The plan and the docs.** `plan()` classifies a change to a column's description, label or synonyms, or a metric's description, label or synonyms, as ADDITIVE metadata-only with an empty backfill (row 8). The schema reference, `annotate-a-spec.md`, `emit-cube.md`, `emit-dbt.md`, the agent skill and the changelog describe the keys and where each lands. Scope: `src/bloomery/plan/diff.py`, `tests/unit/test_plan/**`, `pages/docs/reference/spec-schemas.md`, `pages/docs/how-to/annotate-a-spec.md`, `pages/docs/how-to/emit-cube.md`, `pages/docs/how-to/emit-dbt.md`, `skills/bloomery-skills/references/**`, `/CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_plan tests/unit/test_docs_floor.py tests/unit/test_skills.py -q`. Waits on P2.

This spec was moved from torve's `S-0094` at commit 2356858e; its amendments and execution landings stay in git there.
