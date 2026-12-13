"""The parse-door target: authored SQL text at the doors `SqlText` does not
guard (S-0008, phase 1).

`src/bloomery/spec/common.py` parses the four authored `expr:` fields once, at
load, and that is a proof about one stack position and one string. It is not a
proof about the dozen `parse_one` calls downstream of it, for two reasons this
target exercises:

*Direct* — text that reaches a site without passing `_parses_as_sql` at all. A
step body comes from the registry, which is assembled in Python; a catalog
recipe the IR builder never selects is still walked by the sites that read
every recipe.

*Composed* — two individually valid fragments templated into one larger
expression which is then re-parsed. Validity is not closed under composition,
and no per-field validator can see that.

Run it through the lane rather than directly::

    just fuzz parse_doors 60

The two `band-*` seeds stay in the corpus as inputs the depth cap now refuses
(S-0088/D-3), each at its own door::

    just fuzz-repro parse_doors fuzz/fuzz_parse_doors_seed_corpus/band-recipe-expr
    just fuzz-repro parse_doors fuzz/fuzz_parse_doors_seed_corpus/band-step-body

Both nest 51 deep. That was measured as the window between what one site could
parse and what a site a few frames deeper could — sqlglot spends roughly 20
frames per nesting level — and it is why the cap sits at 32: the first seed is
refused at load, by `SqlText` in `src/bloomery/spec/common.py`, and the second
at compile, by `_parse_body` in `src/bloomery/resolve/steps.py`, so neither
reaches a re-parse site at all. They are kept because a cap raised back into that window is
what they would catch.

`json-arrow-exponent` is the #281 crash input (S-0093/D-2), kept beside them: a
Tier 2 step body whose JSON arrow carries a number SQLGlot's path parser calls
`int()` on, so it reaches `_parse_body` at door 3 and no other handler::

    just fuzz-repro parse_doors fuzz/fuzz_parse_doors_seed_corpus/json-arrow-exponent

It replays to a refusal — the parse raises `ValueError`, which every handler
around a parse treats as the parser's rejection — and it is kept so a narrowed
handler or a SQLGlot change that moves the failure is caught at its door.

`window-over-a-named-window` is the #438 crash input (S-0102/D-2): a Tier 2
step body holding `OVER (w) OVER (...)`, which SQLGlot parses and then writes
back as `OVER w OVER (...)`, text it cannot parse. The IR holds the written
text and emit parsed it again, so the compile crashed there::

    just fuzz-repro parse_doors fuzz/fuzz_parse_doors_seed_corpus/window-over-a-named-window

It replays to a refusal at `_parse_body`, which now parses the written text
before admitting a body.
"""

from __future__ import annotations

import json
import sys

import atheris

with atheris.instrument_imports():
    import _harness

    from bloomery.steps import StepManifest, StepRegistry

#: The literals the fixture set is anchored on. A target that silently stopped
#: substituting would fuzz nothing and stay green forever, which is the
#: dominant failure mode of a fuzzing setup — so a drifted fixture is an
#: immediate, loud failure rather than a quiet one.
RECIPE_EXPR = '{id: unselected, requires: [amount], expr: "amount / 1"}'
TEMPLATE_EXPR = 'expr: "amount"'
METRIC_EXPR = 'expr: "order_id"'

#: How two fragments are put together. The first is the direct shape; the rest
#: are the composed one, where each fragment may be valid and the whole not.
SHAPES = (
    "{a}",
    "{a} / {b}",
    "CASE WHEN {a} THEN {b} ELSE NULL END",
    "SUM({a}) OVER (PARTITION BY {b})",
    "CAST({a} AS {b})",
)

#: A Tier 2 step whose body is the fuzzed text. The wiring names no inputs, so
#: the body is the only thing under test at this door.
STEP_MANIFEST: dict[str, object] = {
    "ref": "scored",
    "version": 1,
    "kind": "sql_model",
    "determinism": "pure",
    "runtime_lock": "sha256:x",
    "outputs": {"out": {"grain": "g", "key": ["k"], "produces": {"k": {"type": "string"}}}},
}

STEP_WIRING = "steps_version: 1\nsteps:\n  - use: scored@1\n    outputs: {out: silver.scored}\n"


def _fragment(fdp: atheris.FuzzedDataProvider, size: int) -> str:
    return fdp.ConsumeUnicodeNoSurrogates(size)


def _expression(fdp: atheris.FuzzedDataProvider) -> str:
    shape = SHAPES[fdp.ConsumeIntInRange(0, len(SHAPES) - 1)]
    half = max(1, fdp.remaining_bytes() // 2)
    return shape.format(a=_fragment(fdp, half), b=_fragment(fdp, half))


def _scalar(text: str) -> str:
    """The expression as a YAML double-quoted scalar.

    JSON's string grammar is a subset of YAML's flow scalar grammar, so this
    keeps the *document* valid however hostile the expression is — which is the
    point: the target is about the SQL door, and a mutation that only breaks
    YAML never reaches one.
    """
    return json.dumps(text)


def one_input(data: bytes) -> None:
    fdp = atheris.FuzzedDataProvider(data)
    door = fdp.ConsumeIntInRange(0, 3)
    expression = _expression(fdp)

    sources = _harness.documents()
    catalog = _harness.catalog_text()
    steps = _harness.EMPTY_REGISTRY

    if door == 0:
        replacement = RECIPE_EXPR.replace('"amount / 1"', _scalar(expression))
        catalog = catalog.replace(RECIPE_EXPR, replacement)
    elif door == 1:
        catalog = catalog.replace(TEMPLATE_EXPR, f"expr: {_scalar(expression)}")
    elif door == 2:
        sources["metrics.yaml"] = sources["metrics.yaml"].replace(
            METRIC_EXPR, f"expr: {_scalar(expression)}"
        )
    else:
        sources["steps.yaml"] = STEP_WIRING
        steps = StepRegistry(
            {("scored", 1): StepManifest.model_validate(STEP_MANIFEST)},
            sql_bodies={("scored", 1): expression},
        )

    _harness.compile_or_refuse(sources, catalog, steps)


def _check_anchors() -> None:
    catalog = _harness.catalog_text()
    sources = _harness.documents()
    for anchor, text, where in (
        (RECIPE_EXPR, catalog, "catalog.yaml"),
        (TEMPLATE_EXPR, catalog, "catalog.yaml"),
        (METRIC_EXPR, sources["metrics.yaml"], "metrics.yaml"),
    ):
        if anchor not in text:
            msg = f"fuzz/fixtures/{where} no longer contains {anchor!r}: this target fuzzes nothing"
            raise SystemExit(msg)


if __name__ == "__main__":
    _check_anchors()
    atheris.Setup(sys.argv, one_input)
    atheris.Fuzz()
