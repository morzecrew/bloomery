# Spec 0102 — SQL that SQLGlot cannot read back is refused where it enters

- **Status:** ✅ Complete — phase 1 built
- **Scope:** fix(parse). Authored SQL and registry step bodies that SQLGlot parses but writes back as text it cannot parse are refused at the door they enter by, with that door's existing error class. Touches `src/bloomery/spec/common.py`, `src/bloomery/resolve/steps.py`, `src/bloomery/resolve/build.py`, and the `parse_doors` seed corpus. No new error class, no contract change.
- **Related:** Spec 0008 (fuzzing the compile boundary), Spec 0088 row 3 (the depth cap, at the same doors), Spec 0093 (the last `parse_doors` finding). Issue #438.

---

## 1. Summary

SQLGlot parses `SUM(a) OVER (w) OVER (PARTITION BY b)` and writes it back as `SUM(a) OVER w OVER (PARTITION BY b)`, which it cannot parse. Bloomery holds every expression in the IR as that written text (`SqlExpr`, S-0020) and parses it again at emit, so the text passes every door and then crashes the compile with a raw `ParseError`. Each door now writes the parsed tree back and parses the result once, refusing the text when that fails.

## 2. Motivation

The scheduled fuzz run of 2026-12-07 filed #438 (run 47841510092, `parse_doors` under `PYTHONHASHSEED=random`): door 3, a Tier 2 step body, crashed in `ir/nodes.py::_parse_sql` under `emit/steps.py::_with_parameters`. The 136-byte input decodes to a body of the shape above. Reproduced on main at 45b5817f with SQLGlot 30.8.0, the pin, and on 30.40.0, the newest release.

The same text, measured at each door on main:

| Door | Outcome |
|---|---|
| A catalog template's `expr:` (`SqlText`) | crash, raw `ParseError` at emit |
| A metric's `expr:` (`SqlText`) | crash, raw `ParseError` at emit |
| A Tier 2 step body (`_parse_body`) | crash, raw `ParseError` at emit |
| A `sql_macro` body (`_macro_parts`) | crash, raw `ParseError` in IR build |
| A quality rule's `expr:` (`DepthCappedSql`) | compiles, and writes `SUM(1) OVER w OVER (PARTITION BY 1) > 0` into `models/silver/<entity>__reject.sql` |
| An unselected catalog recipe | compiles; nothing parses it again |

## 3. Current state

`spec/common.py::_parses_as_sql` parses an authored expression, refuses a `Block`, a tree deeper than `MAX_SQL_DEPTH` and a statement. `_within_sql_depth` applies only the depth cap and passes every other text on. `resolve/steps.py::_parse_body` and `resolve/build.py::_macro_parts` repeat the parse and depth checks for registry bodies, which never pass `SqlText` (Spec 0008 row 7). None of them looks at the text the IR will hold: `ir/lower.py::canon` writes it as `node.sql(pretty=False)`, and `ir/nodes.py::SqlExpr.ast` parses that text again.

## 4. Goals / Non-goals

**Goals**

- Text that SQLGlot cannot read back after writing it is refused at its door, naming the field or step, and never reaches `_parse_sql` or an artifact.
- The fuzz lane replays the #438 input on every run.

**Non-goals**

- Fixing SQLGlot. Reporting the round trip upstream is the owner's call.
- Refusing text that reads back as a *different* tree. That would change meaning silently rather than crash, and no input has shown it; see section 7.

## 5. Design

### 5.1 One predicate, four doors

`spec/common.py` gains `reads_back(tree) -> bool`: whether `parse_one(tree.sql())` succeeds, catching `SQLGLOT_PARSE_FAILURES`. `tree.sql()` is the text `canon` writes, since `pretty=False` is the default. Each door calls it on its parsed tree after every other refusal it makes, so a text it measures is never deep enough to recurse and a statement is still named as one:

- `_parses_as_sql` and `_within_sql_depth` call `_refuse_unreadable(parsed)`, which raises `ValueError` and so reaches the author as `SpecParseError`. Message, with the written text cut at 120 characters: `SQLGlot parses it but writes it back as <text>, which it cannot parse, and every later stage parses that text again. Fix: write the expression another way; a window over a named window, OVER (w) OVER (...), is one shape that does this`.
- `_parse_body` returns a `StepError` naming the step.
- `_macro_parts` raises a `StepError` naming the step.

`_within_sql_depth` keeps passing on a text that does not parse at all: only a text that parses and then fails to read back is refused there. That narrows Spec 0088 row 3 for a quality rule's `expr`, which was judged on depth alone: `WHILE*2`, written back as nothing, is refused at load now.

### 5.2 The seed

The CI artifact's 136 bytes join `fuzz/fuzz_parse_doors_seed_corpus/` as `window-over-a-named-window`, and the target's docstring names it beside `json-arrow-exponent`.

## 6. Tests

- A metric `expr:`, a catalog recipe `expr:` and a quality rule `expr:` holding `SUM(amount) OVER (w) OVER (PARTITION BY amount)` are refused at load with the message above (row 1).
- `SUM(amount) OVER (w)`, which SQLGlot writes as `OVER w` and reads back, still loads (row 1).
- A Tier 2 body and a `sql_macro` body of that shape are refused with a `StepError` naming the step (row 1).
- A quality rule's `expr` of `WHILE*2`, and a `sql_macro` body of `WHILE*2`, are refused, since both are written back as nothing (row 1).

The target's replay of `window-over-a-named-window` through `just fuzz-repro` is a step performed and logged, not a test (Spec 0008 row 9); it exits clean (p1#6).

## 7. Out of scope

- **A chain of macros.** `_lower_chain` measures the depth of the expression a chain composes (Spec 0088 row 3), but it gets no read-back check: a chain splices a value into a placeholder, and SQLGlot refuses a placeholder that carries `OVER` (`:v OVER (PARTITION BY x)` does not parse), so no composition reproduces the window shape. A reproduction would add the check there.
- **Tree equality.** Requiring `parse_one(tree.sql()) == tree` would also catch a text whose meaning moves on the round trip. It risks refusing text SQLGlot merely normalizes, and nothing has shown such a case.

## 8. Risks

- A SQLGlot release that fixes the round trip makes the check pass for this shape; the seed still replays to a compile or a refusal, never a crash.
- One extra parse per authored expression and per registry body, at load and IR build. These texts are short and few; no per-row cost.

## 9. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

## 10. Phasing

- **P1 — SQL that cannot be read back is refused at its door.** `reads_back` and the four call sites, the tests in section 6, the seed and its docstring line, and a Fixed entry in the changelog naming #438. Settles rows 1 and 2. Acceptance: `uv run pytest tests/unit/test_spec tests/unit/test_steps tests/unit/test_resolve -q`; `just quality -s`. The seed's replay is logged, not run as acceptance (Spec 0008 row 9).
