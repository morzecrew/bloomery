# Spec 0095 — Picking a list element by a field

- **Status:** ✅ Complete
- **Scope:** design; change feat(transforms). Moved from torve's `S-0095`.
- **Related:** depends on Spec 0025, Spec 0033; informed by Spec 0012, Spec 0013, Spec 0044, Spec 0048

---

## 1. Summary

A `pick` transform that selects one element of a JSON list by the value of one of its fields, for sources that keep custom attributes as name and value pairs. `{pick: [name, "Источник заказа", value]}` reads the first object in the list whose `name` is `Источник заказа` and yields its `value` as text, or NULL. It ships on DuckDB, PostgreSQL and Trino, whose spellings were measured to agree, and every other port refuses it by name until it is measured on its own engine.

The JSONPath filter form, `$.attributes[?(@.name == 'X')].value`, is declined: no SQLGlot generator renders it, and the path grammar it would widen is shared by six other spec fields.

## 2. Motivation

**Three sources keep custom fields as lists of pairs (#312).**
- МойСклад: `attributes: [{"name": "Источник заказа", "type": "string", "value": "Сайт"}, …]`.
- amoCRM: `custom_fields_values: [{"field_code": "UTM_SOURCE", "values": [{"value": "google"}]}, …]`.
- Bitrix24 smart processes return user fields much the same way.

A mapping's `from:` takes a dotted path, so none of these values can be mapped, and an attribute's position in the list is not stable, so an index would not help even if the grammar allowed one.

**The workaround moves bronze away from the source.** The reporter copies each list into an object keyed by a slug of the name (`attrs.istochnik_zakaza`) at load time. Bronze then no longer holds what the source sent, every connector has to do the same, and a renamed attribute silently becomes a new key.

## 3. Current state

- **Paths.** `from:` is JSONPath-lite, dotted identifiers only (`spec/common.py:89`, typed as `JsonPath` at `:340`): no subscript, no filter. The same type serves a key's and a field's `from:`, a recipe's `from:` and `direct:`, a step's inputs and `unmapped:` (`spec/mapping.py:137`, `:158`, `:197`, `:198`, `:227`, `:366`), and the quarantine `redact:` list (`spec/quality.py`).
- **Extraction.** A path lowers to `JSONExtractScalar`, which is text (`ir/lower.py:47`).
- **SQLGlot.** It parses `[?(@.name == 'X')]` as a `JSONPathSelector`, and all seven generators bloomery targets refuse to render one: `Unsupported expression type JSONPathSelector` (measured on the pinned SQLGlot).
- **Transforms.** Arguments are positional strings and integers (`spec/mapping.py:47`). `json_path` returns a `variant` and is declared `nullifies` (`transforms/_builtins.py:649`).
- **Markers.** A transform a port must spell itself builds a marker, and the base render refuses any marker that survives to SQL generation as `UnsupportedByTarget` (`dialects/base.py:549`, the Spec 0044 pattern).
- **Lineage.** A mapped field's source node is `source.<relation>.<path>` (`resolve/graph.py:156`), so two fields read from one list would share one node.

**Measured spellings**, over ten edge cases on DuckDB 1.5.6, PostgreSQL 16 and Trino 483. `x` was the list as a JSON value (`json_extract(payload, '$.attributes')`), not the text a `from:` extraction yields, so the ports' spellings over text differ from these (`the-ports`):

```sql
-- DuckDB
list_filter(TRY_CAST(x AS JSON[]), lambda e: e ->> '$.name' = 'Источник заказа')[1] ->> '$.value'
-- PostgreSQL
jsonb_path_query_first(CAST(x AS JSONB), '$[*] ? (@.name == $v).value',
                       jsonb_build_object('v', 'Источник заказа')) #>> '{}'
-- Trino
json_extract_scalar(element_at(filter(TRY_CAST(x AS ARRAY(JSON)),
                    e -> json_extract_scalar(e, '$.name') = 'Источник заказа'), 1), '$.value')
```

The three engines agree on:
- a scalar value, and a numeric one;
- no match, an empty list and a missing key, which are all NULL;
- a value that is not a list, which is NULL;
- duplicate matches, where the first wins;
- non-object elements, which are skipped;
- a NULL value.

They disagree on a non-scalar value: DuckDB returns `{"deep":1}`, PostgreSQL `{"deep": 1}` with a space, and Trino NULL. A non-list value aborted the run on DuckDB until the cast was a `TRY_CAST`. The PostgreSQL spelling also compares JSON values where the other two compare text, so a numeric `name: 5` would not match the text `5` there. No measured case had a numeric match field, which is why they agreed.

## 4. Goals / Non-goals

**Goals**

- A mapping reads one attribute of a pairs list by the attribute's name, in a spelling a reader of the spec can follow.
- The same bronze gives the same value on every port that ships it.
- Bronze stays what the source sent.
- Lineage tells two attributes read from one list apart.

**Non-goals**

- **A JSONPath filter in `from:`.** No generator renders one, and the grammar is shared (`alternatives`).
- **Matching by anything but equality of text.** No prefix, no case folding, no regular expression; a project that needs one normalises the source in a step.
- **Returning a non-scalar value.** Engines disagree on its text, so it is NULL (row 1), and a nested value is reached through `pick`'s path instead.
- **The cloud ports, in this design.** Each ships when it is measured on its engine (row 5).

## 5. Design

### 5.1 The-transform

```yaml
channel:
  from: "$.payload.attributes"
  transform: [{pick: [name, "Источник заказа", value]}, trim]
utm_source:
  from: "$.payload.custom_fields_values"
  transform: [{pick: [field_code, UTM_SOURCE, "values[0].value"]}]
```

`pick` takes three positional strings, as every transform does: the field to match on, the text to match, and the path to take from the matching element. Its input is the list, as `string` (JSON text, which is what a `from:` extraction yields) or `variant`. Its output is a `string`. The match reads the element's field as scalar text, so a numeric field matches the text of its number, and the first match in list order wins. The result is NULL when:
- the input is not a list, which includes text that is not JSON at all;
- no element is an object whose field is a scalar equal to the text;
- the taken value is NULL;
- the taken value is not a scalar.

`pick` is declared `nullifies`, because a row with no match yields NULL from a non-NULL list on purpose. Spec 0033's `coercible` rule then does not read the NULL as a failed cast.

### 5.2 The-take-path

The take path is relative to the matched element: dotted identifiers, each optionally followed by `[n]` subscripts, such as `value` or `values[0].value`. The grammar is `pick`'s own, checked when the mapping loads. The shared `JsonPath` type is not widened, because six other fields read it and none of them asked for subscripts (row 2). The match field is a single identifier, and the match text is any non-empty string, rendered as a string literal by SQLGlot, so a quote in an attribute's name needs no escaping by the author.

### 5.3 The-ports

The builder returns a `BLM_PICK` marker. A port that declares `DialectFeature.PICK` rewrites it into its measured spelling, guarding the take so that a non-scalar value is NULL: DuckDB and PostgreSQL would otherwise return JSON text, with different spacing. The PostgreSQL port cannot use the jsonpath spelling measured above, because its `==` compares JSON values and PostgreSQL 16 has no `.string()` method to compare text. It reads the list through an ordered `jsonb_array_elements` subquery comparing `e ->> '<field>'` instead, and phase 2's differential measures that spelling against the other two. It checks its input with `pg_input_is_valid(<x>, 'jsonb')` before casting, because the cast raises on text that is not JSON where DuckDB's `TRY_CAST` returns NULL, and it checks the value is a top-level array (`jsonb_typeof`) before expanding it, because `jsonb_array_elements` raises on an object such as `{}`. Trino parses text with `TRY(json_parse(<x>))` before the `ARRAY(JSON)` cast, which takes a JSON value rather than its text; the measured spelling above was over a JSON value. Every port compares the field, and returns the take, only when it is a scalar: DuckDB's and PostgreSQL's `->>` turn an object into its text, so `{"name": {"a": 1}}` matched the text `{"a":1}` on DuckDB, while Trino's `json_extract_scalar` gives NULL. A port that does not declare the feature lets the marker reach the base render, which refuses it as `UnsupportedByTarget`, naming `pick` and the dialect. That is the existing marker refusal, given its own message. DuckDB, PostgreSQL and Trino declare the feature in this design. Snowflake, BigQuery and Databricks declare it when their spelling is measured on the engine (Spec 0012 row 2, and Spec 0013 row 2 for Snowflake). Redshift already refuses `json_path`, because its `SUPER` navigation is PartiQL rather than a JSON path (Spec 0015 row 4), and it refuses `pick` on the same terms until a spelling is measured there.

### 5.4 Lineage

A picked field's source node names its selection, `source.<relation>.<path>[<field>=<text>].<take>`. Two attributes read from one list are then two nodes, and a reader of `bloomery lineage` sees which attribute a field comes from. The edge stays `direct`, so Spec 0048 row 6's closed label vocabulary is unchanged.

## 6. Tests

- Load: `pick` with three strings is accepted, a take path outside its grammar and an empty match text are refused, and `from:` still refuses a subscript or a filter (row 2, row 3).
- A DuckDB execution test over the ten measured edge cases pins each answer, plus three found in review: text that is not JSON, a composite match field, and valid JSON that is not a list, each NULL. The input arrives as JSON text, as a `from:` extraction yields it (row 1).
- An engine differential on PostgreSQL 16 and Trino 483 replays the same cases and requires the DuckDB answers exactly, the non-scalar case included (row 1, row 4). It is engine-tier, so it needs Docker and runs in CI's engine matrix job rather than in a phase's acceptance commands, which planning keeps to commands that read no host service.
- Every unmeasured port refuses a mapping that uses `pick`, with `UnsupportedByTarget` naming the transform (row 5).
- Lineage: two fields picked from one list are two source nodes, and the edge label is `direct` (row 6).
- The type-conformance corpus gains a `pick` case for each input type, because `uncovered()` fails otherwise.

## 7. Docs

- The transforms reference: `pick`, its arguments, and what yields NULL.
- The schema reference's mapping section: the pairs-list example, and why the path filter is not the spelling.
- The dialects table: one row, with the refusing ports named.
- The agent skill's mapping reference, and the changelog.

## 8. Out of scope

- Snowflake, BigQuery, Databricks and Redshift spellings, until each is measured on its engine.
- Matching on more than one field, which a project can express today as two picks over the same list only when the fields agree.

## 9. Risks

- **Engines disagree on what counts as text.** The match reads a number as its text, and engines can format a number differently: `5` and `5.0` are not one string. The differential pins integers. A source that sends a float as a match field is a case the corpus does not hold yet.
- **A list with thousands of elements is scanned per row.** That is the cost of not reshaping bronze, and it is the engine's work, not the compiler's.
- **The refusal is per port**, so a project moving from DuckDB to Snowflake learns at compile time that `pick` is not there yet. That is the Spec 0025 row 3 trade, fail loud, accepted again.

## 10. About

Raised by #312. Triaged against `main` at `89185408`; the spellings were measured in throwaway containers, and the scripts are not part of the repository.

## 11. Alternatives

- A JSONPath filter in `from:`, `$.payload.attributes[?(@.name == 'X')].value`. Rejected because SQLGlot parses it as a `JSONPathSelector` that none of the seven generators bloomery targets renders, so every port would need its own translation of a general filter language. The same `JsonPath` type serves six other spec fields, which would all accept filters nothing can lower.
- A nested argument form, `{pick: {where: {name: X}, take: value}}`. Rejected because Transform arguments are positional strings and integers, and a mapping argument would change the parser and the JSON schema for every transform to serve one. Three positions carry the same meaning.
- Reshape the list into an object at load time. Rejected because It is the reporter's workaround: bronze stops being what the source sent, every connector repeats it, and a renamed attribute silently becomes a new key.
- Return the taken value as a `variant` for any shape. Rejected because The three measured engines give a non-scalar value three different texts, so the same bronze would give different values per port. A nested value is reached through the take path instead, which returns a scalar.

## 12. Questions torve recorded

- **Q-1.** Whether the match should also read a boolean or a number field by its JSON type rather than its text. Text equality is what all three engines agree on today, and a typed match would need its own differential. (open)

## 13. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** These are the answers DuckDB, PostgreSQL and Trino gave for ten edge cases, except the non-scalar one, where the three gave three texts. NULL is the only answer all three can give without guessing a formatting. `nullifies` is the flag Spec 0033's `coercible` rule reads so that a deliberate NULL is not quarantined as a failed cast. Cites Spec 0033 row 3.
- **Row 2.** `JsonPath` serves a key's and a field's `from:`, a recipe's `from:` and `direct:`, a step's inputs, `unmapped:` and the quarantine `redact:` list. Widening it for one transform would let six fields accept paths nothing lowers for them. Cites row 1.
- **Row 3.** SQLGlot parses the filter as a `JSONPathSelector`, and every one of the seven generators bloomery targets raises `Unsupported expression type JSONPathSelector` for it, measured on the pinned SQLGlot. Supporting it would mean translating a general filter language per port to serve one shape of it. Cites row 2.
- **Row 4.** The jsonpath spelling compares JSON values, so a numeric field would not match its text on PostgreSQL alone, and PostgreSQL 16 has no `.string()` method to compare text. The other two compare text already. Cites row 1, Spec 0025 row 5.
- **Row 5.** Spec 0025 row 3 fails loud rather than approximating. An emulator or a surrogate is evidence and never the oracle (Spec 0012 row 1), and no Snowflake rewrite is inherited without measurement on Snowflake (Spec 0013 row 2). Cites Spec 0025 row 3, Spec 0012 row 1, Spec 0013 row 2, Spec 0015 row 4.
- **Row 6.** `source_column_node` names a node by the extraction path alone, so two picks from one list would collapse into one node. Naming the selection changes no edge label, so Spec 0048 row 6's closed vocabulary is untouched. Cites Spec 0048 row 6.

## 14. Phasing

- **P1 — The transform, its grammar and DuckDB.** The `pick` transform in the default registry (row 1) with its take-path grammar (row 2), the `BLM_PICK` marker and the base render's refusal of it on a port without `DialectFeature.PICK` (row 4, row 5), and the DuckDB port's spelling. Tests drive `load_project` and `compile_project` through the mapping `transform:` list: the ten measured edge cases on DuckDB plus three found in review (text that is not JSON, a composite match field, and valid JSON that is not a list, each NULL), the input as JSON text as a `from:` extraction yields it, the load-time refusals, the refusal on an undeclaring port, and a type-conformance case per input type. Scope: `src/bloomery/transforms/_builtins.py`, `src/bloomery/spec/mapping.py`, `src/bloomery/dialects/base.py`, `src/bloomery/dialects/duckdb.py`, `tests/unit/test_transforms/**`, `tests/unit/test_dialects/test_base.py`, `tests/unit/test_dialects/test_duckdb.py`, `tests/execution/test_pick.py`, `tests/support/type_conformance.py`, `tests/golden/schema/mapping.json`. Acceptance: `uv run pytest tests/unit/test_transforms tests/unit/test_dialects tests/execution/test_pick.py -q`; `uv run mypy src`.
- **P2 — PostgreSQL and Trino, held to DuckDB's answers.** `DialectFeature.PICK` on the PostgreSQL and Trino ports (row 4), with an engine differential replaying phase 1's thirteen edge cases on PostgreSQL 16 and Trino 483 and requiring DuckDB's answers exactly, plus a numeric match field the measurement did not cover. The differential is engine-tier: it needs Docker, so it runs in CI's engine matrix job, and the acceptance below judges the port spellings offline. Scope: `src/bloomery/dialects/postgres.py`, `src/bloomery/dialects/trino.py`, `tests/unit/test_dialects/test_postgres.py`, `tests/unit/test_dialects/test_trino.py`, `tests/engines/test_pick_engines.py`. Acceptance: `uv run pytest tests/unit/test_dialects/test_postgres.py tests/unit/test_dialects/test_trino.py -q`; `uv run mypy src`. Waits on P1.
- **P3 — Lineage and the docs.** `build_graph` names a picked field's source node by its selection (row 6), and the transforms reference, the schema reference, the dialects table, the agent skill and the changelog describe `pick`. Scope: `src/bloomery/resolve/graph.py`, `tests/unit/test_resolve/test_graph.py`, `pages/docs/reference/transforms.md`, `pages/docs/reference/dialects.md`, `pages/docs/reference/spec-schemas.md`, `skills/bloomery-skills/references/**`, `/CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_resolve/test_graph.py tests/unit/test_docs_floor.py tests/unit/test_skills.py -q`. Waits on P2.

This spec was moved from torve's `S-0095` at commit 2356858e; its amendments and execution landings stay in git there.
