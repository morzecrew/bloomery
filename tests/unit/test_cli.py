"""The command line (S-0037/bloomery-cli-six-commands, S-0037/D-4–S-0037/D-6, S-0037/D-9).

Three properties carry the section.

**Every command works on a real fixture.** Seven commands over the corpus, exit
code and output checked — the CLI is a shell, so the way it breaks is a wiring
mistake (a flag never read, a loader called with the wrong argument), and only
running it finds those.

**``--format json`` is not a second, lossier surface.** Each JSON command is
compared against the Python call it wraps, converted the same way. A CLI that
quietly drops a field is worse than one that has no JSON at all, because a
script built on it looks like it works.

**Exit codes distinguish a refusal from a usage error.** ``1`` means bloomery
read the spec and said no — a correct outcome a pipeline must not retry. ``2``
means the invocation was wrong. Collapsing them is the difference between a
build that stops and a build that loops.

``main`` is called as a function throughout, so the code is *read* rather than
asserted through a subprocess.
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import os
import shutil
import subprocess  # nosec B404 — a python subprocess, argv-only, no shell
import sys
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

import bloomery
from bloomery import (
    BackfillScope,
    Change,
    ChangeClass,
    LruManifestHydrator,
    MetricFlowPlanner,
    MetricRequest,
    Op,
    Plan,
    QueryPlan,
    ReplayScope,
    RowPolicy,
    SpecEvidence,
    SpecKind,
    Stage,
    Target,
    all_spec_schemas,
    build_project_ir,
    compile_project,
    evaluate,
    load_project,
    plan,
    project_fingerprint,
)
from bloomery.cli import EXIT_INTERNAL, EXIT_OK, EXIT_REFUSED, EXIT_USAGE, build_parser, main
from bloomery.semantic import (
    Aggregate,
    Proof,
    Provenance,
    Scan,
    SemanticFact,
    SemanticJudgement,
    SemanticPlan,
)
from bloomery.cli.io import CliIoError, read_spec_directory, write_files
from bloomery.cli import io, render
from bloomery.cli.render import (
    render_check,
    render_derivation,
    render_evidence,
    render_evidence_grades,
    render_plan,
)
from bloomery.cli.serialize import SpecEncoder
from bloomery.errors import BloomeryError, InvariantViolated
from bloomery.ir import ir_from_json, ir_json
from bloomery.naming import DefaultNaming
from support.compiling import COLLIDING_ID_SOURCES, fixture_sources, load_fixture


def as_json_value(value: object) -> object:
    """The value a ``--format json`` consumer receives, as Python data.

    Round-tripping through :class:`~bloomery.cli.serialize.SpecEncoder` is the
    point: the encoder is what the CLI dumps through, so a test comparing
    against it compares against what actually reaches stdout rather than
    against a second conversion written to agree with it.
    """
    return json.loads(json.dumps(value, cls=SpecEncoder, sort_keys=True))


def as_explain_json(query: QueryPlan) -> object:
    """What ``bloomery explain --format json`` writes for ``query``.

    The plan's own fields, plus the derivation beside them (S-0005): the
    proofs are the plan's, so a test comparing against this still compares
    against the Python call rather than against a hand-written expectation.
    """
    return as_json_value(query) | {
        "derivation": [as_json_value(proof.document()) for proof in query.semantic.proofs]
    }


if TYPE_CHECKING:
    from collections.abc import Sequence

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
ECOM = str(FIXTURES / "ecom_basic")
ROLE_PLAYING = str(FIXTURES / "role_playing_dates")
EVOLUTION_V1 = str(FIXTURES / "evolution_v1")


def run(
    capsys: pytest.CaptureFixture[str], *argv: str
) -> tuple[int, str, str]:
    code = main(argv)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _json(capsys: pytest.CaptureFixture[str], *argv: str) -> object:
    code, out, err = run(capsys, *argv)
    assert code == EXIT_OK, err
    return json.loads(out)


# ....................... #
# Every command, on a real fixture


@pytest.mark.parametrize(
    "argv",
    [
        ("resolve", ECOM),
        ("resolve", ECOM, "--format", "json"),
        ("check", ECOM),
        ("check", ECOM, "--format", "json"),
        ("fingerprint", ECOM),
        ("schema",),
        ("schema", "--kind", "metrics"),
        ("plan", str(FIXTURES / "evolution_v1"), str(FIXTURES / "evolution_v2")),
        (
            "timeline",
            str(FIXTURES / "evolution_v1"),
            str(FIXTURES / "evolution_v2"),
            "--node",
            "metric.gross_revenue",
        ),
        ("explain", ECOM, "--metrics", "gross_revenue", "--by", "ordered_month"),
    ],
    ids=lambda argv: "-".join(part for part in argv if not part.startswith("/")),
)
def test_a_command_succeeds_and_writes_something(
    capsys: pytest.CaptureFixture[str], argv: Sequence[str]
) -> None:
    code, out, err = run(capsys, *argv)
    assert code == EXIT_OK, err
    assert out.strip()


def test_compile_writes_the_artifacts_the_api_returns(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project, catalog = load_fixture("ecom_basic")
    expected = compile_project(project, target=Target.SQLMESH, dialect="duckdb", catalog=catalog)

    code, out, err = run(capsys, "compile", ECOM, "--out", str(tmp_path))
    assert code == EXIT_OK, err
    assert len(out.splitlines()) == len(expected)
    for artifact in expected:
        assert (tmp_path / artifact.path).read_text(encoding="utf-8") == artifact.content


def test_compile_without_out_emits_the_artifacts_as_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, catalog = load_fixture("ecom_basic")
    expected = compile_project(project, target=Target.SQLMESH, dialect="duckdb", catalog=catalog)
    payload = _json(capsys, "compile", ECOM)
    assert payload == [as_json_value(artifact) for artifact in expected]
    # Content included: `--out` writes files, so `--format json` has to hand
    # over the same bytes or it is a manifest of files nobody received.
    assert all(entry["content"] for entry in payload)  # type: ignore[index, union-attr]


def test_schema_out_writes_one_file_per_kind(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, _out, err = run(capsys, "schema", "--out", str(tmp_path))
    assert code == EXIT_OK, err
    written = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in tmp_path.glob("*.json")}
    assert written == {kind.value: schema for kind, schema in all_spec_schemas().items()}


# ....................... #
# D4 — the JSON is the same value the Python API returns


def test_resolve_json_matches_the_python_call(capsys: pytest.CaptureFixture[str]) -> None:
    project, catalog = load_fixture("ecom_basic")
    assert _json(capsys, "resolve", ECOM, "--format", "json") == as_json_value(
        evaluate(project, catalog=catalog)
    )


def test_plan_json_matches_the_python_call(capsys: pytest.CaptureFixture[str]) -> None:
    old_project, old_catalog = load_fixture("evolution_v1")
    new_project, new_catalog = load_fixture("evolution_v2")
    expected = plan(
        build_project_ir(old_project, catalog=old_catalog),
        build_project_ir(new_project, catalog=new_catalog),
    )
    payload = _json(
        capsys,
        "plan",
        str(FIXTURES / "evolution_v1"),
        str(FIXTURES / "evolution_v2"),
        "--format",
        "json",
    )
    assert payload == as_json_value(expected)


def test_explain_json_matches_the_python_call(capsys: pytest.CaptureFixture[str]) -> None:
    project, catalog = load_fixture("ecom_basic")
    naming = DefaultNaming()
    planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming)
    expected = planner.plan(
        build_project_ir(project, catalog=catalog),
        MetricRequest(metrics=("gross_revenue",), dimensions=("ordered_month",), limit=5),
        dialect="duckdb",
    )
    payload = _json(
        capsys,
        "explain",
        ECOM,
        "--metrics",
        "gross_revenue",
        "--by",
        "ordered_month",
        "--limit",
        "5",
        "--format",
        "json",
    )
    assert payload == as_explain_json(expected)



@pytest.mark.parametrize(
    ("spelling", "built_by"),
    [("2024-06-01", Target.SQLMESH), ("2024-06-01T02:00:00+02:00", Target.DBT)],
)
def test_explain_valid_at_matches_the_python_call(
    capsys: pytest.CaptureFixture[str], spelling: str, built_by: Target
) -> None:
    """``--valid-at`` and ``--built-by`` are the request field and the planner
    parameter, spelled on the command line (S-0100/D-15): the JSON is the
    Python call's, the instant normalized to UTC either way."""

    project, catalog = load_fixture("scd2_as_of")
    naming = DefaultNaming()
    planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming, built_by=built_by)
    expected = planner.plan(
        build_project_ir(project, catalog=catalog),
        MetricRequest(
            metrics=("revenue",),
            dimensions=("customer_segment",),
            valid_at=datetime.date(2024, 6, 1),
        ),
        dialect="duckdb",
    )
    payload = _json(
        capsys,
        "explain",
        str(FIXTURES / "scd2_as_of"),
        "--metrics",
        "revenue",
        "--by",
        "customer_segment",
        "--valid-at",
        spelling,
        "--built-by",
        built_by.value,
        "--format",
        "json",
    )
    assert payload == as_explain_json(expected)


def test_explain_valid_at_without_built_by_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The planner's own refusal names `MetricFlowPlanner(..., built_by=...)`,
    which a command-line reader cannot act on; the flag pairing is checked
    with the other flags, before the spec is loaded."""
    code, _out, err = run(
        capsys,
        "explain",
        str(FIXTURES / "scd2_as_of"),
        "--metrics",
        "revenue",
        "--by",
        "customer_segment",
        "--valid-at",
        "2024-06-01",
    )
    assert code == EXIT_USAGE
    assert "--valid-at needs --built-by" in err


def test_an_ignored_valid_at_is_warned_on_stderr_in_text_output(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = run(
        capsys,
        "explain",
        str(FIXTURES / "scd2_as_of"),
        "--metrics",
        "revenue",
        "--valid-at",
        "2024-06-01",
        "--built-by",
        "sqlmesh",
    )
    assert code == EXIT_OK
    assert "warning:" not in out
    assert "bloomery: warning: valid_at 2024-06-01T00:00:00 reads no scd: type2" in err


def test_a_bad_built_by_is_reported_before_a_bad_request(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, _out, err = run(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--limit", "0", "--built-by", "cube"
    )
    assert code == EXIT_USAGE
    assert "--built-by 'cube'" in err


FANOUT = str(FIXTURES / "fanout_trap")


# ....................... #
# S-0039/D-8 — `resolve` reports reachability *and* refusals


def test_a_refused_spec_still_reports_what_was_reachable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The whole of the re-point, as output.

    Before this, a spec that refused anywhere printed nothing at all — the
    refusal propagated and `main` printed one message. A spec mid-draft is
    exactly when an author wants both halves, and the reachability was computed
    two stages before the refusal either way.
    """
    code, out, _err = run(capsys, "resolve", FANOUT)
    assert code == EXIT_REFUSED
    assert out.startswith("Stage: guardrails")
    assert "landed_revenue" in out  # reachable, computed before the refusal
    assert "marts: marts.order_items.measures.shipping_cost" in out  # and the refusal


def test_a_refused_spec_exits_one_rather_than_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Reporting a refusal instead of raising it must not turn it into success:
    a pipeline branches on the code, and the spec is still refused."""
    assert run(capsys, "resolve", FANOUT)[0] == EXIT_REFUSED
    assert run(capsys, "resolve", ECOM)[0] == EXIT_OK


def test_a_refused_spec_serializes_its_refusals_with_source_paths(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--format json` on the specs the command exists for.

    A refusal is not a dataclass, so the structural converter has to know what
    one looks like or this fails on exactly those specs. Each arrives with its
    own `source_path` rather than as one aggregate message to re-parse.
    """
    code, out, err = run(capsys, "resolve", FANOUT, "--format", "json")
    assert code == EXIT_REFUSED, err
    payload = json.loads(out)
    assert payload["stage_reached"] == "guardrails"
    assert payload["fingerprint"] is None
    refusals = payload["refusals"]
    assert len(refusals) > 1
    assert all(refusal["source_path"] and refusal["type"] for refusal in refusals)


