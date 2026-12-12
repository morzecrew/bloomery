# Spec 0091 — A recipe's operands carry types

- **Status:** ✅ Complete
- **Scope:** design; change fix(resolve). Moved from torve's `S-0091`.
- **Related:** depends on Spec 0022, Spec 0090

---

## 1. Summary

A catalog recipe's `expr:` is evaluated over raw source extractions: each name in `requires` is bound to a path in the mapping's `from:` and lowered with none of the entity field's transform chain. A nested JSON path is always text (`->>` on PostgreSQL), and a bronze column can be text too, so `line_total / quantity` is `numeric / text` and PostgreSQL and BigQuery refuse the model before it reads a row (#269).

A recipe gains an optional `types:` mapping from its required names to logical types. Before the expression is evaluated, every operand is cast to the type `types:` names, or else to the declared type of the canonical field of that name, the same name-to-catalog resolution the arithmetic guardrails already use for an operand's unit and tax basis. An operand typed neither way, under arithmetic, is refused at compile time with the `types:` entry that fixes it.

## 2. Motivation

Found in the Spec 0090 review on #266 (codeant, PostgreSQL and BigQuery goldens) and filed as #269 on 2026-10-07; the owner asked for the issue and its fix the same day. The reference page's old note on recipe division already named the missing piece: operand types the recipe grammar does not carry.

## 3. Current state

`spec/catalog.py::Recipe` holds `id`, `requires` and `expr`. `resolve/build.py::_recipe_expr` substitutes each required name with `ir/lower.py::extraction(path)`, a bare column or a `JSONExtractScalar`, then casts only the result to the declared type. `guardrails/arithmetic.py::_lookup` resolves an operand's unit, tax basis and currency by the canonical field of the same name and treats a name the catalog does not describe as `unknown`. `ecom_basic`'s `from_total` divides the raw `total` by the raw `qty`, while the same mapping's `quantity` field is `CAST(qty AS INT)`.

## 4. Goals / Non-goals

**Goals**

- Every operand of a recipe's arithmetic is cast to a declared type before the operator applies.
- A recipe over text-shaped extractions compiles to a model that runs on PostgreSQL and BigQuery.
- A missing type is a compile-time refusal that names the fix, never an engine error.

**Non-goals**

- Running an entity field's transform chain on a recipe operand of the same name; a recipe's operand is an alias slot, not a field (Spec 0022).
- Inferring bronze column types from the warehouse.
- Casting operands to the recipe's declared type, which rounds an operand finer than that type.
- Checking that a declared operand type suits its operator; a `types:` entry is the author's declaration, as a canonical field's `type:` is.

## 5. Design

### 5.1 The-grammar

```yaml
recipes:
  - id: from_total
    requires: [line_total, quantity]
    types: {line_total: "decimal(12,4)"}
    expr: line_total / quantity
```

`types:` keeps `requires` a list of names, so every reader of `requires` is untouched. `quantity` needs no entry: it is a canonical field declared `int`. A `types:` key that `requires` does not name is refused at load, like a surplus `from:` alias (Spec 0022). In flow style a type is quoted: the comma in `decimal(12,4)` would otherwise end the entry.

### 5.2 The-lowering

`_recipe_expr` substitutes `CAST(<extraction> AS <type>)` for each operand, in the neutral type the port renders, before Spec 0090 row 3's division marking. `ecom_basic`'s `unit_price` becomes `CAST(CAST(CAST(total AS DECIMAL(12, 4)) AS DECIMAL(38, 9)) / CAST(qty AS INT) AS DECIMAL(12, 4))`: a text `qty` or a `->>` extraction is now a number before the division. The identity recipe (no `expr:`) already casts its one operand to the declared type and is unchanged.

## 6. Tests

- `types:` loads and round-trips; a key `requires` does not name is refused at load (row 1).
- A recipe over a text operand lowers to a cast of the extraction; a nested JSON path operand lowers to a cast of the `->>` extraction; a canonical-field operand takes that field's type (row 2).
- An untyped non-canonical operand under `+`, `-`, `*` or `/` is refused naming the recipe, the operand and the `types:` entry; one outside arithmetic is not (row 3).
- The whole unit selection and `tests/execution` pass over the repository's typed catalogs, and the goldens re-bless with the casts (row 4).

