# Spec 0090 — Three places bloomery said one thing and did another

- **Status:** ✅ Complete
- **Scope:** design; change fix(None). Moved from torve's `S-0090`.
- **Related:** depends on Spec 0004, Spec 0023; informed by Spec 0089

---

## 1. Summary

The review of the bloomery-skills references (#261) checked every claim against the code and found three places where bloomery's own words and its behaviour disagree. The guardrails page says an `unknown` unit in `+` or `-` is refused, while the unit check refuses only two different declared units. The CLI's exit codes say `3` is a bug in bloomery, and `InvariantViolated` is documented as one, yet it exits `1`, a refusal. And the errors page says anything where the numbers could be wrong stays a refusal, while a catalog recipe that divides gets an `inexact_division` advisory because its division runs in floating point.

Each is resolved toward the stronger promise that can actually be kept. The unit rule the code applies is the workable one, so the page and Spec 0023 row 3 say what it is: an undeclared unit passes the unit check, and `unknown`, absent or declared, poisons through the tax-basis check beside a monetary operand, which today misses an explicit `tax_basis: unknown`. `InvariantViolated` exits `3` with the request to report it. And a recipe's division takes the same exactness marker as the `divide` transform, its dividend cast to decimal so integers still divide fractionally, so it is no longer worse than the transform, and the advisory is retired.

## 2. Motivation

Three findings of the #261 review round on 2026-10-05 (the skill's guardrails, errors and CLI references), confirmed against `guardrails/arithmetic.py`, `cli/__init__.py` and `evidence.py`. The owner asked on 2026-10-06 for them to be resolved with the proposed leans.

## 3. Current state

`guardrails/arithmetic.py::_check_units` returns early unless each operand declares exactly one unit and the two differ; `_check_tax` refuses an operand with no `tax_basis` beside a monetary one. `pages/docs/concepts/guardrails.md` says any additive arithmetic with an `unknown` unit is refused, as Spec 0023's design text does. `cli/__init__.py::main` catches `BloomeryError` before its internal-error branch, and `InvariantViolated` subclasses `BloomeryError` (Spec 0020 row 11), so it exits `1`. `resolve/build.py::_recipe_expr` parses a recipe's `expr:` and leaves every `/` a plain `Div`, which SQLGlot renders as floating-point division on PostgreSQL and Trino; `evidence.py::_inexact_divisions` reports each dividing recipe as `inexact_division`, and Spec 0004 row 16 names it as one of the two advisory codes.

## 4. Goals / Non-goals

**Goals**

- The guardrails page states the unit rule the code applies.
- A bug in bloomery exits `3` at the command line, whichever exception carries it.
- A recipe's division is the same division the `divide` transform makes, and no advisory stands where the errors page's rule says a refusal belongs.

**Non-goals**

- Refusing additive arithmetic on two tenant-native fields with no unit. Read literally, "unknown in any `+`/`-`" would refuse `qty + qty`; the tax-basis check already refuses what matters, an undeclared operand beside money.
- Exact decimal division on DuckDB. The engine has none, and Spec 0046 bounds its float with the narrowing cast, for the transform and now the recipe alike.
- Changing `InvariantViolated`'s place in the Python hierarchy.

## 5. Design

### 5.1 The-unit-rule-as-applied

The unit check refuses `+` or `-` only where each side declares exactly one unit and the two differ (`UnitMismatch`); an operand with no declared unit, or with several, passes it. `unknown` poisons additive arithmetic through the tax-basis check: an operand with a currency or undeclared unit whose `tax_basis` is absent or `unknown` is refused beside a monetary operand (`TaxBasisMismatch`), so a tenant-native column added to money is still refused. Today the check treats only an absent basis as unknown, and a catalog's explicit `tax_basis: unknown`, which the IR's `TaxBasis.UNKNOWN` documents as poisoning, passes; phase 3 closes that. Spec 0023 row 3 is amended to say so, and the guardrails page's "Unit coherence" section states the same rule.

### 5.2 A-bug-exits-three

`main` handles `InvariantViolated` as it handles any exception no handler claims: exit `3`, the traceback on stderr under the line asking for a report. The handler sits before the `BloomeryError` branch. The class stays a `BloomeryError` subclass, so a Python caller catching the base still catches it. The exit-code table and the errors reference say which exception exits `3`.

### 5.3 Recipe-division-is-the-transforms

`_recipe_expr` rewrites every `exp.Div` in a recipe's parsed `expr:` as the `divide` transform's marker (`DIVIDE_MARKER`), which render turns into a typed division PostgreSQL and Trino keep in exact decimal arithmetic. Unlike the transform, whose input is always a decimal, a recipe can divide integers, and a typed integer division truncates on both engines; so the dividend is cast to a decimal first, wide enough to keep at least the declared scale (and its own scale where its type is known), and the result is narrowed by the recipe's cast to the declared type as today. DuckDB keeps its float, bounded by that cast, as the transform's does. With the recipe no worse than the transform, `inexact_division` is retired: `AdvisoryCode` carries only `undeclared_audience`, and Spec 0004 row 16 is amended to say so. A dividing recipe's compiled SQL and fingerprint change (the ecom_basic goldens' `line_total / quantity` among them); its values on PostgreSQL and Trino become exact.

## 6. Tests