def test_a_structured_fix_suggestion_reaches_json(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S-0037's suggestions are values on the error. The converter reads them
    off `vars()` rather than from a per-class list, so one added to a sixth
    error arrives in the same commit that adds it."""
    code, out, _err = run(capsys, "resolve", FANOUT, "--format", "json")
    assert code == EXIT_REFUSED
    violations = [r for r in json.loads(out)["refusals"] if r["type"] == "GrainViolation"]
    assert violations
    assert violations[0]["offending_measures"] == [{"grain": "order", "measure": "shipping_cost"}]


def test_a_step_wiring_project_reports_the_unwired_step(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The one project shape whose answer changed.

    The CLI offers no `--steps` — a `StepRegistry` is a caller-assembled
    compile input — and `resolve()` never looked at steps, so this printed
    reachability as though the wiring were not there. `compile` on the same
    project already refused; now the two agree.
    """
    code, out, _err = run(capsys, "resolve", str(FIXTURES / "step_resolution"))
    assert code == EXIT_REFUSED
    assert "Stage: lower" in out
    assert "UnknownStep" in out
    assert "steps: steps.resolve_customers@3" in out


def test_resolve_json_carries_fields_the_table_does_not_print(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The concrete meaning of "not a lossier surface": the entity list and the
    marts\' measures and dimensions are on the returned value and off the
    table, and a script should not have to drop to Python for them."""
    payload = _json(capsys, "resolve", ECOM, "--format", "json")
    assert isinstance(payload, dict)
    assert payload["entities"]
    marts = payload["marts"]
    assert isinstance(marts, list)
    assert all(mart["measures"] and mart["dimensions"] for mart in marts)


def test_resolve_prints_the_open_decisions_with_their_recipe_ids(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S-0047/D-7, settled in ``logs/T-0007.md`` D-033.

    The table prints the canonical, its gap, where the edit goes and the ids the
    catalog offers — and never a recipe's alias slots, which are bound against
    source paths a reader has not got in front of them. Those are in the JSON,
    which is what keeps the table a summary rather than a second, poorer API.
    """
    code, out, err = run(capsys, "resolve", ECOM)
    assert code == EXIT_OK, err
    assert "Open decisions (1)" in out
    row = next(line for line in out.splitlines() if line.strip().startswith("cogs"))
    assert row.split() == ["cogs", "unlinked", "order_item", "direct", "blocks:", "margin"]
    payload = _json(capsys, "resolve", ECOM, "--format", "json")
    assert isinstance(payload, dict)
    decisions = payload["unresolved"]
    assert isinstance(decisions, list)
    assert decisions[0]["options"][0]["requires"] == ["cogs"], (
        "the alias slots are the half the table withholds; JSON must carry them"
    )
    assert payload["provenance"], "the loop's memory is on the value and in the JSON"


def test_a_logical_type_serializes_as_the_string_a_spec_writes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``StringType()`` has no fields, so a structural dump renders it ``{}``
    and loses the type. The canonical spelling is what goes out — and it is
    what ``parse_type`` reads back."""
    payload = _json(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--format", "json"
    )
    assert isinstance(payload, dict)
    types = {column["type"] for column in payload["columns"]}  # type: ignore[index, union-attr]
    assert types
    assert all(isinstance(rendered, str) and rendered for rendered in types)
    assert "{}" not in types


# ....................... #
# Exit codes (D4): refusal is 1, usage is 2, and they are not the same


def test_a_spec_refusal_exits_one_with_its_source_path(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "entity_model.yaml").write_text(
        "spec_version: 1\nentities:\n  e:\n    grain: g\n    key: [k]\n"
        "    fields:\n      k: {type: nonsense}\n", encoding="utf-8"
    )
    code, _out, err = run(capsys, "resolve", str(tmp_path))
    assert code == EXIT_REFUSED
    # A single error carries its path as an attribute, not in the message
    # (S-0019/D-6 renders paths only in the batched aggregate), so the CLI
    # prepends it — without that the reader gets a sentence with no file.
    assert err.startswith("entity_model: entities.e.fields.k.type:")


def test_a_planner_refusal_exits_one(capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run(
        capsys,
        "explain",
        str(FIXTURES / "multi_mart_refusal"),
        "--metrics",
        "shipping_cost,line_discount",
        "--by",
        "order_id",
    )
    assert code == EXIT_REFUSED
    # Grouped by a name both marts carry and neither means the same thing by.
    # Ungrouped, the same two metrics are now answered by joining the two
    # branch totals (S-0055/phasing (P-1)), so the request that exercises a *planner*
    # refusal here is the one with nothing proven to join on.
    assert "do not mean the same column" in err


def test_a_missing_directory_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run(capsys, "resolve", "/no/such/directory")
    assert code == EXIT_USAGE
    assert "not a directory" in err


def test_a_path_the_os_refuses_to_stat_exits_two(capsys: pytest.CaptureFixture[str]) -> None:
    """Found by the `cli` fuzz target: a 109-byte segment of non-UTF-8 bytes
    made `is_dir` raise ENAMETOOLONG out of the command body, which is an
    internal error to the CLI. It is a usage error like any other non-directory."""
    code, _out, err = run(capsys, "resolve", "x" * 300)
    assert code == EXIT_USAGE
    assert "not a directory" in err


def test_a_directory_with_no_specs_exits_two(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    code, _out, err = run(capsys, "resolve", str(tmp_path))
    assert code == EXIT_USAGE
    assert "no .yaml/.yml files" in err


@pytest.mark.parametrize(
    ("flag", "value", "expected"),
    [
        ("--where", "{not json", "not valid JSON"),
        ("--where", "[1, 2]", "takes a JSON object"),
        ("--grain", "fortnight", "--grain 'fortnight' is not one of"),
        ("--valid-at", "June 2024", "--valid-at 'June 2024' is not an ISO 8601"),
        ("--built-by", "cube", "--built-by 'cube' is not one of: sqlmesh, dbt"),
    ],
)
def test_a_malformed_flag_value_is_a_usage_error_not_a_traceback(
    capsys: pytest.CaptureFixture[str], flag: str, value: str, expected: str
) -> None:
    """``json.loads`` and ``TimeGrain()`` raise ``ValueError``, which nothing in
    ``main`` catches — so a mistyped quote would exit on a traceback and a
    script branching on the code would see neither ``1`` nor ``2``."""
    code, _out, err = run(capsys, "explain", ECOM, "--metrics", "gross_revenue", flag, value)
    assert code == EXIT_USAGE
    assert expected in err


def test_a_bad_flag_is_reported_before_a_bad_spec(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Both are wrong; the invocation is the one the reader has to fix first —
    a refusal about a spec they cannot reach yet is not the next step. It is
    also the cheap check, and loading is the slow one."""
    (tmp_path / "entity_model.yaml").write_text("spec_version: 1\nentities: {}\nbogus: 1\n", encoding="utf-8")
    code, _out, err = run(
        capsys, "explain", str(tmp_path), "--metrics", "m", "--grain", "fortnight"
    )
    assert code == EXIT_USAGE
    assert "--grain" in err


def test_a_refused_filter_construct_stays_a_refusal(capsys: pytest.CaptureFixture[str]) -> None:
    """The other side of the line above. A *well-formed* document naming a
    construct the vocabulary reviewed and declined (S-0032) is a refusal, not
    a typo — so it exits `1` and carries the reason."""
    code, _out, err = run(
        capsys,
        "explain",
        ECOM,
        "--metrics",
        "gross_revenue",
        "--where",
        '{"ordered_month": {"$regex": "x"}}',
    )
    assert code == EXIT_REFUSED
    assert "use like/ilike" in err


@pytest.mark.parametrize(
    "argv",
    [
        ("explain", ECOM, "--metrics", "gross_revenue", "--limit", "notanint"),
        ("compile", ECOM, "--nonsuch-flag"),
        ("nonsuch-command",),
    ],
    ids=["bad-int", "unknown-flag", "unknown-command"],
)
def test_a_parser_level_usage_error_is_returned_not_raised(
    capsys: pytest.CaptureFixture[str], argv: tuple[str, ...]
) -> None:
    """``main``'s docstring invites calling it as a function and reading the
    code. ``argparse.parse_args`` writes its message and *raises* ``SystemExit``,
    so these three escaped instead of coming back as ``2`` — the shell saw the
    right code, a programmatic caller saw an exception."""
    code, _out, _err = run(capsys, *argv)
    assert code == EXIT_USAGE


def test_help_returns_zero_rather_than_raising(capsys: pytest.CaptureFixture[str]) -> None:
    """The other ``SystemExit`` argparse raises. Passing the code through
    rather than flattening every parser exit to ``2`` is what keeps this ``0``."""
    code, out, _err = run(capsys, "--help")
    assert code == EXIT_OK
    assert "compile" in out


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (("compile", ECOM, "--target", "sqlmehs"), "unknown target"),
        (("compile", ECOM, "--dialect", "ducdkb"), "unknown dialect"),
        (
            ("explain", ECOM, "--metrics", "gross_revenue", "--dialect", "ducdkb"),
            "unknown dialect",
        ),
    ],
    ids=["target", "compile-dialect", "explain-dialect"],
)
def test_a_mistyped_target_or_dialect_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], argv: tuple[str, ...], expected: str
) -> None:
    """Both resolve through the library and raised `EmitError`, so a typo came
    back as `1` — "bloomery read your spec and said no" — for a spec it never
    opened. `--grain` and `--policy` already get this treatment; these two were
    the inconsistency."""
    code, _out, err = run(capsys, *argv)
    assert code == EXIT_USAGE
    assert expected in err


def test_a_known_target_is_not_caught_by_the_name_check(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The nearest non-trigger. A check that refused everything would pass every
    assertion above."""
    code, _out, err = run(capsys, "compile", ECOM, "--target", "cube", "--out", str(tmp_path))
    assert code == EXIT_OK, err


def test_the_metricflow_target_writes_its_manifest(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The gap S-0059/metricflow-as-a-fourth-core-target closes, at the surface it was missing from: the
    manifest was public, cached and golden-tested, and no CLI invocation could
    put it on disk."""
    code, _out, err = run(
        capsys, "compile", ECOM, "--target", "metricflow", "--out", str(tmp_path)
    )
    assert code == EXIT_OK, err
    assert (tmp_path / "semantic_manifest.json").is_file()


def test_the_two_failure_codes_are_distinct() -> None:
    """Stated as a property, because the whole point of the split is that a
    script can branch on it."""
    assert EXIT_OK != EXIT_REFUSED != EXIT_USAGE
    assert EXIT_REFUSED != EXIT_USAGE


# ....................... #
# --policy (S-0037 (§10) question 2)


def test_policy_reaches_the_plan(capsys: pytest.CaptureFixture[str]) -> None:
    project, catalog = load_fixture("ecom_basic")
    naming = DefaultNaming()
    planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming)
    expected = planner.plan(
        build_project_ir(project, catalog=catalog),
        MetricRequest(metrics=("gross_revenue",)),
        dialect="duckdb",
        policy=RowPolicy(dimension="order_customer_id", op=Op.EQ, value="c1"),
    )
    payload = _json(
        capsys,
        "explain",
        ECOM,
        "--metrics",
        "gross_revenue",
        "--policy",
        "order_customer_id eq c1",
        "--format",
        "json",
    )
    assert payload == as_explain_json(expected)
    assert isinstance(payload, dict)
    assert payload["explanation"]["policy_applied"] is True  # type: ignore[index, call-overload]


@pytest.mark.parametrize("spelling", ["bad", "a eq", "a nonsense_op b"])
def test_a_malformed_policy_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], spelling: str
) -> None:
    code, _out, err = run(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--policy", spelling
    )
    assert code == EXIT_USAGE
    assert "--policy" in err


def test_a_multi_value_policy_splits_on_commas(capsys: pytest.CaptureFixture[str]) -> None:
    payload = _json(
        capsys,
        "explain",
        ECOM,
        "--metrics",
        "gross_revenue",
        "--policy",
        "order_customer_id in c1,c2",
        "--format",
        "json",
    )
    assert isinstance(payload, dict)
    assert "c1" in str(payload["sql"]) and "c2" in str(payload["sql"])


# ....................... #
# The catalog convention (§5.2's `--catalog`)


def test_a_catalog_yaml_in_the_directory_is_loaded_and_excluded() -> None:
    sources, catalog = read_spec_directory(str(FIXTURES / "ecom_basic"))
    assert catalog is not None
    assert "catalog" not in sources
    assert "catalog_version" in catalog


