# Spec 0093 — A number SQLGlot cannot convert is a parse failure

- **Status:** ✅ Complete
- **Scope:** design; change fix(parse). Moved from torve's `S-0093`.
- **Related:** depends on Spec 0008, Spec 0088

---

## 1. Summary

SQLGlot raises a bare `ValueError`, not a `SqlglotError`, when a JSON arrow's path is a number it cannot turn into an integer: `x->1e5`, `x->>8e`. Every bloomery handler around a parse catches `SqlglotError` and `RecursionError`, so a registry step body or a `sql_macro` body carrying one crosses the compile boundary as a `ValueError` (#281), and an authored expression is refused at load with SQLGlot's internal text, `invalid literal for int() with base 10: '1e5'`, instead of bloomery's.

The handlers treat a `ValueError` raised by the parse as the parser's rejection, through one tuple defined beside `SqlText`, and the crash input joins the parse-door seeds.

## 2. Motivation

Filed by the scheduled fuzz run of 2026-10-12 as #281 (run 38242527815, `parse_doors` under `PYTHONHASHSEED=random`): door 3, a Tier 2 step body whose text holds `->8e`. Reproduced on SQLGlot 30.8.0, the pin, and on 30.22.0, the newest: the JSON-arrow path parser calls `int()` on the number token.

## 3. Current state

`resolve/steps.py::_parse_body` and both parses in `resolve/build.py::_macro_parts` catch `(SqlglotError, RecursionError)`. `spec/common.py::_parses_as_sql` catches the same pair around its two parses, and `_within_sql_depth` catches `RecursionError` to refuse and `SqlglotError` to pass the text on. A registry body never passes `SqlText` (Spec 0008 row 7), so at the three resolve sites the `ValueError` is uncaught; at load, pydantic turns the escaped `ValueError` into a validation error whose text is SQLGlot's.

## 4. Goals / Non-goals

**Goals**

- A step or macro body SQLGlot cannot parse is a refusal naming the step, whichever exception the parse raises.
- An authored expression that hits it is refused at load with bloomery's own "not parseable SQL" message.
- The fuzz lane replays the finding on every run.

**Non-goals**

- Fixing SQLGlot. An upstream report is the owner's call.
- Catching every class SQLGlot's internals could raise; only the one a reproduction shows.

## 5. Design

### 5.1 The-classes

`spec/common.py` names the classes once, `(SqlglotError, ValueError)`, beside `SqlText`. `_parses_as_sql`, `_parse_body` and both parses in `_macro_parts` catch them together with the `RecursionError` they already catch, so the refusal each one raises is unchanged and only its reach grows. `_within_sql_depth` keeps its two arms: `RecursionError` is refused as too deep, and the named classes pass the text on for the stage that refuses it.

### 5.2 The-seed

The seed is the CI artifact's 41 bytes, written from the base64 in row 2. It decodes to door 3, a Tier 2 step body holding `->8e`, so it reaches `_parse_body` and no other handler. Phase 2 scopes the seed file by name; the managed `AGENTS.md` the projection writes beside it is one more input to the fuzzer, which reads every file in the directory, and is harmless as one.

## 6. Tests

- A Tier 2 registry body `x->1e5` is refused with a `StepError` naming the step (row 1).
- A `sql_macro` registry body `x->>8e` is refused naming the step (row 1).
- An authored `expr: x->1e5` is refused at load with the "not parseable SQL" message and without SQLGlot's `int()` text (row 1).
- `_within_sql_depth` passes `x->1e5` on rather than refusing it (row 1).
- The target replays `json-arrow-exponent` to a refusal and exits clean, through `atheris` as `just fuzz-repro` runs it (row 2).

## 7. Docs

A Fixed entry in the changelog naming #281.

## 8. Risks

- A SQLGlot release that fixes the conversion changes nothing here: the `ValueError` arm is unreachable for this input and the seed still passes.
- A `ValueError` SQLGlot raises for a reason not yet seen is handled as its own errors are: refused where they are refused, and passed on by `_within_sql_depth`, which leaves an unparseable text for a later stage to refuse. That is the intent: the try holds only the parse, so nothing of bloomery's own can raise inside it.

## 9. Alternatives

- Catch `Exception` around each parse. Rejected because It would turn a `MemoryError`, or a SQLGlot regression on a body that used to parse, into a refusal that blames the author. Spec 0008 row 7 widened the catch only to the class a reproduction showed, and this does the same.
- Validate registry bodies with `SqlText` when the registry is built. Rejected because The registry is trusted input assembled in Python (Spec 0008 row 7), and `SqlText` has the same gap, so it would move the crash rather than close it.
- Hold SQLGlot below the release that introduced the conversion. Rejected because No release tried converts the path safely: 30.8.0 and 30.22.0 both raise.

## 10. Decisions

The decision rows are in [decisions.yaml](decisions.yaml).

Each row's rationale, as torve recorded it:

- **Row 1.** SQLGlot's JSON-arrow path parser calls `int()` on a number token, so `x->1e5` raises `ValueError` from inside `parse_one` on 30.8.0 and 30.22.0. Each try holds only the parse, so the wider catch cannot swallow bloomery's own errors, the argument Spec 0008 row 7 made for `RecursionError`. Cites Spec 0008 row 7.
- **Row 2.** The `band-*` seeds are kept for the same reason: an input a fix refuses is what catches the fix being undone (Spec 0088 row 3). Cites Spec 0088 row 3.

## 11. Phasing

- **P1 — A number SQLGlot cannot convert is refused at its door.** The classes row 1 names, defined once in `spec/common.py` and caught at the five handlers; a Fixed entry in the changelog naming #281. Tests: a Tier 2 body `x->1e5` and a `sql_macro` body `x->>8e` are refused naming the step; an authored `expr: x->1e5` is refused at load with the "not parseable SQL" message; `_within_sql_depth` passes it on. Settles row 1. Scope: `src/bloomery/spec/common.py`, `src/bloomery/resolve/steps.py`, `src/bloomery/resolve/build.py`, `tests/unit/test_spec/test_sql_text.py`, `tests/unit/test_spec/test_common.py`, `tests/unit/test_spec/test_steps.py`, `tests/unit/test_resolve/test_build.py`, `tests/unit/test_steps/**`, `CHANGELOG.md`. Acceptance: `uv run pytest tests/unit/test_spec tests/unit/test_steps tests/unit/test_resolve/test_build.py -q`; `uv run mypy src`.
- **P2 — The fuzz lane replays the finding.** The #281 input written to `fuzz/fuzz_parse_doors_seed_corpus/json-arrow-exponent` from the base64 row 2 gives, and a line in the target's docstring naming it beside the `band-*` seeds, with the `just fuzz-repro` command that replays it. Settles row 2. Scope: `fuzz/fuzz_parse_doors.py`, `fuzz/fuzz_parse_doors_seed_corpus/json-arrow-exponent`. Acceptance: `uv run --with 'atheris>=2.3' python fuzz/fuzz_parse_doors.py fuzz/fuzz_parse_doors_seed_corpus/json-arrow-exponent`. Waits on P1.

This spec was moved from torve's `S-0093` at commit 2356858e; its amendments and execution landings stay in git there.