- `qty + qty` on two unitless fields compiles; `amount + fee` with `fee` tenant-native beside a monetary `amount` is refused `TaxBasisMismatch`, and so is `amount + adj` where `adj`'s canonical field declares `tax_basis: unknown`; two operands each declaring one, different unit are refused `UnitMismatch`.
- A CLI run that reaches an `InvariantViolated` exits `3` and prints the report line and a traceback on stderr; an ordinary refusal still exits `1`.
- A recipe `expr: "total / quantity"` compiles to a typed division of a decimal-cast dividend on PostgreSQL and Trino and to a narrowed division on DuckDB; with two integer inputs it keeps the fractional result on PostgreSQL and Trino; `evaluate()` reports no `inexact_division`, and `AdvisoryCode` has one member.

## 7. Docs

`pages/docs/concepts/guardrails.md` (unit coherence), `pages/docs/how-to/use-the-cli.md` (exit codes), `pages/docs/reference/errors.md` (`InvariantViolated`'s exit, the advisory table), and the CHANGELOG: a Fixed entry for the exit code, a Changed entry for exact recipe division with an upgrade note, and a Removed entry for the advisory code.

## 8. Risks

- A caller branching on `inexact_division` loses the code. It was an advisory, never raised, and the closed list is documented as reviewed; the CHANGELOG names the removal.
- A script that read exit `1` as "bloomery said no" now sees `3` for an invariant failure. That was the documented meaning all along, and an invariant failure is a bug to report either way.

## 9. Alternatives

- Refuse every additive operation with an undeclared unit, as the page says Rejected because it refuses arithmetic on tenant-native fields that makes no claim to check, and the tax-basis check already refuses an undeclared operand beside money
- Refuse a dividing recipe instead of making its division exact Rejected because the exact division the `divide` transform makes is already available to the lowering; refusing would break catalogs for a defect bloomery can remove

## 10. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** read literally, the page's rule refuses arithmetic on any two tenant-native fields; the code's rule refuses what the rule exists for. Cites Spec 0023 row 3.
- **Row 2.** the exit-code table defines `3` as bloomery's mistake, and `InvariantViolated` is documented as never an authored spec's fault. Cites Spec 0020 row 11.
- **Row 3.** the marker already gives the transform exact division; leaving the recipe without it kept a known inexactness behind an advisory. Cites Spec 0004 row 16.

## 11. Phasing

- **P1 — A bug in bloomery exits three.** `main` handles `InvariantViolated` before the `BloomeryError` branch, as an internal error: exit `3`, the traceback under the report line. A test reaches an `InvariantViolated` through the CLI and asserts exit `3` and the report line; a refusal still exits `1`. The exit-code table in use-the-cli and the errors reference say so, and the CHANGELOG gains a Fixed entry. Settles row 2. Scope: `src/bloomery/cli/__init__.py`, `tests/unit/test_cli.py`, `pages/docs/how-to/use-the-cli.md`, `pages/docs/reference/errors.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_cli.py tests/unit/test_docs_floor.py -q`.
- **P2 — A recipe divides as the transform does.** `_recipe_expr` rewrites each `exp.Div` in a recipe's parsed `expr:` as the `DIVIDE_MARKER` call the `divide` transform builds, its dividend cast to a decimal keeping at least the declared scale, so two integer inputs keep their fractional result on PostgreSQL and Trino; the goldens re-bless where a recipe divides (ecom_basic's `line_total / quantity`). `_inexact_divisions` and `AdvisoryCode.INEXACT_DIVISION` are removed with their tests, golden and docs-claims row; the errors reference's advisory table drops the row; the CHANGELOG gains a Changed entry (exact recipe division, with an upgrade note on the moved fingerprint) and a Removed entry (the advisory code). Settles row 3. Scope: `src/bloomery/resolve/build.py`, `src/bloomery/evidence.py`, `tests/unit/test_resolve/**`, `tests/unit/test_advisories.py`, `tests/unit/test_evidence.py`, `tests/unit/test_dialects/test_base.py`, `tests/unit/test_emit/test_currency_convert.py`, `tests/unit/test_semantic/test_denomination.py`, `tests/support/docs_claims.py`, `tests/support/ir_factory.py`, `tests/support/plan_ir.py`, `tests/golden/**`, `pages/docs/reference/errors.md`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_resolve tests/unit/test_advisories.py tests/unit/test_evidence.py tests/unit/test_dialects tests/unit/test_emit tests/unit/test_semantic tests/unit/test_docs_floor.py tests/golden -q`. Waits on P1.
- **P3 — The unit rule as applied, and an explicit unknown basis poisons.** `_check_tax` treats a declared `tax_basis: unknown` as it treats an absent one, so it is refused beside a monetary operand. The "Unit coherence" section of the guardrails page says the unit check refuses only where each side declares exactly one unit and the two differ, an undeclared unit passes it, and `unknown`, absent or declared, poisons through the tax-basis check beside money. Unit tests pin `qty + qty` on unitless fields compiling, `amount + fee` refused `TaxBasisMismatch`, and `amount + adj` with an explicit unknown basis refused; the CHANGELOG gains a Fixed entry. Settles row 1. Scope: `src/bloomery/guardrails/arithmetic.py`, `pages/docs/concepts/guardrails.md`, `tests/unit/test_guardrails/**`, `tests/golden/**`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_guardrails tests/unit/test_docs_floor.py tests/golden -q`. Waits on P2.

This spec was moved from torve's `S-0090` at commit 2356858e; its amendments and execution landings stay in git there.