## 7. Risks

- A catalog that compiled before is refused if a recipe does arithmetic on a name that is neither typed nor a canonical field. That is the point of row 3, and the changelog's upgrade note gives the one-line `types:` entry that fixes it.
- Every project with a dividing or multiplying recipe compiles a different silver model, so its fingerprint moves; recompile and re-plan, as for Spec 0090.
- A canonical field's declared type is applied to an operand of the same name; a recipe whose operand shares a canonical field's name but means something else gets that type. `types:` overrides it.

## 8. Alternatives

- Cast every operand to the recipe's declared type. Rejected because A divisor of 0.00005 cast to decimal(12, 4) is 0.0001; tried in a review round on #266 and abandoned.
- Run the entity field's transform chain on an operand of the same name. Rejected because A recipe's operand is an alias slot, not a field (Spec 0022); `line_total` has no field to borrow from.
- Richer `requires` entries (`{name: type}`). Rejected because Six readers of `requires` would change for a fact only the lowering and the refusal need.

## 9. Questions torve recorded

- **Q-1.** row 3 refuses an untyped operand under arithmetic. The alternative is to leave it raw, as today, so no catalog that compiled stops compiling, at the cost of #269 staying open for non-canonical names. The lean is row 3: bloomery refuses rather than ship a model that can fail. (settled by row 3)

## 10. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** A separate key keeps `requires` a tuple of names for its six readers; a richer `requires` entry would touch each of them.
- **Row 2.** The canonical fallback is the resolution `guardrails/arithmetic.py::_lookup` already applies to an operand's unit and tax basis (Spec 0023 row 3), so a name means one thing to both. Cites Spec 0023 row 3.
- **Row 3.** Leaving such an operand raw keeps #269 open for every non-canonical name; casting it to the declared type rounds an operand finer than that type.
- **Row 4.** row 3 refuses catalogs that compiled before; the upgrade note is where they learn the one-line fix.

## 11. Phasing

- **P1 — Operands are typed before a recipe's arithmetic.** `Recipe.types` with its load check and schema; `_recipe_expr` casts each operand per row 2; the refusal of row 3 in `resolve_recipe`. Every catalog the repository compiles that computes over a non-canonical operand gains `types:` — the fixtures, `tests/execution`, `examples`, `fuzz` and the catalog snippets in the docs and the skill references that tests compile — and the goldens re-bless. Tests: `types:` round-trips and a surplus key is refused; a text operand lowers to a cast; a nested JSON path operand lowers to a cast of the `->>` extraction; an untyped non-canonical operand under `/` is refused with its fix. Settles row 1 to row 3 and the fixture half of row 4. Scope: `src/bloomery/spec/catalog.py`, `src/bloomery/resolve/build.py`, `src/bloomery/resolve/recipes.py`, `src/bloomery/errors.py`, `tests/unit/test_spec/**`, `tests/unit/test_resolve/**`, `tests/unit/test_guardrails/**`, `tests/unit/test_errors.py`, `tests/fixtures/**`, `tests/golden/**`, `examples/**`, `fuzz/fixtures/**`, `tests/unit/test_docs_snippets.py`, `tests/execution/**`, `pages/docs/**`, `skills/bloomery-skills/references/**`, `tests/unit/test_skills.py`, `skills/coverage.toml`. Acceptance: `uv run pytest -m "not engine and not e2e and not chaos and not perf and not surrogate" -q`; `uv run mypy src`.
- **P2 — The reference and the skill say what `types:` is.** With every snippet already typed by phase 1, the catalog reference and spec-schema pages document `types:` and the refusal; the dialects page says a recipe's operands are typed; the skill's catalog and errors references follow; the changelog entry is breaking with the upgrade note. Settles the rest of row 4. Scope: `pages/docs/reference/**`, `pages/docs/concepts/**`, `skills/bloomery-skills/references/**`, `CHANGELOG.md`, `tests/unit/test_docs_floor.py`, `tests/unit/test_docs_snippets.py`, `tests/unit/test_skills.py`, `skills/coverage.toml`. Acceptance: `uv run pytest tests/unit -q -k "docs or skill"`. Waits on P1.

This spec was moved from torve's `S-0091` at commit 2356858e; its amendments and execution landings stay in git there.