def test_an_explicit_catalog_overrides_the_convention(tmp_path: Path) -> None:
    """Pointing several projects at one shared catalog is the case that needs
    the flag; the convention alone cannot express it."""
    shared = tmp_path / "shared.yaml"
    shared.write_text(
        (FIXTURES / "ecom_basic" / "catalog.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )
    sources, catalog = read_spec_directory(str(FIXTURES / "ecom_basic"), catalog=str(shared))
    assert catalog == shared.read_text(encoding="utf-8")
    # The directory's own catalog.yaml is now an ordinary document, and
    # load_project refuses it by name with a message that says so — a loud
    # failure rather than two catalogs silently disagreeing.
    assert "catalog" in sources


def test_a_project_without_a_catalog_loads(capsys: pytest.CaptureFixture[str]) -> None:
    sources, catalog = read_spec_directory(str(FIXTURES / "minimal"))
    assert catalog is None
    assert sources
    code, _out, err = run(capsys, "fingerprint", str(FIXTURES / "minimal"))
    assert code == EXIT_OK, err


def test_a_missing_explicit_catalog_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, _out, err = run(capsys, "resolve", ECOM, "--catalog", "/no/such/catalog.yaml")
    assert code == EXIT_USAGE
    assert "not a file" in err


def test_a_catalog_path_the_os_refuses_to_stat_exits_two(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The 2026-09-21 `cli` fuzz crash, at the `--catalog` door: a name the OS
    refuses to stat is a usage error, as it is for a specs path."""
    code, _out, err = run(capsys, "resolve", ECOM, "--catalog", "x" * 300)
    assert code == EXIT_USAGE
    assert "not a file" in err


# ....................... #
# The renderer and the serializer, on the branches the corpus does not reach


def test_an_empty_plan_says_so_rather_than_printing_a_header() -> None:
    """`plan(ir, ir)` is the empty plan (S-0024/D-2). A table with a zero count
    and no rows would read as "something happened and I lost it"."""
    empty = Plan(changes=(), backfill_scope=BackfillScope(entities=(), restates_history=False), downstream_impact=())
    assert render_plan(empty) == "No changes."


def test_the_plan_table_carries_replay_and_downstream_sections() -> None:
    """Three sections nothing in the fixture corpus produces together. Each is
    conditional, so each is a branch that can silently stop rendering."""
    rendered = render_plan(
        Plan(
            changes=(
                Change(
                    entity="order",
                    subject="quality:total_positive",
                    change_class=ChangeClass.RESTATING,
                    detail="rule relaxed",
                ),
            ),
            backfill_scope=BackfillScope(entities=("order",), restates_history=True),
            downstream_impact=("gross_revenue",),
            replay_scope=ReplayScope(entities=("order",)),
            affected_exposures=("weekly_revenue_review",),
        )
    )
    assert "1 breaking" not in rendered
    assert "Quarantine replay scope" in rendered
    assert "Downstream metrics" in rendered
    assert "gross_revenue" in rendered
    # Last section, because it is the one a reader acts on: everything above
    # says what changed, and this says who to tell (S-0063/plan).
    assert "Affected exposures" in rendered
    assert rendered.index("Affected exposures") > rendered.index("Downstream metrics")
    assert "weekly_revenue_review" in rendered
    # Padded to the widest cell per column, and never with trailing whitespace:
    # invisible in a terminal, very visible in a diff of captured output.
    assert not any(line != line.rstrip() for line in rendered.splitlines())


def test_an_empty_evaluation_renders_the_stage_and_both_headers() -> None:
    """A project with nothing reachable is a legitimate state — a catalog-free
    bring-up — and the zero counts are the answer, not an empty page.

    The stage leads, which is the point: at ``COMPLETE`` these zeros mean
    "nothing unreachable", and at any other stage they mean "never computed"
    (S-0039/D-5). The same three lines without the first would be ambiguous.
    """
    rendered = render_evidence(SpecEvidence(stage_reached=Stage.COMPLETE))
    assert rendered.splitlines() == [
        "Stage: complete",
        "",
        "Reachable (0)",
        "",
        "Unreachable (0)",
    ]


def test_an_errors_own_attribute_cannot_redefine_the_type_discriminator() -> None:
    """`type` names the error class and `message` is `str(exc)` — that is the
    contract a consumer branches on.

    Attributes are read off `vars()`, so an error carrying its own `type` used
    to overwrite the class name and every `payload["type"] == "GrainViolation"`
    silently stopped matching. No error in this package assigns one, but the
    hierarchy is public and extensible, and nothing downstream can detect a
    corrupted discriminator. The reserved keys are written last now, so they
    win; the shadowed attribute is what is lost, which is the smaller harm.
    """

    class VendorError(BloomeryError):
        def __init__(self, message: str) -> None:
            super().__init__(message, source_path="specs/x.yaml")
            self.type = "vendor-code-42"
            self.message = "not the message"

    payload = as_json_value(VendorError("boom"))
    assert isinstance(payload, dict)
    assert payload["type"] == "VendorError"
    assert payload["message"] == "boom"
    assert payload["source_path"] == "specs/x.yaml"


def test_a_decimal_serializes_as_a_string_never_a_float() -> None:
    """The core invariant, at the one seam that could break it (S-0020/D-5).

    `json.dumps` would turn a float into a lossy decimal literal, and a caller
    reading a tolerance or a measure back as `0.1 + 0.2` is the whole reason
    floats are banned from the package.
    """
    assert as_json_value(Decimal("0.01")) == "0.01"
    assert as_json_value((Decimal("1.10"),)) == ["1.10"]
    assert json.dumps(Decimal("0.01"), cls=SpecEncoder) == '"0.01"'


def test_every_public_enum_is_a_strenum() -> None:
    """What lets :class:`SpecEncoder` carry no enum branch at all.

    ``json`` serializes a ``StrEnum`` as its own string without consulting
    ``default`` — in a value position and as a mapping key — so the branch a
    hand-rolled walker needed is unreachable here. That holds only while every
    enum the API can return is a ``StrEnum``. This walks the package and fails
    if one is not, which turns "add a plain ``Enum``" from a ``TypeError`` at
    the command line into a failing test that says what to do about it.
    """
    import enum
    import importlib
    import pkgutil

    import bloomery

    plain: list[str] = []
    for info in pkgutil.walk_packages(bloomery.__path__, "bloomery."):
        module = importlib.import_module(info.name)
        for name, value in vars(module).items():
            if (
                isinstance(value, type)
                and issubclass(value, enum.Enum)
                and value.__module__ == info.name
                and not issubclass(value, str)
            ):
                plain.append(f"{info.name}.{name}")
    assert plain == [], (
        f"not a StrEnum: {plain}. Either make it one, or restore the enum branch in "
        "bloomery.cli.serialize.SpecEncoder.default — as written the encoder would let "
        "`--format json` raise TypeError on any value carrying it."
    )


def test_an_unserializable_value_is_refused_not_silently_dropped() -> None:
    """The terminal branch: a type the encoder does not know raises, loudly.

    `SpecEncoder` deliberately has no catch-all that stringifies whatever it was
    handed. A `--format json` consumer parsing a field that had silently become
    `"<object at 0x…>"` is worse off than one whose command failed.
    """
    with pytest.raises(TypeError):
        json.dumps(object(), cls=SpecEncoder)


def test_a_mapping_serializes_with_string_keys() -> None:
    """JSON objects are keyed by strings; a returned mapping keyed by an enum
    would otherwise reach `json.dumps` and fail there instead of here."""
    assert as_json_value({SpecKind.METRICS: (1, 2)}) == {"metrics": [1, 2]}


# ....................... #
# io.py's own edges


def test_a_non_utf8_document_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`Path.read_text` raises `UnicodeDecodeError`, which `main` does not
    catch — so a latin-1 spec printed a traceback."""
    (tmp_path / "entity_model.yaml").write_bytes("spec_version: 1  # caf\xe9\n".encode("latin-1"))
    code, _out, err = run(capsys, "resolve", str(tmp_path))
    assert code == EXIT_USAGE
    assert "not UTF-8 text" in err


def test_an_unreadable_document_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The other half: `is_file()` says it is a file, and the read still fails.
    Skipped when the suite runs as root, for whom the mode bits do nothing."""
    if sys.platform == "win32" or os.geteuid() == 0:  # pragma: no cover — CI runs unprivileged
        pytest.skip("root, and Windows, ignore the permission bits this test sets")
    document = tmp_path / "entity_model.yaml"
    document.write_text("spec_version: 1\nentities: {}\n", encoding="utf-8")
    document.chmod(0o000)
    try:
        code, _out, err = run(capsys, "resolve", str(tmp_path))
    finally:
        document.chmod(0o644)
    assert code == EXIT_USAGE
    assert "entity_model.yaml" in err


def test_an_unwritable_output_directory_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`write_files` creates parents and writes; both can fail on a read-only
    destination, and neither failure was named."""
    if sys.platform == "win32" or os.geteuid() == 0:  # pragma: no cover — CI runs unprivileged
        pytest.skip("root, and Windows, ignore the permission bits this test sets")
    out = tmp_path / "out"
    out.mkdir(mode=0o500)
    try:
        code, _stdout, err = run(capsys, "compile", ECOM, "--out", str(out))
    finally:
        out.chmod(0o755)
    assert code == EXIT_USAGE
    assert str(out) in err


def test_write_files_creates_nested_parents(tmp_path: Path) -> None:
    written = write_files(str(tmp_path), {"models/gold/orders.sql": "SELECT 1\n"})
    assert (tmp_path / "models" / "gold" / "orders.sql").read_text(encoding="utf-8") == "SELECT 1\n"
    assert written == [str(tmp_path / "models" / "gold" / "orders.sql")]


def test_write_files_refuses_a_path_that_escapes_the_output_directory(tmp_path: Path) -> None:
    """Artifact paths come from the emitters, so this cannot fire today —
    which is exactly the condition under which the check gets left out and
    then matters."""
    with pytest.raises(CliIoError, match="escapes"):
        write_files(str(tmp_path / "out"), {"../escaped.sql": "SELECT 1\n"})


def test_an_unlistable_directory_is_a_usage_error(tmp_path: Path) -> None:
    """`is_dir()` says the path is a directory, not that it can be listed."""
    if sys.platform == "win32" or os.geteuid() == 0:  # pragma: no cover — CI runs unprivileged
        pytest.skip("root, and Windows, ignore the permission bits this test sets")
    directory = tmp_path / "specs"
    directory.mkdir(parents=True)
    (directory / "entity_model.yaml").write_text("spec_version: 1\n", encoding="utf-8")
    directory.chmod(0o000)
    try:
        with pytest.raises(CliIoError):
            read_spec_directory(str(directory))
    finally:
        directory.chmod(0o755)


def test_an_explicit_catalog_inside_the_directory_is_not_also_a_document(
    tmp_path: Path,
) -> None:
    """`--catalog` pointing at a file in the scanned directory: it has to come
    back as the catalog *and* leave the project, or `load_project` would refuse
    the document it was just handed separately."""
    (tmp_path / "entity_model.yaml").write_text("spec_version: 1\n", encoding="utf-8")
    (tmp_path / "shared.yaml").write_text("catalog_version: 1\n", encoding="utf-8")
    sources, catalog = read_spec_directory(str(tmp_path), catalog=str(tmp_path / "shared.yaml"))
    assert catalog == "catalog_version: 1\n"
    assert set(sources) == {"entity_model"}


def test_reading_a_directory_as_a_file_is_a_usage_error(tmp_path: Path) -> None:
    from bloomery.cli.io import read_text

    with pytest.raises(CliIoError, match="not a file"):
        read_text(str(tmp_path))


# ....................... #
# D9 — what is deliberately absent


def test_there_is_no_execution_command() -> None:
    """``explain`` prints SQL; ``run`` does not exist, and never will (D9).

    This is what keeps the test suite infrastructure-free and bloomery a
    compiler. Pinned because the pressure to add it is real and would arrive as
    a small, reasonable-looking patch.

    ``import`` is the one command that reads something other than specs, and it
    still executes nothing and writes nothing: it prints a ``relationships:``
    block for the author to paste (S-0075/the-command, `logs/T-0056.md`). The set
    below is exact rather than a subset, so a command added later shows up here
    and has to argue for itself.
    """
    parser = build_parser()
    actions = [
        action for action in parser._subparsers._group_actions  # type: ignore[union-attr] # noqa: SLF001
    ]
    commands = set(actions[0].choices)  # type: ignore[arg-type]
    assert commands == {
        "compile",
        "plan",
        "resolve",
        "check",
        "lineage",
        "timeline",
        "explain",
        "schema",
        "fingerprint",
        "import",
    }
    for forbidden in ("run", "init", "new", "watch", "serve"):
        assert forbidden not in commands


def test_version_is_reachable_without_a_subcommand(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``bloomery --version`` answers the question the bug-report template asks.

    The subparser is ``required=True``, so a flag that only worked *after* a
    command would be a flag nobody could use to identify a broken install —
    which is the one moment a version string is worth having. argparse exits
    while consuming the option, before the required-command check, and ``main``
    turns that into the ``0`` a shell reads.
    """
    assert main(["--version"]) == EXIT_OK
    printed = capsys.readouterr().out.strip()
    assert printed == f"bloomery {bloomery.__version__}"
    assert printed != "bloomery "  # an empty version reads as success and is not


def test_the_reported_version_is_the_installed_one() -> None:
    """``__version__`` comes from the build, not from a string in the tree.

    ``hatch-vcs`` writes ``_version.py`` from the git tag, so a hand-maintained
    constant here would be a second version that drifts from the wheel's the
    first time someone forgets it. The fallback is deliberately unmistakable:
    a bug report quoting ``0.0.0+unknown`` says "unbuilt checkout" rather than
    naming a release that exists.
    """
    assert bloomery.__version__
    assert bloomery.__version__ != "0.0.0+unknown", (
        "the test environment is built by `uv sync`, so the generated "
        "_version.py must be present — an unbuilt tree is the only fallback case"
    )


def test_no_command_takes_a_connection_or_a_profile() -> None:
    """The other half of D9: no credentials, no config file, no connection
    settings anywhere on the surface."""
    parser = build_parser()
    text = parser.format_help()
    subparsers = parser._subparsers._group_actions[0]  # type: ignore[union-attr] # noqa: SLF001
    for sub in subparsers.choices.values():  # type: ignore[attr-defined]
        text += sub.format_help()
    for forbidden in ("--profile", "--connection", "--password", "--token", "--config"):
        assert forbidden not in text


def test_the_schema_kind_flag_offers_exactly_the_spec_kinds() -> None:
    parser = build_parser()
    subparsers = parser._subparsers._group_actions[0]  # type: ignore[union-attr] # noqa: SLF001
    schema_parser = subparsers.choices["schema"]  # type: ignore[attr-defined]
    kinds = next(
        action.choices for action in schema_parser._actions if action.dest == "kind"  # noqa: SLF001
    )
    assert set(kinds) == {kind.value for kind in SpecKind}


def test_fingerprint_prints_the_projects_own_fingerprint(
    capsys: pytest.CaptureFixture[str],
) -> None:
    project, catalog = load_fixture("ecom_basic")
    expected = project_fingerprint(build_project_ir(project, catalog=catalog))
    code, out, err = run(capsys, "fingerprint", ECOM)
    assert code == EXIT_OK, err
    assert out.strip() == expected


# ....................... #
# `lineage` (S-0048/cli, S-0048/phasing (P-2))


def test_lineage_walks_upstream_by_default(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(capsys, "lineage", ECOM, "--node", "metric.gross_revenue")

    assert code == EXIT_OK, err
    assert "metric.gross_revenue  (upstream)" in out
    # The whole chain, source column through recipe to metric — the §2 question.
    assert "source.shopify__order_lines.$.total  --recipe:from_total-->" in out
    assert "canonical.unit_price                 --requires-->" in out


def test_lineage_downstream_answers_what_a_change_would_reach(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, out, err = run(
        capsys,
        "lineage",
        ECOM,
        "--node",
        "source.shopify__order_lines.$.total",
        "--direction",
        "downstream",
    )

    assert code == EXIT_OK, err
    for reached in ("metric.gross_revenue", "metric.margin", "metric.average_order_value"):
        assert reached in out


def test_lineage_both_merges_the_two_walks(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run(
        capsys, "lineage", ECOM, "--node", "order_item.unit_price", "--direction", "both"
    )

    assert code == EXIT_OK, err
    assert "(both)" in out
    assert "source.shopify__order_lines.$.total" in out  # upstream side
    assert "metric.gross_revenue" in out  # downstream side


def test_lineage_json_matches_the_python_call(capsys: pytest.CaptureFixture[str]) -> None:
    """The JSON surface is the value, not a rendering of it — **plus** the one
    thing the value cannot hold.

    `labels` is a property of the *project*, not of the walk: a `Lineage`
    carries `Node`s, and a name on one would make two nodes of the same id
    unequal and reach `Graph`'s sort and `topo_order` (S-0067/display,
    `logs/T-0044.md`). So it rides beside the value rather than inside it, and
    the promise this test exists for is unchanged in the direction that
    matters: every field the Python call returns is here, under the key it
    already had. A script reading `nodes[i].name` is untouched.
    """
    project, catalog = load_fixture("ecom_basic")
    resolution = bloomery.resolve(project, catalog)
    expected = as_json_value(
        bloomery.lineage(
            resolution.graph,
            bloomery.Node(kind=bloomery.NodeKind.METRIC, name="metric.gross_revenue"),
            bloomery.Direction.UPSTREAM,
        )
    )
    payload = _json(capsys, "lineage", ECOM, "--node", "metric.gross_revenue", "--format", "json")

    # `ecom_basic` adopts no `id:`, so there is nothing to label and the empty
    # object is the honest answer: every node id there is already its name.
    assert payload == {**expected, "labels": {}}


def test_lineage_json_downstream_carries_the_exposure(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """S-0063/tests: the JSON is the surface a script reads, so the sink has to
    reach it and not only the aligned edge list a person reads.

    Downstream from a metric, because that is the walk the feature exists for —
    it used to stop at the metrics a change reached and had nothing to say
    about who reads them.
    """

    walk = _json(
        capsys,
        "lineage",
        ECOM,
        "--node",
        "metric.gross_revenue",
        "--direction",
        "downstream",
        "--format",
        "json",
    )

    assert {"kind": "exposure", "name": "exposure.weekly_revenue_review"} in walk["nodes"]
    assert {
        "src": {"kind": "metric", "name": "metric.gross_revenue"},
        "dst": {"kind": "exposure", "name": "exposure.weekly_revenue_review"},
        "label": "depends_on",
    } in walk["edges"]


def test_lineage_json_carries_a_mart_node(capsys: pytest.CaptureFixture[str]) -> None:
    """S-0072/tests: the JSON is what a script reads, so the sixth kind has to
    reach it under its own `kind` string and not only the rendered edge list.

    Downstream from a metric, which is the walk §1 opens on — it named the
    dashboards a change reached and never named the relation that would
    actually be rebuilt.
    """

    walk = _json(
        capsys,
        "lineage",
        ECOM,
        "--node",
        "metric.gross_revenue",
        "--direction",
        "downstream",
        "--format",
        "json",
    )

    assert {"kind": "mart", "name": "mart.order_items"} in walk["nodes"]
    assert {
        "src": {"kind": "metric", "name": "metric.gross_revenue"},
        "dst": {"kind": "mart", "name": "mart.order_items"},
        "label": "measure",
    } in walk["edges"]


def test_lineage_upstream_from_a_mart_answers(capsys: pytest.CaptureFixture[str]) -> None:
    """The `--node mart.<name>` invocation the docs now advertise, end to end:
    the id resolves, and the walk goes past the metric into the columns."""

    code, out, err = run(
        capsys, "lineage", ECOM, "--node", "mart.order_items", "--direction", "upstream"
    )

    assert code == EXIT_OK, err
    assert "metric.gross_revenue" in out
    assert "source.shopify__order_lines.$.total" in out


def test_lineage_of_a_leaf_says_so_rather_than_printing_nothing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A bronze column has no upstream: it is where every walk ends.

    An empty stdout reads as a command that failed. The reader asked a question
    and needs to see it came back empty — which is an answer, not a miss. (The
    example was `order_count` until its `expr` edge gave it an upstream,
    S-0048/D-9.)
    """
    code, out, err = run(capsys, "lineage", ECOM, "--node", "source.shopify__orders.$.id")

    assert code == EXIT_OK, err
    assert "no upstream lineage" in out
    assert "leaf in that direction" in out


def test_lineage_says_when_max_depth_truncated_the_walk(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A bounded answer that does not say it is bounded is the failure
    S-0039/D-5 names."""
    code, bounded, err = run(
        capsys, "lineage", ECOM, "--node", "metric.average_order_value", "--max-depth", "1"
    )
    assert code == EXIT_OK, err
    assert "truncated:" in bounded

    code, whole, err = run(capsys, "lineage", ECOM, "--node", "metric.average_order_value")
    assert code == EXIT_OK, err
    assert "truncated:" not in whole


def test_a_mistyped_node_is_refused_with_the_spelling_it_meant(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The ids are long and dotted, and the graph holds the right spelling —
    so "not found" alone would be withholding the answer (S-0048/cli)."""
    code, _out, err = run(capsys, "lineage", ECOM, "--node", "metric.gross_revenu")

    assert code == EXIT_REFUSED
    assert "did you mean: metric.gross_revenue" in err


def test_a_node_with_no_near_miss_is_taught_the_id_scheme(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The branch a happy-path check never reaches.

    `difflib` has a cutoff, so "no suggestions" is reachable — and a bare "not
    found" there is exactly the message §5.5 argues against. The fallback names
    the kinds, so a reader who mistyped the *scheme* learns the scheme.
    """
    code, _out, err = run(capsys, "lineage", ECOM, "--node", "zzzzzzzz")

    assert code == EXIT_REFUSED
    assert "did you mean" not in err
    assert "entity field is spelled '<entity>.<field>' with no prefix" in err
    for kind in ("metric", "canonical_field", "source_column", "entity_field"):
        assert kind in err


def test_an_ambiguous_node_id_is_refused_rather_than_resolved(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """One id, two nodes: the CLI says so instead of picking one.

    An entity field is spelled `<entity>.<field>` with no kind prefix, so entity
    `metric` with field `revenue` collides with a metric named `revenue`. The
    graph holds both and `--node` is one string. Returning the first match would
    walk one of two lineages with nothing in the output saying which — the
    reader cannot tell a walk of the wrong node from a walk of the right one.

    The message names the *kinds* it collided, because that is the part the
    reader can act on; a "did you mean" would be absurd here, the spelling being
    exactly right.
    """
    for name, text in COLLIDING_ID_SOURCES.items():
        (tmp_path / f"{name}.yaml").write_text(text, encoding="utf-8")

    code, _out, err = run(capsys, "lineage", str(tmp_path), "--node", "metric.revenue")

    assert code == EXIT_REFUSED
    assert "names 2 nodes" in err
    assert "of kinds entity_field, metric" in err
    assert "did you mean" not in err


def test_lineage_suggestions_are_bounded_and_deterministic(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Bounded because a large graph must not print a guess per node; identical
    across runs because the message reaches stdout and S-0020 binds it."""
    first = run(capsys, "lineage", ECOM, "--node", "metric.")[2]
    again = run(capsys, "lineage", ECOM, "--node", "metric.")[2]

    assert first == again
    assert first.count("did you mean") <= 1
    suggestions = first.split("did you mean: ")[-1]
    assert len(suggestions.split(", ")) <= 5


def test_lineage_rejects_a_bad_direction_as_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A wrong flag value is `2`, not `1` — the invocation was wrong, and a
    pipeline must not treat it as a spec that was refused."""
    code, _out, _err = run(capsys, "lineage", ECOM, "--node", "metric.margin", "--direction", "up")

    assert code == EXIT_USAGE


def test_lineage_rejects_a_negative_max_depth_as_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A wrong flag *value* is `2`, exactly as `--direction up` is.

    The library raises `ValueError` for a negative depth, which is right for a
    caller in Python and wrong to let reach a shell: `main` catches
    `BloomeryError`, so a bare `ValueError` escaped as a traceback — neither
    the `1` that means refused nor the `2` that means the invocation was wrong.
    """
    code, _out, err = run(
        capsys, "lineage", ECOM, "--node", "metric.margin", "--max-depth", "-1"
    )

    assert code == EXIT_USAGE
    assert "max-depth" in err


def test_lineage_rejects_a_non_integer_max_depth_with_its_own_message(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The detection branch inside the `--max-depth` type.

    Without it argparse still refuses — but with "invalid _depth value", naming
    a private function the reader cannot act on. It exists for the message, so
    the message is what is asserted.
    """
    code, _out, err = run(
        capsys, "lineage", ECOM, "--node", "metric.margin", "--max-depth", "abc"
    )

    assert code == EXIT_USAGE
    assert "--max-depth must be an integer, got 'abc'" in err
    assert "_depth" not in err


def test_lineage_max_depth_zero_is_accepted(capsys: pytest.CaptureFixture[str]) -> None:
    """Zero is a bound, not an error — the root alone, and the walk says it was cut."""
    code, out, err = run(
        capsys, "lineage", ECOM, "--node", "metric.margin", "--max-depth", "0"
    )

    assert code == EXIT_OK, err
    assert "stopped the walk before its first edge" in out


def test_a_walk_bounded_to_nothing_never_calls_its_root_a_leaf(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--max-depth 0` on a node with lineage returns no edges *and* truncated.

    Rendering the two independently printed "this node is a leaf in that
    direction" and then "there is more beyond this" — both halves of a
    contradiction, and the half a reader acts on is the false one. The how-to
    states the distinction the output collapsed: bounding to nothing and
    finding nothing are different facts.
    """
    code, bounded, err = run(
        capsys, "lineage", ECOM, "--node", "metric.average_order_value", "--max-depth", "0"
    )

    assert code == EXIT_OK, err
    assert "leaf" not in bounded
    assert "--max-depth stopped the walk before its first edge" in bounded

    # The genuine leaf is still called one — the fix must not cost the other case.
    # A bronze column: `order_count` was the example until S-0048/D-9 gave it an
    # upstream.
    code, leaf, err = run(capsys, "lineage", ECOM, "--node", "source.shopify__orders.$.id")
    assert code == EXIT_OK, err
    assert "leaf in that direction" in leaf
    assert "--max-depth" not in leaf


def test_both_never_describes_itself_as_a_direction(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Every empty-walk sentence names its direction, and "both" is not one.

    Interpolated, they read "no both lineage" and "this node has both
    lineage" — ungrammatical, and the leaf line is also *false*: a merged walk
    has two directions, so there is no "that direction" to be a leaf in.

    Reaching that sentence needs a node with no edge in either direction, and
    the corpus holds exactly one: `evolution_v1`'s `canonical.discount`, a
    catalog field no mapping links and no metric requires. It used to be a
    metric — `role_playing_dates`'s `revenue` — until S-0072 gave every
    measure of every mart an incoming edge, which is the kind of shift that
    makes an isolated node worth naming here rather than looking up again.
    """
    code, isolated, err = run(
        capsys, "lineage", EVOLUTION_V1, "--node", "canonical.discount", "--direction", "both"
    )
    assert code == EXIT_OK, err
    assert "no lineage in either direction" in isolated
    assert "both lineage" not in isolated
    assert "that direction" not in isolated

    code, bounded, err = run(
        capsys,
        "lineage",
        ECOM,
        "--node",
        "metric.average_order_value",
        "--direction",
        "both",
        "--max-depth",
        "0",
    )
    assert code == EXIT_OK, err
    assert "stopped the walk before its first edge" in bounded
    assert "both lineage" not in bounded

    # The single-direction wording is unchanged — it was already grammatical.
    code, one_way, err = run(
        capsys,
        "lineage",
        ROLE_PLAYING,
        "--node",
        "source.oms__orders.$.amount",
        "--direction",
        "upstream",
    )
    assert code == EXIT_OK, err
    assert "no upstream lineage" in one_way
    assert "leaf in that direction" in one_way


def test_lineage_help_explains_every_direction_it_accepts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`both` is offered in `choices` and was the one the help text did not gloss."""
    _code, out, _err = run(capsys, "lineage", "--help")

    for direction in ("upstream:", "downstream:", "both:"):
        assert direction in out, out


def test_a_project_with_an_empty_graph_refuses_readably(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An entity model with no mappings loads, resolves, and has no nodes.

    That is a draft spec — exactly the state someone runs `lineage` in to
    explore — and the kinds fallback then joined an empty set, printing
    "its ids are of kinds  — an entity field is spelled...".
    """
    (tmp_path / "entity_model.yaml").write_text(
        "spec_version: 1\n"
        "entities:\n"
        "  customer:\n"
        "    grain: one row per customer\n"
        "    key: [customer_id]\n"
        "    fields:\n"
        "      customer_id: {type: string}\n", encoding="utf-8"
    )
    code, _out, err = run(capsys, "lineage", str(tmp_path), "--node", "customer.customer_id")

    assert code == EXIT_REFUSED
    assert "kinds  —" not in err, "the kind list was empty and joined into a gap"
    assert "dependency graph is empty" in err
    assert "nothing maps a source into an entity yet" in err


# ....................... #
# The catch-all contract (exit 3) and the broken pipe


def test_an_unexpected_exception_exits_three_with_the_report_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The contract: no traceback ever escapes as the interface. A bug in
    bloomery still prints its traceback — a report needs it — but under a line
    that says whose bug it is, and behind an exit code a script can branch on
    without confusing it with a refusal (1) or a bad invocation (2)."""

    def boom() -> object:
        raise RecursionError("the leak class the catch-all exists for")

    monkeypatch.setattr("bloomery.cli.all_spec_schemas", boom)
    code, _out, err = run(capsys, "schema")

    assert code == EXIT_INTERNAL
    assert "internal error" in err
    assert "https://github.com/morzecrew/bloomery/issues" in err
    assert "RecursionError" in err  # the traceback is in the report, not the interface
    assert err.index("internal error") < err.index("Traceback")  # under the line, not above it


def test_an_invariant_violation_is_an_internal_error_not_a_refusal(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """`InvariantViolated` subclasses `BloomeryError` but is not a spec
    refusal — it means a guardrail and the lookup it guarantees have drifted
    apart, a bug in bloomery. The command line must read it as exit 3 with the
    report line, not let the `BloomeryError` arm claim it as a refusal (1)."""

    def drifted() -> object:
        raise InvariantViolated("a guardrail and its lookup have drifted apart")

    monkeypatch.setattr("bloomery.cli.all_spec_schemas", drifted)
    code, _out, err = run(capsys, "schema")

    assert code == EXIT_INTERNAL
    assert "internal error" in err
    assert "https://github.com/morzecrew/bloomery/issues" in err
    assert "InvariantViolated" in err  # the traceback is in the report


def test_a_keyboard_interrupt_is_not_claimed_by_the_catch_all(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Ctrl-C is the caller's act, not a bloomery bug: swallowing it into exit
    3 would both misreport it and make the process ignore an interrupt."""

    def interrupted() -> object:
        raise KeyboardInterrupt

    monkeypatch.setattr("bloomery.cli.all_spec_schemas", interrupted)
    with pytest.raises(KeyboardInterrupt):
        main(["schema"])


def test_a_broken_pipe_exits_zero_and_quietly() -> None:
    """`bloomery schema | head` — the reader hung up; that is its right, not
    our failure. In a subprocess rather than in-process, because the second
    half of the defect is the interpreter's *shutdown* flush raising again
    after `main` has returned, which no in-process assertion can see.

    The pipe is created here and shrunk to its floor where the platform
    allows (Linux `F_SETPIPE_SZ`), so the writer reliably blocks mid-stream
    and takes EPIPE when the read end closes; elsewhere the ~89KB schema
    payload against the common 64KB default gives the same blocking without
    the guarantee. Either way the asserted contract — exit 0, silent stderr —
    holds even on a run where the writer happened to finish first."""
    read_end, write_end = os.pipe()
    try:
        try:
            import fcntl

            fcntl.fcntl(write_end, fcntl.F_SETPIPE_SZ, 4096)
        except (ImportError, AttributeError, OSError):
            pass  # not Linux, or unprivileged floor — the payload-size margin applies
        process = subprocess.Popen(  # noqa: S603 — argv is ours, no shell
            [
                sys.executable,
                "-c",
                "from bloomery.cli import main; raise SystemExit(main(['schema']))",
            ],
            stdout=write_end,
            stderr=subprocess.PIPE,
        )
    finally:
        os.close(write_end)  # the child holds its own copy; ours must not keep the pipe alive
    assert process.stderr is not None
    os.read(read_end, 100)
    os.close(read_end)  # the `head` half: hang up with the writer mid-stream
    stderr = process.stderr.read()
    process.stderr.close()
    assert process.wait() == EXIT_OK
    assert stderr == b"", stderr.decode()



def test_a_broken_pipe_maps_to_exit_zero_in_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The exit-code half of the pipe contract, in-process (the subprocess
    test above owns the shutdown-flush half): the handler silences stdout and
    reports success."""
    silenced: list[bool] = []
    monkeypatch.setattr("bloomery.cli.io.silence_stdout", lambda: silenced.append(True))

    def hung_up() -> object:
        raise BrokenPipeError

    monkeypatch.setattr("bloomery.cli.all_spec_schemas", hung_up)
    assert main(["schema"]) == EXIT_OK
    assert silenced == [True]


def test_silence_stdout_points_the_descriptor_at_devnull(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """After the call, whatever descriptor `sys.stdout` reports is the null
    device — which is what lets the interpreter's shutdown flush succeed
    against a dead pipe. A private pipe stands in for stdout so the function
    is exercised in-process without fighting pytest's own capture of the real
    descriptor; the subprocess test above covers the genuine article."""
    from bloomery.cli.io import silence_stdout

    read_end, write_end = os.pipe()
    try:

        class _FdOnly:
            def fileno(self) -> int:
                return write_end

        monkeypatch.setattr(sys, "stdout", _FdOnly())
        silence_stdout()
        redirected = os.fstat(write_end)
        devnull = os.stat(os.devnull)
        assert (redirected.st_dev, redirected.st_ino) == (devnull.st_dev, devnull.st_ino)
    finally:
        os.close(read_end)
        os.close(write_end)


def test_a_parser_construction_bug_is_claimed_by_the_boundary(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The boundary starts before the parser exists: a bug in `build_parser`
    itself — as much bloomery's code as any command body — must come back as
    exit 3 with the report line, not escape as a raw traceback."""

    def broken_parser() -> object:
        raise KeyError("a parser-construction defect")

    monkeypatch.setattr("bloomery.cli.build_parser", broken_parser)
    code, _out, err = run(capsys, "schema")

    assert code == EXIT_INTERNAL
    assert "internal error" in err
    assert "KeyError" in err


def test_a_broken_pipe_does_not_overwrite_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`bloomery resolve | head` on a refused project: the reader leaving
    mid-stream does not make the spec fine. The pipe arm returns the
    command's own verdict when the command completed — the refusal reached
    the flush, so the refusal is what the pipeline must see."""
    monkeypatch.setattr("bloomery.cli.io.silence_stdout", lambda: None)
    fired: list[bool] = []

    def hung_up() -> None:
        # One-shot: pytest's own capture flushes this stream at teardown, and
        # a persistent raise would fail the fixture rather than the code.
        if not fired:
            fired.append(True)
            raise BrokenPipeError

    monkeypatch.setattr(sys.stdout, "flush", hung_up)
    assert main(["resolve", FANOUT]) == EXIT_REFUSED
    assert fired


def test_a_failing_stdout_write_is_the_environment_not_a_bloomery_bug(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full disk or an EIO at the flush is the same failure `CliIoError`
    names for `--out`, so it gets the same exit code — never the internal
    error contract asking the user to file a bug about their disk. Stdout is
    silenced on the way out, so the interpreter's shutdown flush cannot retry
    the dead buffer and stamp exit code 120 over the 2."""
    silenced: list[bool] = []
    monkeypatch.setattr("bloomery.cli.io.silence_stdout", lambda: silenced.append(True))

    fired: list[bool] = []

    def full_disk() -> None:
        if not fired:  # one-shot, for the same teardown reason as above
            fired.append(True)
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(sys.stdout, "flush", full_disk)
    code = main(["schema"])
    err = capsys.readouterr().err

    assert code == EXIT_USAGE
    assert silenced == [True]
    assert "No space left on device" in err
    assert "internal error" not in err


def test_a_command_body_os_error_is_still_an_internal_error(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The environment arm is scoped to the stdout flush alone: an OSError out
    of a command body — a defect surfacing as, say, PermissionError — is
    bloomery's bug and must reach the report line as exit 3, not be relabeled
    a stdout failure and downgraded to 2."""

    def defect() -> object:
        raise PermissionError("a library defect, not a stdout failure")

    monkeypatch.setattr("bloomery.cli.all_spec_schemas", defect)
    code, _out, err = run(capsys, "schema")

    assert code == EXIT_INTERNAL
    assert "internal error" in err
    assert "stdout:" not in err


# ....................... #
# S-0057/phasing (P-1) — `bloomery check`, the CI gate


def test_check_json_matches_the_python_call(capsys: pytest.CaptureFixture[str]) -> None:
    """The machine surface is the value, not a summary of it (S-0057/D-6).

    ``check`` and ``resolve`` dump the same ``SpecEvidence`` through the same
    encoder, which is what keeps one refusal vocabulary across both rather than
    a second one written for the gate.
    """

    project, catalog = load_fixture("ecom_basic")
    assert _json(capsys, "check", ECOM, "--format", "json") == as_json_value(
        evaluate(project, catalog=catalog)
    )


def test_check_and_resolve_cannot_disagree_about_the_exit_code(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D7's separate command, and the reason it costs no second contract.

    Both read ``stage_reached`` off one value, so the codes agree by
    construction. Asserted over a passing project *and* a refused one, because
    agreement on only the green path is what a divergent second contract looks
    like right up until CI meets a bad spec.
    """

    for directory in (ECOM, FANOUT):
        checked, _out, _err = run(capsys, "check", directory)
        resolved, _out, _err = run(capsys, "resolve", directory)
        assert checked == resolved

    assert run(capsys, "check", ECOM)[0] == EXIT_OK
    assert run(capsys, "check", FANOUT)[0] == EXIT_REFUSED


def test_check_passes_a_project_with_an_unreachable_metric_and_an_open_decision(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Neither is a refusal, so neither fails the gate (``logs/T-0030.md``).

    ``ecom_basic`` carries one of each and reaches ``COMPLETE``. A gate that
    failed on them would refuse every project mid-build — the state a draft is
    supposed to pass through — and the pipeline reported both and carried on.
    """

    project, catalog = load_fixture("ecom_basic")
    evidence = evaluate(project, catalog=catalog)

    assert evidence.unreachable
    assert evidence.unresolved
    assert not evidence.refusals

    code, out, _err = run(capsys, "check", ECOM)
    assert code == EXIT_OK
    assert "0 refusal(s)" in out


def _ecom_with_exposure(tmp_path: Path, name: str, metrics: str) -> str:
    """`ecom_basic` copied, plus one exposure reading `metrics`."""
    shutil.copytree(FIXTURES / "ecom_basic", tmp_path, dirs_exist_ok=True)
    with (tmp_path / "exposures.yaml").open("a", encoding="utf-8") as exposures:
        exposures.write(
            f"  {name}:\n    kind: application\n    owner: finance@example.com\n"
            f"    depends_on:\n      metrics: [{metrics}]\n"
        )
    return str(tmp_path)


def test_a_blocked_exposure_prints_last_and_exits_zero_from_both_commands(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """S-0099/D-9, D-10: readiness is data, so the exit rule stays the stage's."""
    project = _ecom_with_exposure(tmp_path, "margin_app", "gross_revenue, margin")

    code, out, _err = run(capsys, "resolve", project)
    assert code == EXIT_OK
    assert out.endswith(
        "Exposures (3)\n"
        "  finance_extract        ready\n"
        "  margin_app             blocked  unreachable: margin  decisions: cogs\n"
        "  weekly_revenue_review  ready\n"
    )

    code, out, _err = run(capsys, "check", project)
    assert code == EXIT_OK
    assert "Exposures" not in out
    payload = _json(capsys, "check", project, "--format", "json")
    assert isinstance(payload, dict)
    assert [entry["state"] for entry in payload["exposures"]] == ["ready", "blocked", "ready"]


def test_a_refused_project_prints_its_exposures_undetermined_unless_attributed(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project = _ecom_with_exposure(tmp_path, "ghost", "no_such_metric")

    code, out, _err = run(capsys, "resolve", project)
    assert code == EXIT_REFUSED
    assert out.endswith(
        "Exposures (3)\n"
        "  finance_extract        undetermined\n"
        "  ghost                  blocked       refused at: exposures: exposures.ghost\n"
        "  weekly_revenue_review  undetermined\n"
    )


def test_no_exposures_document_prints_no_section(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    shutil.copytree(FIXTURES / "ecom_basic", tmp_path, dirs_exist_ok=True)
    (tmp_path / "exposures.yaml").unlink()
    code, out, _err = run(capsys, "resolve", str(tmp_path))
    assert code == EXIT_OK
    assert "Exposures" not in out


def test_check_prints_a_line_per_surface_and_no_total(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One line per surface, and nothing that sums them (S-0057/D-5).

    A total or a percentage is what makes a green gate read as "every future
    query is safe". The absence is asserted rather than trusted, because a
    summary line is exactly the addition that looks like an improvement.
    """

    code, out, _err = run(capsys, "check", ECOM)
    assert code == EXIT_OK

    for surface in ("entities", "relationships", "measures", "marts", "conversions"):
        assert surface in out

    assert "temporal joins" in out
    assert "total" not in out.lower()
    assert "%" not in out


def test_check_prints_no_obligations_line(capsys: pytest.CaptureFixture[str]) -> None:
    """D8, settled by omission (``logs/T-0030.md``).

    §3's sample output has a fifth line — "64 requested semantic obligations
    proven" — and nothing in a project declares a request to count against, so
    the line would be the vanity total D5 refuses. It returns when there is a
    denominator.
    """

    _code, out, _err = run(capsys, "check", ECOM)
    assert "obligation" not in out.lower()


def test_check_reports_the_counts_as_unavailable_rather_than_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A refusal before an IR prints a sentence, not six zeros — and the
    sentence says *unavailable*, not "nothing was checked".

    ``step_resolution`` refuses at the lower stage, so the resolve and
    typecheck stages ran and checked plenty; what is missing is the arithmetic
    over an IR nobody built. Six zeros would claim six surfaces were checked
    and found empty, and "no surfaces checked" claims something else false.
    """

    code, out, _err = run(capsys, "check", str(FIXTURES / "step_resolution"))

    assert code == EXIT_REFUSED
    assert "Checked-surface counts unavailable" in out
    assert "  0  " not in out
    assert "No surfaces checked" not in out


def test_a_mart_count_beside_a_refusal_is_not_called_safe(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A guardrail refusal is reported over the draft IR the stage was handed.

    Refuse ``ecom_basic`` for a reason that has nothing to do with its marts —
    a ratio metric declaring ``additivity: additive`` — and the mart is still
    in that draft and still counted. The stage never finished ruling on it, so
    the column says ``checked`` where §3's sample says ``safe``: one names the
    process the count came from, the other a verdict nothing reached.
    """

    _project, catalog = load_fixture("ecom_basic")
    sources = fixture_sources("ecom_basic")
    sources["metrics"] = sources["metrics"].replace(
        "    additivity: ratio\n", "    additivity: additive\n"
    )
    evidence = evaluate(load_project(sources), catalog=catalog)

    assert evidence.stage_reached is Stage.GUARDRAILS
    assert evidence.checked is not None
    assert evidence.checked.marts == 1
    assert "marts" in [name for name, _verb in render.CHECKED_SURFACES]
    assert dict(render.CHECKED_SURFACES)["marts"] == "checked"

    rendered = render_check(evidence)
    assert "1  marts           checked" in rendered
    # Anchored to the row, not to the word: a refusal message is rendered below
    # and is free to contain "safe" without this test having an opinion on it.
    assert "marts           safe" not in rendered


def test_check_labels_a_stopped_stages_counts_as_a_prefix(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``fanout_trap`` refuses over a draft IR, so its counts are real and partial.

    The banner is the same one ``resolve`` prints, and for the same reason
    (S-0039/D-5): every count below it is empty in two situations that mean
    opposite things.
    """

    code, out, _err = run(capsys, "check", FANOUT)

    assert code == EXIT_REFUSED
    assert "prefix, not a total" in out
    assert "3 refusal(s)" in out


def test_check_renders_the_value_it_was_given(capsys: pytest.CaptureFixture[str]) -> None:
    """The command formats and decides nothing (``cli.render``'s contract)."""

    project, catalog = load_fixture("ecom_basic")
    _code, out, _err = run(capsys, "check", ECOM)

    assert out.strip() == render_check(evaluate(project, catalog=catalog)).strip()


# ....................... #
# S-0070/phasing (P-1) — evidence grades in `explain`


def test_explain_renders_a_grade_beside_every_fact(capsys: pytest.CaptureFixture[str]) -> None:
    """The visible half of P1: the grades before the requirement.

    Nothing is refused and nothing is required yet, so the only thing to assert
    is that a reader can see where each fact came from — which is what tells a
    team whether the feature is worth adopting at all (§12).
    """

    code, out, err = run(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--by", "ordered_month"
    )

    assert code == EXIT_OK, err
    assert "Evidence (1 locked)" in out
    assert "LOCKED" in out
    assert "mart:order_items.gross_revenue" in out


def test_the_evidence_section_changes_nothing_above_it(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The section is additive, and this is what lets the plan be read at all.

    `test_only_the_renderer_reads_the_plan` admits the CLI to read
    `query.semantic` on the argument that a renderer generates nothing. That
    argument is only worth the exemption if it is true, so it is asserted here
    rather than left in a comment: everything above the heading is exactly the
    SQL and the explanation the planner produced.
    """

    project, catalog = load_fixture("ecom_basic")
    naming = DefaultNaming()
    planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming)
    query = planner.plan(
        build_project_ir(project, catalog=catalog),
        MetricRequest(metrics=("gross_revenue",), dimensions=("ordered_month",)),
        dialect="duckdb",
    )

    _code, out, _err = run(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--by", "ordered_month"
    )
    above, heading, _below = out.partition("Evidence (")

    assert heading, "the section is missing, so this test proves nothing"
    assert above.strip() == (query.sql + "\n\n" + query.explanation.render()).strip()


def test_the_evidence_section_walks_every_proof_in_a_composed_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One fact is not a walk, and the single-mart case is one fact.

    A cross-mart request is planned as a branch per mart joined above the
    aggregate (S-0055), and its authorization is mostly *inside* it: three
    proofs, four distinct facts. A renderer reading only the top-level nodes
    would print one row here and look correct on every single-mart fixture.

    It is also the only plan in the corpus that grades two ways, which is what
    makes it worth asserting the tally rather than a count. Each measure is
    ``LOCKED`` — somebody wrote it into a mart — while each branch's
    one-row-per-key fact is ``ASSUMED``, derived by the planner from the
    aggregate it just built. That contrast is the feature: the numbers a
    statutory reader would ask about are declared, and the reasoning that makes
    the join safe is the compiler's own.
    """

    directory = str(FIXTURES / "cross_mart_branches")
    code, out, err = run(
        capsys, "explain", directory, "--metrics", "line_discount,shipping_count"
    )

    assert code == EXIT_OK, err
    assert "Evidence (2 locked, 2 assumed)" in out
    assert out.count("LOCKED  mart:") == 2
    assert out.count("ASSUMED branch:") == 2


def test_a_plan_resting_on_no_proof_says_so_rather_than_tallying_nothing() -> None:
    """The empty case, decided rather than inherited.

    A plan of nodes that neither claim nor multiply carries no proof, and
    ``SemanticPlan.check`` admits it — only a claiming node owes one. An
    ``Evidence (…)`` heading with an empty tally would read as a plan whose
    facts are all of some grade nobody printed.
    """

    plan = SemanticPlan((Scan(relation="order_items", grain="order_item"),))

    assert plan.proofs == ()
    assert render_evidence_grades(plan) == "Evidence\n  (no facts — this plan carries no proof)"


# ....................... #
# S-0005 — the derivation beside the evidence


def test_explain_prints_the_derivation_beside_the_evidence(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The step and the rule that admitted it, which is the one thing a
    closed-world checker can say that a guardrail cannot."""

    code, out, err = run(
        capsys, "explain", ECOM, "--metrics", "gross_revenue", "--by", "ordered_month"
    )

    assert code == EXIT_OK, err
    assert out.index("Evidence (") < out.index("Derivation (")
    assert "Derivation (1 proof(s))" in out
    assert "ServedAtGrain(grain=order_item, mart=order_items)  [R008:" in out


def test_the_derivation_walks_every_proof_in_a_composed_plan(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A branch's authorization is inside the plan, not at its top level, so a
    renderer stopping at the top nodes prints one step and looks right on
    every single-mart fixture."""

    directory = str(FIXTURES / "cross_mart_branches")
    code, out, err = run(capsys, "explain", directory, "--metrics", "line_discount,shipping_count")

    assert code == EXIT_OK, err
    assert "Derivation (3 proof(s))" in out
    assert out.count("[R008:") == 2
    assert "[R010:" in out


def test_explain_json_carries_the_derivation_the_text_renders(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The machine-readable half, against stable rule identifiers: a
    continuous-integration run asserts on the reasoning rather than on the SQL,
    without walking the plan to find a branch's proof."""

    payload = _json(
        capsys,
        "explain",
        str(FIXTURES / "cross_mart_branches"),
        "--metrics",
        "line_discount,shipping_count",
        "--format",
        "json",
    )

    assert isinstance(payload, dict)
    derivation = payload["derivation"]

    assert isinstance(derivation, list)
    assert [step["rule"] for step in derivation] == ["R010", "R008", "R008"]


def test_a_plan_resting_on_no_proof_derives_nothing_rather_than_heading_nothing() -> None:
    """The empty case, for the reason the tally's is decided: a heading over
    no steps reads as a plan whose argument was lost."""

    plan = SemanticPlan((Scan(relation="order_items", grain="order_item"),))

    assert render_derivation(plan) == "Derivation\n  (no proof — this plan derives nothing)"


def _fact(source: str, provenance: Provenance = Provenance.DECLARED) -> SemanticFact:
    # The statement deliberately does not repeat the source: the dedup test
    # counts occurrences of the source string, and a statement echoing it would
    # count the one row twice and fail a working renderer.
    return SemanticFact(source=source, provenance=provenance, statement="a fact about it")


def _aggregate(proof: Proof) -> Aggregate:
    return Aggregate(
        input_grain="order_item",
        output_grain="order",
        measures=("revenue",),
        proof=proof,
    )


def test_a_fact_under_two_proofs_is_listed_and_counted_once() -> None:
    """The dedup, on the only input that can show it.

    No plan the planner builds shares a leaf between two proofs — a cross-mart
    request yields three proofs and four distinct facts — so removing the set
    changed nothing in the sweep (``logs/T-0031.md``). The failure it prevents
    is a count that reports one declared fact as two, which is the one way a
    tally of "how much of this project is declared" can lie.
    """

    shared = _fact("mart:order_items.revenue")
    plan = SemanticPlan(
        (
            _aggregate(Proof(rule="R008", conclusion=_judgement("A"), facts=(shared,))),
            _aggregate(Proof(rule="R008", conclusion=_judgement("B"), facts=(shared,))),
        )
    )

    assert len(plan.proofs) == 2
    rendered = render_evidence_grades(plan)

    assert rendered.count("mart:order_items.revenue") == 1
    assert "Evidence (1 locked)" in rendered


def test_a_fact_reached_only_through_a_premise_is_still_listed() -> None:
    """Proofs compose, and a renderer reading ``facts`` would miss the halves.

    R011 and R012 carry their grain proof as a premise (S-0005 (§3)), so a fact
    can sit two levels down. Nothing the planner builds today has a premise —
    every proof in the corpus is flat — which is why the sabotage that read
    ``proof.facts`` instead of ``proof.leaves`` survived, and why the input here
    is hand-built rather than planned.
    """

    deep = _fact("metric:revenue", Provenance.DERIVED)
    premise = Proof(rule="R010", conclusion=_judgement("premise"), facts=(deep,))
    top = Proof(
        rule="R011",
        conclusion=_judgement("top"),
        premises=(premise,),
        facts=(_fact("mart:orders.revenue"),),
    )

    rendered = render_evidence_grades(SemanticPlan((_aggregate(top),)))

    assert "metric:revenue" in rendered
    assert "Evidence (1 locked, 1 assumed)" in rendered


def _judgement(name: str) -> SemanticJudgement:
    return SemanticJudgement("SafeRollup", (("of", name),))


# ....................... #
# Node identity on the surfaces a person and a script read (S-0067/phasing (P-3), S-0067/display)


def _adopted(tmp_path: Path, *, metric: str = "gross_revenue", mint: str = "mtr_7f3a9c") -> str:
    """`ecom_basic` on disk with one metric carrying an `id:`."""
    directory = tmp_path / "specs"
    directory.mkdir(parents=True)

    for path in (FIXTURES / "ecom_basic").glob("*.yaml"):
        text = path.read_text(encoding="utf-8")
        if path.stem == "metrics":
            anchor = f"  {metric}:\n"
            assert anchor in text
            text = text.replace(anchor, f"{anchor}    id: {mint}\n", 1)
        (directory / path.name).write_text(text, encoding="utf-8")

    return str(directory)


def test_lineage_prints_the_name_where_the_project_adopted_an_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """§5.4: a reader sees `gross_revenue`, a script keys on `mtr_7f3a9c`.

    The node is *asked for* by id, because the id is what the graph calls it —
    and answered in names, because an opaque key is not what the name is for.
    """
    directory = _adopted(tmp_path)
    code, out, err = run(capsys, "lineage", directory, "--node", "metric.mtr_7f3a9c")

    assert code == EXIT_OK, err
    assert "metric.gross_revenue" in out
    assert "mtr_7f3a9c" not in out

    # From `average_order_value`, which composes it, so the adopted node is a
    # *source* rather than the root or a destination. An upstream walk from the
    # node itself never puts it in the left-hand column, so rendering only one
    # side of an edge reads identically there — and did, until this second walk.
    code, out, err = run(capsys, "lineage", directory, "--node", "metric.average_order_value")

    assert code == EXIT_OK, err
    assert "metric.gross_revenue" in out
    assert "mtr_7f3a9c" not in out


def test_lineage_json_carries_the_labels(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The machine half of the same sentence. The ids are where they were, and
    the names ride beside them — so a consumer that renders a graph has
    something to render, and one that keys on ids is untouched."""

    payload = _json(
        capsys,
        "lineage",
        _adopted(tmp_path),
        "--node",
        "metric.mtr_7f3a9c",
        "--format",
        "json",
    )

    assert isinstance(payload, dict)
    assert payload["labels"] == {"metric.mtr_7f3a9c": "metric.gross_revenue"}
    assert payload["root"] == {"kind": "metric", "name": "metric.mtr_7f3a9c"}


def test_the_lineage_payload_is_the_whole_walk() -> None:
    """The payload is built field by field, so a field added to `Lineage` would
    be dropped from `--format json` silently — S-0037/D-4's exact failure,
    since the promise is that the CLI is not a lossier surface.

    Held against the dataclass rather than against a list written beside it.
    """
    from bloomery.cli import _lineage_payload  # noqa: PLC0415

    project, catalog = load_fixture("ecom_basic")
    resolution = bloomery.resolve(project, catalog)
    walk = bloomery.lineage(
        resolution.graph,
        bloomery.Node(kind=bloomery.NodeKind.METRIC, name="metric.gross_revenue"),
        bloomery.Direction.UPSTREAM,
    )

    fields = {field.name for field in dataclasses.fields(walk)}

    assert set(_lineage_payload(walk, {})) == fields | {"labels"}


def test_a_mistyped_node_is_suggested_by_id_not_by_label(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The walk is read and a suggestion is *typed*, so they take different
    spellings. A did-you-mean printing `metric.gross_revenue` for a project
    that adopted an id would offer a string `--node` does not accept."""

    code, _out, err = run(
        capsys, "lineage", _adopted(tmp_path), "--node", "metric.mtr_7f3a9d"
    )

    assert code == EXIT_REFUSED
    assert "metric.mtr_7f3a9c" in err
    assert "gross_revenue" not in err


def test_plan_prints_what_cited_a_renamed_node(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The section §5.3 asks for, on the command a person actually runs.

    Its own heading rather than a wider `detail` column: the list is as long as
    the project makes it, and a cell that grows with the project takes every
    other row's alignment with it.
    """
    import re  # noqa: PLC0415

    old = _adopted(tmp_path / "old")
    new_root = tmp_path / "new"
    new_root.mkdir()
    target = new_root / "specs"
    target.mkdir()
    pattern = re.compile(r"\bgross_revenue\b")
    for path in Path(old).glob("*.yaml"):
        (target / path.name).write_text(
            pattern.sub("revenue_gross", path.read_text(encoding="utf-8")), encoding="utf-8"
        )

    code, out, err = run(capsys, "plan", old, str(target))

    assert code == EXIT_OK, err
    assert "rename" in out
    assert "Renamed — what cited the old name" in out
    assert "metric:average_order_value" in out


# ....................... #
# timeline (S-0074/phasing (P-3))


EVOLUTION = [str(FIXTURES / f"evolution_v{step}") for step in range(1, 6)]


def test_timeline_reports_what_moved_beneath_the_node_asked_for(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The command's whole reason, on the corpus's own five-version project.

    `gross_revenue` is defined identically in all five versions and its number
    still changed twice, so every line under the heading names a node beneath
    it. A command that printed the metric and stopped would be the answer
    `git log` already gives.
    """
    code, out, err = run(capsys, "timeline", *EVOLUTION, "--node", "metric.gross_revenue")

    assert code == EXIT_OK, err
    assert "metric.gross_revenue  (5 versions, 3 changes)" in out
    assert "order_item.unit_price" in out
    assert "body  expr" in out
    # The node asked for appears as the heading and never as a change.
    assert out.count("metric.gross_revenue") == 1


def test_timeline_labels_each_version_with_the_directory_as_typed(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """D1: bloomery never reads a label, so the label can only be what the
    caller supplied — here the directory string, verbatim, not resolved, not
    basenamed, not sorted."""
    code, out, err = run(
        capsys, "timeline", EVOLUTION[1], EVOLUTION[0], "--node", "metric.gross_revenue"
    )

    assert code == EXIT_OK, err
    lines = [line.strip() for line in out.splitlines() if "evolution_v" in line]
    # Reversed in, reversed out: the order given is the order reported (D1).
    assert lines[0].startswith(EVOLUTION[1])
    assert lines[1].startswith(EVOLUTION[0])


def test_timeline_prints_that_a_node_never_moved(capsys: pytest.CaptureFixture[str]) -> None:
    """A node that never changed is a result, not a miss (D4) — and an empty
    stdout reads as a command that failed."""
    code, out, err = run(
        capsys, "timeline", EVOLUTION[0], EVOLUTION[0], "--node", "order_item.quantity"
    )

    assert code == EXIT_OK, err
    assert "no definition change across these versions" in out


def test_timeline_says_when_one_version_has_nothing_to_compare_to(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """One directory is a legal invocation and its answer is not "no change" —
    there was no comparison. Saying so is the difference between a node that
    held still and a question that was never asked."""
    code, out, err = run(capsys, "timeline", EVOLUTION[0], "--node", "metric.gross_revenue")

    assert code == EXIT_OK, err
    assert "nothing to compare it to" in out


def test_timeline_reports_the_version_a_node_was_missing_from(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An absence keeps its position (D13), which is what tells a deleted node
    from a renamed one. `net_revenue` is absent from v1, v2 and v5."""
    code, out, err = run(capsys, "timeline", *EVOLUTION, "--node", "metric.net_revenue")

    assert code == EXIT_OK, err
    rows = [line.split()[-1] for line in out.splitlines() if "evolution_v" in line and " " in line]
    assert rows[:5] == ["absent", "absent", "present", "present", "absent"]


def test_timeline_refuses_a_node_no_version_carries(capsys: pytest.CaptureFixture[str]) -> None:
    """D7, decided for the command: absent from *some* versions is the answer,
    absent from all of them is a spelling to retype.

    The refusal offers no did-you-mean and says where one can be had. That is
    the cost of N graphs rather than one: building suggestions here means
    compiling every version twice, which is the cost §9 already names as the
    feature's main risk.
    """
    code, out, err = run(capsys, "timeline", *EVOLUTION, "--node", "metric.nope")

    assert code == EXIT_REFUSED
    assert "in any of the 5 version(s)" in err
    assert "bloomery lineage" in err
    assert "did you mean" not in err


def test_a_facet_value_with_a_newline_stays_one_row() -> None:
    """A metric's `expr:` written as a YAML block scalar reaches the renderer
    carrying newlines, and a table cell is one line.

    Passed through, one facet emits three rows *and* the column widths are
    computed with `len` over the whole cell — so every other row is padded to
    the longest embedded line and the table stops being a table. Fixed in
    `_table` rather than in this renderer: the cell is shared by every command
    that prints one.
    """
    walk = bloomery.Timeline(
        node="metric.x",
        entries=(
            bloomery.TimelineEntry(label="a", present=True),
            bloomery.TimelineEntry(label="b", present=True),
        ),
        changes=(
            bloomery.TimelineChange(
                node="metric.x",
                before="a",
                after="b",
                matched_by=bloomery.MatchedBy.NAME,
                facets=(
                    bloomery.FacetDelta(
                        bloomery.Facet.BODY, "expr", "CASE\n  WHEN paid THEN amount\nEND", "amount"
                    ),
                    bloomery.FacetDelta(bloomery.Facet.GRAIN, "grain", "order", "order_item"),
                ),
            ),
        ),
    )

    printed = render.render_timeline(walk)
    facet_rows = [line for line in printed.splitlines() if line.startswith("      ")]

    assert len(facet_rows) == 2, printed
    assert "CASE WHEN paid THEN amount END" in printed
    # The second row is padded to the first cell's *collapsed* width, not to
    # the width of a line that no longer exists.
    assert "grain  grain  order                           ->  order_item" in printed


def test_every_line_the_timeline_renders_is_one_line() -> None:
    """The heading and the boundary line are built outside `_table`, so
    flattening the cells did not cover them.

    Not hypothetical for the labels: a directory name may contain a newline
    and the command passes the path through verbatim (D1), so
    `bloomery timeline $'q1\nq2' …` reaches this. `matched_by` is deliberately
    not flattened — it is a two-member enum, and a guard against a value the
    type cannot hold is a guard nothing can reach.
    """
    walk = bloomery.Timeline(
        node="metric.a\nmetric.b",
        entries=(
            bloomery.TimelineEntry(label="q1\nq2", present=True),
            bloomery.TimelineEntry(label="q3", present=True),
        ),
        changes=(
            bloomery.TimelineChange(
                node="order.x\ny",
                before="q1\nq2",
                after="q3",
                matched_by=bloomery.MatchedBy.NAME,
                facets=(bloomery.FacetDelta(bloomery.Facet.GRAIN, "grain", "a", "b"),),
            ),
        ),
    )

    printed = render.render_timeline(walk)

    # One heading, one blank, two entries, one blank, one boundary, one facet.
    assert len(printed.splitlines()) == 7, printed
    assert printed.startswith("metric.a metric.b  (2 versions, 1 change)")
    assert "  q1 q2 -> q3  order.x y  (name)" in printed


def test_a_table_cell_without_a_newline_is_untouched() -> None:
    """Only a cell carrying a line break is collapsed. Folding every run of
    spaces would move the bytes of callers that have no defect, and a renderer
    whose output moves for someone else's fix is a golden diff nobody can
    explain."""
    assert render._table([("a  b", "c")]) == ["  a  b  c"]  # noqa: SLF001


def test_rendering_a_timeline_of_absences_says_so() -> None:
    """`render_timeline` is public and the command refuses this case before
    reaching it, so the branch is reachable only here — which is why it is
    tested here rather than marked unreachable.

    "Nothing moved" would be a wrong answer about a node that was never
    present, and the three no-change reasons are three different facts.
    """
    walk = bloomery.Timeline(
        node="metric.nope",
        entries=(
            bloomery.TimelineEntry(label="a", present=False),
            bloomery.TimelineEntry(label="b", present=False),
        ),
        changes=(),
    )

    printed = render.render_timeline(walk)

    assert "this node is in none of these versions" in printed
    assert "no definition change" not in printed


def test_timeline_reports_boundaries_in_version_order_not_node_order() -> None:
    """The value's ordering is version order first, node within a boundary
    (S-0074/the-value), and the rendering must not re-sort it.

    Pinned because sorting every change by node reads as tidier and passes a
    test that only asks which nodes appear: v3's two changes bracket v1's when
    the node is the key, which puts a later boundary above an earlier one and
    makes the output a list of nodes rather than a history.
    """
    history = [
        bloomery.SpecVersion(label=directory, project=project, catalog=catalog)
        for directory in EVOLUTION
        for project, catalog in [_load_version(directory)]
    ]
    printed = render.render_timeline(bloomery.timeline(history, "metric.gross_revenue"))
    # A boundary line is indented two spaces; a facet row is indented six and
    # carries an arrow of its own, which is why the indent rather than the
    # arrow is what selects here.
    boundaries = [
        line.strip()
        for line in printed.splitlines()
        if line.startswith("  ") and not line.startswith("   ") and " -> " in line
    ]

    assert [Path(line.split()[0]).name for line in boundaries] == [
        "evolution_v1",
        "evolution_v3",
        "evolution_v3",
    ]
    # Within the one boundary that carries two, the node is the key.
    assert boundaries[1].split()[3] < boundaries[2].split()[3]


def test_timeline_reads_one_catalog_for_every_version(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`--catalog` points every version at one shared catalog, which is the
    shape a history of directories usually has: the specs evolve and the
    vertical does not.

    Pinned because the fixtures each carry their own `catalog.yaml`, so a
    command that ignored the flag entirely answered identically on every other
    test here (`logs/T-0046.md`).
    """
    shared = tmp_path / "shared.yaml"
    shared.write_text(
        (FIXTURES / "evolution_v1" / "catalog.yaml").read_text(encoding="utf-8"), encoding="utf-8"
    )

    stripped = []
    for step, source in enumerate(EVOLUTION[:2]):
        into = tmp_path / f"v{step}"
        into.mkdir()
        for document in Path(source).glob("*.yaml"):
            if document.name != "catalog.yaml":
                (into / document.name).write_text(document.read_text(encoding="utf-8"), encoding="utf-8")
        stripped.append(str(into))

    code, out, err = run(capsys, "timeline", *stripped, "--node", "metric.gross_revenue")
    assert code == EXIT_REFUSED, "without a catalog these versions do not compile"

    code, out, err = run(
        capsys, "timeline", *stripped, "--catalog", str(shared), "--node", "metric.gross_revenue"
    )
    assert code == EXIT_OK, err
    assert "order_item.unit_price" in out


def test_timeline_json_is_the_whole_value(capsys: pytest.CaptureFixture[str]) -> None:
    """The JSON is the value the Python call returns, converted the same way —
    not a payload assembled beside it (S-0037/D-4).

    Held against `Timeline`'s own fields so that a field added there and not
    emitted fails here rather than being dropped silently, and against the
    `facets` a change carries, which is the half a UI reads (S-0074/D-14).
    """
    payload = _json(
        capsys, "timeline", *EVOLUTION, "--node", "metric.gross_revenue", "--format", "json"
    )
    assert isinstance(payload, dict)

    history = [
        bloomery.SpecVersion(label=directory, project=project, catalog=catalog)
        for directory in EVOLUTION
        for project, catalog in [_load_version(directory)]
    ]

    assert payload == as_json_value(bloomery.timeline(history, "metric.gross_revenue"))
    assert {field.name for field in dataclasses.fields(bloomery.Timeline)} <= set(payload)
    assert payload["changes"][0]["facets"], "a change carries its facets, which is what P2 added"


def _load_version(directory: str) -> tuple[bloomery.Project, bloomery.Catalog | None]:
    sources, catalog_text = io.read_spec_directory(directory)
    return (
        bloomery.load_project(sources),
        bloomery.load_catalog(catalog_text) if catalog_text is not None else None,
    )


def test_the_timeline_renders_what_a_change_reaches() -> None:
    """S-0069/the-command-surface's sinks reach the human output.

    Below the facets, not above: a reader's first question is what moved and
    the second is who it reaches, and a sink list printed first buries the
    delta. Absent entirely when nothing is reached, rather than an empty
    `reaches` line that reads as a walk that failed.
    """

    def _walk(reaches: tuple[str, ...]) -> bloomery.Timeline:
        return bloomery.Timeline(
            node="metric.x",
            entries=(
                bloomery.TimelineEntry(label="a", present=True),
                bloomery.TimelineEntry(label="b", present=True),
            ),
            changes=(
                bloomery.TimelineChange(
                    node="metric.x",
                    before="a",
                    after="b",
                    matched_by=bloomery.MatchedBy.NAME,
                    facets=(bloomery.FacetDelta(bloomery.Facet.GRAIN, "grain", "order", "item"),),
                    reaches=reaches,
                ),
            ),
        )

    printed = render.render_timeline(_walk(("exposure.board", "mart.orders")))
    lines = printed.splitlines()

    assert "      reaches  exposure.board, mart.orders" in lines
    # After the facet row, which is the ordering claim.
    assert lines.index("      reaches  exposure.board, mart.orders") > next(
        i for i, line in enumerate(lines) if line.strip().startswith("grain")
    )
    # And absent, not empty, when there is nothing to name.
    assert "reaches" not in render.render_timeline(_walk(()))


def test_a_reached_node_id_carrying_a_newline_stays_on_one_line() -> None:
    """Every other id this renderer prints is flattened, and these arrive from
    the same graph. Asserted rather than assumed, because the sink line is
    built outside `_table` like the two above it and would otherwise be the
    one place a multi-line value escapes."""

    walk = bloomery.Timeline(
        node="metric.x",
        entries=(bloomery.TimelineEntry(label="a", present=True),),
        changes=(
            bloomery.TimelineChange(
                node="metric.x",
                before="a",
                after="b",
                matched_by=bloomery.MatchedBy.NAME,
                facets=(bloomery.FacetDelta(bloomery.Facet.GRAIN, "grain", "order", "item"),),
                reaches=("exposure.two\nlines",),
            ),
        ),
    )

    printed = render.render_timeline(walk)

    assert "\n" in printed  # it is a multi-line document
    assert [line for line in printed.splitlines() if "reaches" in line] == [
        "      reaches  exposure.two lines"
    ]


# ....................... #
# `bloomery import` (S-0075/the-command) — the one command that produces specs


def _manifest_file(tmp_path: Path, models: list[dict[str, object]]) -> str:
    path = tmp_path / "semantic_manifest.json"
    path.write_text(
        json.dumps(
            {
                "semantic_models": models,
                "metrics": [],
                "project_configuration": {"time_spine_table_configurations": []},
                "interpreted_apis": [],
                "saved_queries": [],
                "semantic_version": None,
            }
        ), encoding="utf-8"
    )
    return str(path)


def _semantic_model(name: str, entities: list[dict[str, object]]) -> dict[str, object]:
    return {
        "name": name,
        "node_relation": {"alias": name, "schema_name": "analytics"},
        "entities": entities,
        "measures": [],
        "dimensions": [],
    }


#: The columns are ones `ecom_basic` really declares — `order_item.order_id`
#: and `order.customer_id` — because the importer refuses a join on a column the
#: mapped entity does not have, which is the whole point of it reading the
#: project at all.
_PAIR = [
    _semantic_model("order_items", [{"name": "cust", "type": "foreign", "expr": "order_id"}]),
    _semantic_model("customers", [{"name": "cust", "type": "primary", "expr": "customer_id"}]),
]


def test_import_prints_a_block_and_writes_nothing(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The whole command. It is the only one in this CLI whose output is
    *input* — the author pastes it into the entity-model document they already
    have — so what it prints has to be pasteable, and the directory it read has
    to come back unchanged."""

    artifact = _manifest_file(tmp_path, _PAIR)
    before = sorted(path.name for path in Path(ECOM).iterdir())

    code, out, err = run(
        capsys,
        "import",
        "metricflow",
        artifact,
        ECOM,
        "--entity",
        "order_items=order_item",
        "--entity",
        "customers=order",
    )

    assert code == EXIT_OK, err
    assert out.startswith("relationships:\n")
    assert "  - name: order_item__order\n" in out
    assert "imported_from: metricflow:" in out
    assert sorted(path.name for path in Path(ECOM).iterdir()) == before


def test_import_refuses_an_artifact_it_cannot_map(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Exit 1, the code that means bloomery read the input and said no — and
    not 3, which would claim the refusal is a defect in bloomery."""

    artifact = _manifest_file(tmp_path, _PAIR)

    code, out, err = run(capsys, "import", "metricflow", artifact, ECOM)

    assert code == EXIT_REFUSED
    assert out == ""
    assert "--entity order_items=<entity>" in err


def test_import_refuses_a_malformed_entity_flag_as_usage(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Exit 2: the invocation is wrong, not the specs. A flag argparse accepted
    as a string and this command cannot use is exactly what `_Usage` is for."""

    artifact = _manifest_file(tmp_path, _PAIR)

    code, _out, err = run(capsys, "import", "metricflow", artifact, ECOM, "--entity", "order_item")

    assert code == EXIT_USAGE
    assert "expected 'model=entity'" in err


def test_import_refuses_one_model_mapped_twice(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Neither answer — first wins, last wins — can be given silently: a caller
    who wrote two mappings for one model believes something about which
    applies."""

    artifact = _manifest_file(tmp_path, _PAIR)

    code, _out, err = run(
        capsys,
        "import",
        "metricflow",
        artifact,
        ECOM,
        "--entity",
        "order_items=order_item",
        "--entity",
        "order_items=order",
    )

    assert code == EXIT_USAGE
    assert "mapped twice" in err


def test_import_prints_nothing_when_the_project_already_says_it_all(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Not a refusal: two statements that agree are not a contradiction
    (S-0057/D-4), and there is genuinely nothing to paste."""

    artifact = _manifest_file(
        tmp_path,
        [
            _semantic_model(
                "order_items", [{"name": "order", "type": "foreign", "expr": "order_id"}]
            ),
            _semantic_model("orders", [{"name": "order", "type": "primary", "expr": "order_id"}]),
        ],
    )

    code, out, err = run(
        capsys,
        "import",
        "metricflow",
        artifact,
        ECOM,
        "--entity",
        "order_items=order_item",
        "--entity",
        "orders=order",
    )

    assert code == EXIT_OK, err
    assert out == ""


def test_import_refuses_a_format_it_has_no_importer_for(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """`dbt` is the spelling a reader will try first, and S-0075 row 2 is why
    it is not here: a `relationships` test states referential integrity and
    never cardinality. argparse refuses it by exit code rather than this
    command discovering it later."""

    artifact = _manifest_file(tmp_path, _PAIR)

    code, _out, err = run(capsys, "import", "dbt", artifact, ECOM)

    assert code == EXIT_USAGE
    assert "metricflow" in err


def test_import_offers_no_catalog_flag(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """Every other spec-reading command takes `--catalog`; this one must not.

    It reads relationships, and a catalog carries canonical field definitions —
    so the flag would parse, load a file and change nothing anyone could
    observe. A flag with no effect is one a reader spends time on and then
    passes in a script that needs it to matter.
    """

    artifact = _manifest_file(tmp_path, _PAIR)

    code, _out, err = run(
        capsys, "import", "metricflow", artifact, ECOM, "--catalog", str(tmp_path / "nope.yaml")
    )

    assert code == EXIT_USAGE
    assert "unrecognized arguments" in err or "--catalog" in err


def test_import_reports_a_bad_flag_even_when_the_specs_are_also_broken(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The invocation is checked before the files are read.

    Parsed the other way round, the spec's refusal answered first and the
    command exited 1 — telling the caller their project was wrong when what was
    wrong was the flag they typed.
    """

    artifact = _manifest_file(tmp_path, _PAIR)
    broken = tmp_path / "broken"
    broken.mkdir()
    (broken / "entity_model.yaml").write_text("spec_version: 1\nentities: {\n", encoding="utf-8")

    code, _out, err = run(
        capsys, "import", "metricflow", artifact, str(broken), "--entity", "oops"
    )

    assert code == EXIT_USAGE
    assert "expected 'model=entity'" in err


# ....................... #
# Composing across projects — `--emit-ir` and `--upstream` (S-0002/D-2, S-0002/D-8)


DOWNSTREAM = str(FIXTURES / "cross_project" / "downstream")


def _emit_ir(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> Path:
    """The upstream's IR on disk, written by the command a caller would run."""
    destination = tmp_path / "ir" / "platform.json"
    code, _out, err = run(capsys, "compile", ECOM, "--emit-ir", str(destination))
    assert code == EXIT_OK, err

    return destination


def test_emit_ir_writes_the_ir_the_api_builds(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    project, catalog = load_fixture("ecom_basic")
    destination = _emit_ir(capsys, tmp_path)

    assert destination.read_text(encoding="utf-8") == ir_json(build_project_ir(project, catalog=catalog))


def test_compile_reads_back_an_upstream_it_wrote_a_moment_earlier(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The end-to-end composition, as the how-to spells it.

    The assertion is the *artifacts*, not the exit code: what the command
    passes through has to be the value a Python caller passes, or the resolver,
    the guardrails and the fingerprint are reading something else (S-0002/D-2).
    """
    written = _emit_ir(capsys, tmp_path)
    expected = compile_project(
        load_project(fixture_sources("cross_project/downstream")),
        target=Target.DBT,
        dialect="duckdb",
        upstream={"platform": ir_from_json(written.read_text(encoding="utf-8"))},
    )

    out_dir = tmp_path / "downstream"
    code, _out, err = run(
        capsys,
        "compile",
        DOWNSTREAM,
        "--target",
        "dbt",
        "--upstream",
        f"platform={written}",
        "--out",
        str(out_dir),
    )

    assert code == EXIT_OK, err
    for artifact in expected:
        assert (out_dir / artifact.path).read_text(encoding="utf-8") == artifact.content
    assert "ecom_platform" in (out_dir / "dependencies.yml").read_text(encoding="utf-8")


def test_the_same_project_without_the_upstream_is_refused(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The gap `--upstream` closes, pinned: an imports document with nothing
    # passed is `UnknownUpstream`, and the CLI could hand over nothing at all.
    code, _out, err = run(capsys, "compile", DOWNSTREAM)

    assert code == EXIT_REFUSED
    assert "which this compile was not given" in err


def test_a_malformed_upstream_pair_is_a_usage_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code, _out, err = run(capsys, "compile", DOWNSTREAM, "--upstream", "platform.json")

    assert code == EXIT_USAGE
    assert "expected 'alias=path'" in err


def test_an_alias_given_twice_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    written = _emit_ir(capsys, tmp_path)

    code, _out, err = run(
        capsys,
        "compile",
        DOWNSTREAM,
        "--upstream",
        f"platform={written}",
        "--upstream",
        f"platform={written}",
    )

    assert code == EXIT_USAGE
    assert "is given twice" in err


def test_an_upstream_path_that_is_not_there_is_a_usage_error(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    # The path is the caller's and bloomery reads what it is handed (D8): a
    # path that is not there is the invocation being wrong, not the spec.
    missing = tmp_path / "nowhere.json"

    code, _out, err = run(capsys, "compile", DOWNSTREAM, "--upstream", f"platform={missing}")

    assert code == EXIT_USAGE
    assert "not a file" in err


def test_the_replay_scope_renders_in_plan_order_numbered() -> None:
    """The replay scope is ordered parents first, not by name, so the table
    keeps the plan's order and numbers it (S-0084/D-4)."""
    rendered = render_plan(
        Plan(
            changes=(
                Change(
                    entity="parent",
                    subject="quality:amount_positive",
                    change_class=ChangeClass.RESTATING,
                    detail="rule relaxed",
                ),
            ),
            backfill_scope=BackfillScope(entities=("kept", "parent"), restates_history=True),
            downstream_impact=(),
            replay_scope=ReplayScope(entities=("parent", "child")),
        )
    )
    assert "Quarantine replay scope (in order, parents first)" in rendered
    assert "  1.  parent" in rendered
    assert "  2.  child" in rendered
    assert "kept" in rendered


# ....................... #
# plan names the dbt full refresh (S-0086/D-10)


def test_plan_names_the_dbt_full_refresh_in_text_and_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sides = []
    for step in (1, 2):
        side = tmp_path / f"v{step}"
        side.mkdir()
        for path in (FIXTURES / f"evolution_v{step}").glob("*.yaml"):
            text = path.read_text(encoding="utf-8")
            if path.name == "entity_model.yaml":
                text = text.replace(
                    "    scd: type1\n", "    scd: type1\n    materialization: incremental_by_key\n"
                )
            (side / path.name).write_text(text, encoding="utf-8")
        sides.append(str(side))
    refresh = "dbt build --full-refresh -s order_item`"

    code, out, err = run(capsys, "plan", *sides)
    assert code == EXIT_OK, err
    assert refresh in out

    payload = _json(capsys, "plan", *sides, "--format", "json")
    (added,) = [c for c in payload["changes"] if c["subject"] == "field:discount"]  # type: ignore[index]
    assert added["change_class"] == "additive"
    # Beside the sentence rather than in it (S-0024/D-11).
    assert (added["detail"], added["action"], added["member"]) == ("field added", "added", "discount")
    assert added["advice"] == [["dbt", "run `dbt build --full-refresh -s order_item`"]]
