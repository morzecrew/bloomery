"""The command line: eight commands, each a shell over one public function
(S-0037/bloomery-cli-six-commands, S-0037/D-4–S-0037/D-6).

``bloomery compile|plan|resolve|check|lineage|explain|schema|fingerprint``.
Every command is
*read files → call the public API → write stdout or a directory*. None of them
adds logic: what they add is that the most useful thing bloomery knows — which
metrics are computable, and which specific leaf is missing for the ones that
are not — stops requiring a Python script to ask.

**Exit codes**, because a script has to be able to tell these apart:

* ``0`` — success.
* ``1`` — a refusal. A :class:`~bloomery.BloomeryError` is a *correct* outcome:
  bloomery looked at the spec and said no, with a reason. Conflating it with a
  crash is what makes a pipeline retry a spec error.
* ``2`` — a usage error: a path that is not there, a flag that is not a flag.
* ``3`` — an internal error: an exception no handler above claimed. That is a
  bug in bloomery, said so on stderr with the tracker's address; no traceback
  ever escapes as the interface. A broken pipe is none of these — the reader
  hanging up early is not an error at all, so ``bloomery schema | head``
  exits ``0`` quietly.

``--format json`` on ``plan``, ``resolve``, ``check``, ``lineage`` and
``explain`` emits the same values the Python API returns, so the CLI is not a
second, lossier surface (:mod:`bloomery.cli.serialize`).

``check`` is ``resolve``'s sibling rather than its replacement (S-0057/D-7):
one evaluation, one exit rule, two questions. ``resolve`` answers which metrics
are computable and what is missing for the rest; ``check`` answers whether what
the project declares holds, as a count per semantic surface and a refusal list.

**What is deliberately absent.** No ``run`` and no engine connection, ever
(D9) — ``explain`` prints SQL and the consumer executes it, which is what keeps
the test suite infrastructure-free and the library a compiler. No config file,
profile, or credentials. No scaffolding, watch mode or daemon: each implies
state or an opinion about project layout that bloomery does not hold.

Argument parsing is :mod:`argparse` and table rendering is hand-rolled — no new
runtime dependency (D6). Only :mod:`bloomery.cli.io` touches a filesystem
(D5/D12), and the import contract makes ``bloomery.cli`` the top layer, so no
library module can import any of this.
"""

from __future__ import annotations

import argparse
import dataclasses
import difflib
import json
import sys
import traceback
from datetime import datetime
from typing import TYPE_CHECKING, cast

from bloomery import (
    BloomeryError,
    Direction,
    Graph,
    LruManifestHydrator,
    MetricFlowPlanner,
    MetricRequest,
    Node,
    Op,
    RowPolicy,
    SpecEvidence,
    SpecKind,
    SpecVersion,
    Stage,
    Target,
    TimeGrain,
    __version__,
    all_spec_schemas,
    build_project_ir,
    compile_project,
    evaluate,
    lineage,
    load_catalog,
    load_project,
    node_labels,
    plan,
    project_fingerprint,
    resolve,
    spec_json_schema,
    timeline,
)
from bloomery.cli import io, render, serialize
from bloomery.dialects import get_dialect
from bloomery.emit import get_emitter
from bloomery.errors import EmitError, InvariantViolated, UnknownMember
from bloomery.imports import metricflow_relationships
from bloomery.imports import render as render_relationships
from bloomery.ir import ir_from_json, ir_json
from bloomery.naming import DefaultNaming
from bloomery.planner import parse_filter_json

if TYPE_CHECKING:
    from collections.abc import Mapping as AbcMapping
    from collections.abc import Sequence

    from bloomery import Catalog, Lineage, Project, ProjectIR

# ----------------------- #

__all__ = ["main"]

#: Success, refusal, usage error (§5.2), internal error. Named rather than
#: spelled inline so the docs page and the tests can cite the same constants.
EXIT_OK = 0
EXIT_REFUSED = 1
EXIT_USAGE = 2
EXIT_INTERNAL = 3


class _Usage(Exception):
    """A usage error raised after parsing — a value argparse accepted but that
    cannot be used (an unknown dialect spelling, a malformed ``--policy``).

    Separate from ``parser.error`` so it can be raised from a command body,
    where the parser is no longer in scope, and still exit ``2``.
    """


# ....................... #
# Loading — the same three lines every command starts with.


# ....................... #


def _load(directory: str, catalog_path: str | None) -> tuple[Project, Catalog | None]:
    """The two values every command starts from.

    Takes the two strings rather than the parsed namespace: ``plan`` loads two
    directories against one catalog and would otherwise have to fake a
    namespace, and a command whose parser forgot ``--catalog`` fails at the
    call site instead of silently loading without one.
    """
    sources, catalog_text = io.read_spec_directory(directory, catalog=catalog_path)
    catalog = load_catalog(catalog_text) if catalog_text is not None else None
    return load_project(sources), catalog


# ....................... #


def _load_ir(directory: str, catalog_path: str | None) -> ProjectIR:
    project, catalog = _load(directory, catalog_path)
    return build_project_ir(project, catalog=catalog)


# ....................... #


def _emit(payload: object, *, as_json: bool) -> None:
    """One place that writes to stdout, so every command agrees on the shape.

    JSON is indented and sorted: a CLI's JSON is read by people at least as
    often as by programs, and a sorted document diffs.
    """
    text = (
        json.dumps(payload, indent=2, sort_keys=True, cls=serialize.SpecEncoder)
        if as_json
        else str(payload)
    )
    sys.stdout.write(text + "\n")


# ....................... #
# Commands


# ....................... #


def _check_names(*, target: str | None = None, dialect: str | None = None) -> None:
    """Refuse a mistyped ``--target``/``--dialect`` as a usage error.

    Both resolve through the library, which raises :class:`EmitError` — so
    without this a typo came back as ``1``, the code that means "bloomery read
    your spec and said no", for a spec it never opened. A mistyped flag *value*
    is the invocation being wrong, which is what ``2`` is for, and it is the
    treatment ``--grain`` and ``--policy`` already get here.

    The registries are asked rather than a list written down: the target set is
    open (:func:`~bloomery.register_emitter`), so the library is the only thing
    that knows it, and its message already names what it does have.
    """

    try:
        if target is not None:
            get_emitter(target)
        if dialect is not None:
            get_dialect(dialect)
    except EmitError as exc:
        raise _Usage(str(exc)) from exc


# ....................... #


def _upstream_map(pairs: list[str] | None) -> dict[str, ProjectIR]:
    """``--upstream alias=path``, repeatable, as the compile's ``upstream=``.

    The path is read and nothing else is: no discovery, no registry, no lookup
    beside the spec directory (S-0002/D-8). The mapping is passed through
    unchanged, so the resolver, the guardrails and the fingerprint see exactly
    what a Python caller passes (S-0002/D-2) — this is a spelling of that
    argument, never a second way to reach an upstream.

    A mistyped pair and a repeated alias are usage errors, for the reason
    :func:`_entity_map` gives: the invocation is wrong, not the specs, and
    either answer to a repeated alias is a silent one.
    """
    upstream: dict[str, ProjectIR] = {}

    for pair in pairs or ():
        alias, separator, path = pair.partition("=")
        if not separator or not alias or not path:
            msg = f"--upstream {pair!r}: expected 'alias=path'"
            raise _Usage(msg)
        if alias in upstream:
            msg = f"--upstream: alias {alias!r} is given twice"
            raise _Usage(msg)
        upstream[alias] = ir_from_json(io.read_text(path))

    return upstream


# ....................... #


def _compile(arguments: argparse.Namespace) -> int:
    _check_names(target=arguments.target, dialect=arguments.dialect)
    # The flags before the files, as `import` does: an upstream this compile
    # cannot read is the invocation being wrong, answered before the specs.
    upstream = _upstream_map(arguments.upstream)
    project, catalog = _load(arguments.directory, arguments.catalog)
    artifacts = compile_project(
        project,
        target=arguments.target,
        dialect=arguments.dialect,
        catalog=catalog,
        upstream=upstream,
    )

    if arguments.emit_ir is not None:
        # Built a second time rather than returned by the compile: the public
        # signature hands back artifacts, and a refused project has written
        # nothing by the time we get here.
        ir = build_project_ir(project, catalog=catalog, upstream=upstream)
        # The path as the caller spelled it (S-0002/D-8), written through the
        # one module that touches a disk (S-0037/D-5): `write_files` roots a
        # relative name under a directory, and the empty name is that
        # directory itself — so the whole path goes on the left rather than a
        # path split being invented here, where `pathlib` is banned.
        io.write_files(arguments.emit_ir, {"": ir_json(ir)})

    if arguments.out is not None:
        written = io.write_files(
            arguments.out, {artifact.path: artifact.content for artifact in artifacts}
        )
        for path in written:
            sys.stdout.write(f"{path}\n")
        return EXIT_OK

    _emit(artifacts, as_json=True)

    return EXIT_OK


# ....................... #


def _plan(arguments: argparse.Namespace) -> int:
    """``bloomery plan`` — the migration report for two spec directories.

    Loads each side's `Project` rather than only its IR, because a node rename
    is invisible in an IR: S-0067/phasing (P-1) keeps the authored `id:` out of it, so
    the identity `plan()` needs travels beside the IR as a label map
    (`logs/T-0044.md`). A project that adopted no id passes two empty maps and
    gets exactly the report it got before.
    """
    old_project, old_catalog = _load(arguments.old, arguments.catalog)
    new_project, new_catalog = _load(arguments.new, arguments.catalog)
    result = plan(
        build_project_ir(old_project, catalog=old_catalog),
        build_project_ir(new_project, catalog=new_catalog),
        old_labels=node_labels(old_project, old_catalog),
        new_labels=node_labels(new_project, new_catalog),
    )

    if arguments.format == "json":
        _emit(result, as_json=True)
    else:
        _emit(render.render_plan(result), as_json=False)

    return EXIT_OK


# ....................... #


def _resolve(arguments: argparse.Namespace) -> int:
    """``bloomery resolve`` — reachability *and* refusals (S-0039/D-8).

    Re-pointed from :func:`~bloomery.resolve` to :func:`~bloomery.evaluate`,
    which is a strict gain for the one caller who matters here: a spec author
    mid-draft. Before, a spec that refused anywhere printed nothing and exited
    ``1`` with a message; now it prints how far analysis got, what was
    reachable at that point, and every refusal with its source path — and still
    exits ``1``, because the spec is still refused and a pipeline branching on
    the code must not start treating it as fine.

    **One project shape changes answer**: a spec wiring a ``steps:`` document
    now reports the unwired step instead of printing reachability. No registry
    is passed — the CLI offers no ``--steps``, because a ``StepRegistry`` is a
    caller-assembled compile input (S-0034/purity-the-registry-is-a-compile-input) — and ``resolve()`` never
    looked at steps at all, so it answered as though the wiring were not there.
    ``compile`` on the same project already refuses for the same reason; this
    makes the two agree rather than having the cheaper command quietly answer a
    question about a project the expensive one will not build.
    """
    project, catalog = _load(arguments.directory, arguments.catalog)
    evidence = evaluate(project, catalog=catalog)

    if arguments.format == "json":
        _emit(evidence, as_json=True)
    else:
        _emit(render.render_evidence(evidence), as_json=False)

    return _evidence_exit(evidence)


# ....................... #


def _evidence_exit(evidence: SpecEvidence) -> int:
    """The one exit rule ``resolve`` and ``check`` both return.

    Shared rather than spelled twice, and the reason is S-0057/D-7: the row's
    objection to a second command is that two commands which mostly agree is
    its own defect. They cannot *stop* agreeing about the exit code if there is
    one rule — and a divergence here is the expensive kind, because a gate that
    passes what the other command refuses is discovered by a wrong number in
    production rather than by a failing test.

    ``COMPLETE`` and not ``not evidence.refusals``: the two coincide today, and
    the stage is the one that stays true. A refusal is *why* the pipeline
    stopped; the stage is *that* it stopped, and a future stage that ends
    analysis without collecting a refusal would silently pass the second form.
    """

    return EXIT_OK if evidence.stage_reached is Stage.COMPLETE else EXIT_REFUSED


# ....................... #


def _check(arguments: argparse.Namespace) -> int:
    """``bloomery check`` — the CI gate (S-0057/phasing (P-1)).

    Load, resolve, semantic type-check, prove the static invariants, report.
    **No emission, no warehouse, no credentials, no network** (D1) — which is
    not a property this command establishes but one it inherits: compilation is
    already pure under S-0020, and :func:`~bloomery.evaluate` runs the same
    stages ``resolve`` does and stops before any target is asked for anything.

    A separate command from ``resolve`` rather than an exit contract grown onto
    it (D7, settled in ``logs/T-0030.md``). The exit behaviour is identical **by
    construction** — both read ``stage_reached`` off one ``SpecEvidence``, so
    there is no second contract that can drift from the first — and what differs
    is the question each answers and therefore what each prints.

    **What does not fail this command**: an unreachable metric, and an open
    decision. Neither is a refusal — the pipeline reported them and carried on
    to ``COMPLETE`` — and a gate that failed on either would refuse every
    project mid-build, which is the state a draft is supposed to pass through.
    Both are logged as unlisted decisions in the same log, because §3 settles
    the exit code against refusals and says nothing about these.
    """

    project, catalog = _load(arguments.directory, arguments.catalog)
    evidence = evaluate(project, catalog=catalog)

    if arguments.format == "json":
        _emit(evidence, as_json=True)
    else:
        _emit(render.render_check(evidence), as_json=False)

    return _evidence_exit(evidence)


# ....................... #


def _lineage(arguments: argparse.Namespace) -> int:
    """``bloomery lineage`` — where a node comes from, or what it feeds.

    Reads the graph off the `Resolution` rather than rebuilding it (S-0048
    D2), so the answer describes the same graph the reachability report did.
    """
    project, catalog = _load(arguments.directory, arguments.catalog)
    resolution = resolve(project, catalog)
    root = _find_node(resolution.graph, arguments.node)
    walk = lineage(
        resolution.graph,
        root,
        Direction(arguments.direction),
        max_depth=arguments.max_depth,
    )
    labels = node_labels(project, catalog)

    if arguments.format == "json":
        _emit(_lineage_payload(walk, labels), as_json=True)
    else:
        _emit(render.render_lineage(walk, labels), as_json=False)

    return EXIT_OK


# ....................... #


def _lineage_payload(walk: Lineage, labels: AbcMapping[str, str]) -> dict[str, object]:
    """The walk as JSON, plus the labels (S-0067/display).

    Every field of :class:`~bloomery.Lineage` under the key it already had, and
    one more: a script that keyed on ``nodes[i].name`` before keeps working,
    and one that wants to *show* a node now has the name to show. Built field
    by field rather than by dumping the value and merging, so
    ``test_the_lineage_payload_is_the_whole_walk`` can hold this against
    ``Lineage``'s own fields and fail when one is added rather than dropping it
    silently.

    ``labels`` is empty for a project that adopted no id, and an empty object
    is the honest answer there: every node id is already its name.
    """

    return {
        "root": walk.root,
        "direction": walk.direction,
        "nodes": walk.nodes,
        "edges": walk.edges,
        "truncated": walk.truncated,
        "labels": dict(labels),
    }


# ....................... #


def _timeline(arguments: argparse.Namespace) -> int:
    """``bloomery timeline`` — how one node has changed across N spec sets.

    The directories are positional and in the order given, exactly as ``plan``
    takes two (S-0074/D-6), and **the label of each version is the directory
    string as typed**. Nothing parses it (D1): a reader who wants a
    chronological order names their directories so that one falls out, which is
    what D10's recommended label spelling is for.

    **No ``--steps``**, for the reason ``resolve`` gives: a ``StepRegistry`` is
    a caller-assembled compile input (S-0034/purity-the-registry-is-a-compile-input), so a project wiring a
    ``steps:`` document is refused here exactly as ``compile`` refuses it. The
    Python API takes one per version and is where such a history is walked.

    Every version is compiled, so this costs what the history is long — the one
    cost S-0074/risks names, landing on the caller who is also the only party
    able to choose the resolution they need.
    """
    history = [
        SpecVersion(label=directory, project=project, catalog=catalog)
        for directory in arguments.directories
        for project, catalog in [_load(directory, arguments.catalog)]
    ]
    walk = timeline(history, arguments.node)

    if not any(entry.present for entry in walk.entries):
        # D7, decided for the command and not for `timeline()` itself: a node
        # absent from *some* versions is the answer, and absent from all of
        # them is a spelling the reader should retype. No did-you-mean —
        # suggestions need a graph and this has one per version, so offering
        # them means compiling everything twice or calling one version's
        # spellings the project's. See `logs/T-0046.md`.
        msg = (
            f"no node named {arguments.node!r} in any of the"
            f" {len(walk.entries)} version(s) given. Node ids differ between versions when a"
            " project adopts an `id:`, so ask by the spelling the version you care about"
            " uses — `bloomery lineage <dir> --node ...` on one directory names the nodes"
            " it has"
        )
        raise UnknownMember(msg)

    if arguments.format == "json":
        # The whole value, not a payload built beside it: `SpecEncoder`
        # converts a frozen dataclass structurally, so every field `Timeline`
        # grows reaches a consumer without this function naming it.
        _emit(walk, as_json=True)
    else:
        _emit(render.render_timeline(walk), as_json=False)

    return EXIT_OK


# ....................... #


def _find_node(graph: Graph, wanted: str) -> Node:
    """The node named ``wanted``, or a refusal that helps the reader retype it.

    Node ids are long, dotted and easy to mistype, and the graph holding the
    right spelling is already in hand — so "not found" alone would be withholding
    the answer (S-0048/cli). Suggestions come from ``difflib`` at a fixed
    cutoff and are capped, which keeps the message both useful and *bounded*: a
    two-thousand-node graph must not print two thousand guesses, and the same
    spec must print the same bytes (S-0020). See ``logs/T-0006.md`` D-028.

    Where nothing is close enough, the fallback names the id *kinds* present.
    A reader who mistyped the scheme rather than the name learns the scheme —
    entity fields carry no prefix, everything else does.

    **An id can name two nodes**, and that is refused rather than resolved by
    picking. Entity-field ids carry no kind prefix, so an entity named
    ``metric`` with a field ``revenue`` produces ``metric.revenue`` and so does
    a metric named ``revenue``; the graph holds both, and this function is
    handed one string. Returning the first would walk one of two lineages with
    nothing in the output saying which — a silently wrong answer to a question
    that has two right ones. The refusal names both kinds, so a reader learns
    what their project collided rather than that their spelling was wrong.
    """
    matches = [node for node in graph.nodes if node.name == wanted]

    if len(matches) == 1:
        return matches[0]

    if matches:
        collided = ", ".join(sorted(node.kind.value for node in matches))
        msg = (
            f"{wanted!r} names {len(matches)} nodes in this project's dependency graph,"
            f" of kinds {collided}. An entity field is spelled '<entity>.<field>' with no"
            " kind prefix, so its id can collide with another kind's — rename the"
            " entity, the field, or whatever it collided with to walk this lineage"
        )
        raise UnknownMember(msg)

    names = [node.name for node in graph.nodes]
    close = difflib.get_close_matches(wanted, names, n=5, cutoff=0.6)
    kinds = sorted({node.kind.value for node in graph.nodes})

    if close:
        hint = "did you mean: " + ", ".join(close)
    elif not kinds:
        # A draft spec — an entity model with no mappings loads, resolves, and
        # has no nodes at all. Joining an empty kind list printed "of kinds  —",
        # which reads as a bug in bloomery rather than a fact about the project.
        hint = (
            "this project's dependency graph is empty — nothing maps a source"
            " into an entity yet, so there is no lineage to walk"
        )
    else:
        hint = (
            f"this project has no node by that name; its ids are of kinds {', '.join(kinds)}"
            " — an entity field is spelled '<entity>.<field>' with no prefix, and every"
            " other kind carries one"
        )

    msg = f"no node named {wanted!r} in this project's dependency graph. {hint}"
    raise UnknownMember(msg)


# ....................... #


def _parse_policy(spelling: str | None) -> RowPolicy | None:
    """``--policy 'region eq EU'`` → a :class:`~bloomery.RowPolicy`.

    Three whitespace-separated tokens, the last comma-split for the multi-value
    operators. S-0037 (§10) question 2, answered yes: making row scoping
    inspectable without Python is most of its debugging value, and
    :class:`~bloomery.RowPolicy` is a plain dimension/operator/value triple, so
    exposing it puts nothing on the surface that the public type does not
    already carry.

    The spelling stays neutral for the reason the type is: deciding *whose*
    policy applies is upstream work bloomery must not know about. This flag
    takes a filter, not an identity, and nothing about a caller reaches it.
    """

    if spelling is None:
        return None

    parts = spelling.split(maxsplit=2)

    if len(parts) != 3:
        msg = f"--policy takes 'dimension op value', got {spelling!r}"
        raise _Usage(msg)

    dimension, operator, raw = parts

    try:
        op = Op(operator)
    except ValueError as exc:
        known = ", ".join(sorted(member.value for member in Op))
        msg = f"--policy operator {operator!r} is not one of: {known}"
        raise _Usage(msg) from exc

    value = tuple(raw.split(",")) if op in (Op.IN, Op.NOT_IN) else raw
    return RowPolicy(dimension=dimension, op=op, value=value)


# ....................... #


def _parse_where(payload: str | None) -> AbcMapping[str, object] | None:
    """``--where`` as a filter document, or a usage error naming the problem.

    ``json.loads`` raises ``JSONDecodeError``, which nothing above catches — so
    without this a mistyped quote exits on a traceback rather than on the ``2``
    a script branches on. A well-formed JSON value that is not an object is the
    same kind of mistake and gets the same code.

    The refusals *inside* the document are a different thing and stay
    refusals: ``$regex`` is a reviewed decision (S-0032), not a typo.
    """

    if payload is None:
        return None

    try:
        document: object = json.loads(payload)
    except json.JSONDecodeError as exc:
        msg = f"--where is not valid JSON: {exc}"
        raise _Usage(msg) from exc

    if not isinstance(document, dict):
        msg = f"--where takes a JSON object, got {type(document).__name__}"
        raise _Usage(msg)

    return cast("AbcMapping[str, object]", document)


# ....................... #


def _parse_grain(spelling: str | None) -> TimeGrain | None:
    """``--grain`` as a :class:`~bloomery.TimeGrain`, or a usage error listing
    the six. Not ``choices=`` on the parser, so the message can name the flag
    the same way the other value checks here do."""

    if spelling is None:
        return None

    try:
        return TimeGrain(spelling)
    except ValueError as exc:
        known = ", ".join(member.value for member in TimeGrain)
        msg = f"--grain {spelling!r} is not one of: {known}"
        raise _Usage(msg) from exc


def _parse_valid_at(spelling: str | None) -> datetime | None:
    """``--valid-at`` as a datetime, or a usage error (S-0100/D-15). A bare
    ISO date reads as the start of that day, as ``valid_at=date(...)`` does;
    an offset is kept for the request to normalize to UTC."""

    if spelling is None:
        return None

    try:
        return datetime.fromisoformat(spelling)
    except ValueError as exc:
        msg = f"--valid-at {spelling!r} is not an ISO 8601 date or datetime, e.g. 2024-06-01"
        raise _Usage(msg) from exc


def _parse_built_by(spelling: str | None) -> Target | None:
    """``--built-by`` as the target that built the warehouse a ``--valid-at``
    request reads history from (S-0100/D-5), or a usage error naming the two."""

    if spelling is None:
        return None

    if spelling not in (Target.SQLMESH.value, Target.DBT.value):
        msg = f"--built-by {spelling!r} is not one of: {Target.SQLMESH.value}, {Target.DBT.value}"
        raise _Usage(msg)

    return Target(spelling)


# ....................... #


def _explain(arguments: argparse.Namespace) -> int:
    # Every flag is checked before the project is loaded. Both orders are
    # correct and one is kinder: a mistyped `--grain` is free to detect, while
    # loading is the slow part, and when the spec is *also* broken the reader
    # needs the invocation fixed first — a refusal about a spec they cannot
    # reach yet is not the next thing they should do.
    _check_names(dialect=arguments.dialect)
    where = _parse_where(arguments.where)
    policy = _parse_policy(arguments.policy)
    valid_at = _parse_valid_at(arguments.valid_at)
    built_by = _parse_built_by(arguments.built_by)
    if valid_at is not None and built_by is None:
        msg = (
            "--valid-at needs --built-by sqlmesh or dbt: the two keep type2 history in "
            "different relations, and the CLI reads no warehouse to tell which built yours"
        )
        raise _Usage(msg)
    request = MetricRequest(
        metrics=tuple(arguments.metrics.split(",")),
        dimensions=tuple(arguments.by.split(",")) if arguments.by else (),
        filters=parse_filter_json(where) if where is not None else (),
        time_grain=_parse_grain(arguments.grain),
        limit=arguments.limit,
        valid_at=valid_at,
    )
    ir = _load_ir(arguments.directory, arguments.catalog)
    naming = DefaultNaming()
    planner = MetricFlowPlanner(LruManifestHydrator(naming), naming=naming, built_by=built_by)
    query = planner.plan(ir, request, dialect=arguments.dialect, policy=policy)

    # Read once, into a name both branches and both sections use. The evidence
    # section reads ``query.semantic`` and never ``query.explanation``: the
    # explanation is a planner value carrying no fact and no proof, and putting
    # them there would move a surface every golden pins. S-0054/D-7 put the
    # semantic plan *beside* `sql`, `columns` and `explanation` for that reason,
    # and S-0070/phasing (P-1) renders from where it was put (logs/T-0031.md).
    #
    # ``semantic`` is present on every `QueryPlan` since S-0071/D-1, so there is
    # no absence to branch on. It was optional while four request shapes had no
    # plan, and the branch that printed nothing for them was the only thing
    # standing between a reader and a heading over no facts.
    #
    # One binding rather than a read per use because the allowlist guarding the
    # plan's readers counts *reads*, not files, so that a second reader has to
    # be argued the way the first was (tests/unit/test_semantic/test_plan.py).
    # There is still one reader here and it still generates nothing: the two
    # sections below are appended after the SQL and the explanation, and the
    # derivation is the same value rendered a second way.
    semantic = query.semantic

    if arguments.format == "json":
        # The derivation beside the plan rather than only buried under the
        # nodes that carry it: a continuous-integration run asserting on the
        # reasoning should not have to walk a plan to find it, and a branch's
        # proof is not at the top level at all. The fields are copied shallowly
        # so the encoder converts each exactly as it did before — nothing about
        # the answer moves, which is what keeps this a reading change.
        _emit(
            {field.name: getattr(query, field.name) for field in dataclasses.fields(query)}
            | {"derivation": [proof.document() for proof in semantic.proofs]},
            as_json=True,
        )
    else:
        rendered = (
            query.sql
            + "\n\n"
            + query.explanation.render()
            + "\n\n"
            + render.render_evidence_grades(semantic)
            + "\n\n"
            + render.render_derivation(semantic)
        )

        _emit(rendered, as_json=False)
        # JSON carries `warnings` as a field; text has nowhere to put them on
        # stdout without moving every pinned rendering, so they go to stderr.
        # Without this a `--valid-at` or `--grain` the planner ignored is silent.
        for warning in query.warnings:
            sys.stderr.write(f"bloomery: warning: {warning}\n")

    return EXIT_OK


# ....................... #


def _schema(arguments: argparse.Namespace) -> int:
    # `--kind` is the single-document case and is kept a separate branch rather
    # than a one-entry mapping fished back out: stdout gets the schema itself,
    # so it can be piped straight into a validator, while the no-flag form gets
    # the six keyed by kind.
    if arguments.kind:
        kind = SpecKind(arguments.kind)
        schemas = {kind: spec_json_schema(kind)}
        payload: object = schemas[kind]
    else:
        schemas = dict(all_spec_schemas())
        payload = {each.value: schema for each, schema in schemas.items()}

    if arguments.out is not None:
        written = io.write_files(
            arguments.out,
            {
                f"{each.value}.json": json.dumps(schema, indent=2) + "\n"
                for each, schema in schemas.items()
            },
        )
        for path in written:
            sys.stdout.write(f"{path}\n")
        return EXIT_OK

    _emit(payload, as_json=True)

    return EXIT_OK


# ....................... #


def _fingerprint(arguments: argparse.Namespace) -> int:
    _emit(project_fingerprint(_load_ir(arguments.directory, arguments.catalog)), as_json=False)

    return EXIT_OK


# ....................... #


def _entity_map(pairs: list[str] | None) -> dict[str, str]:
    """``--entity model=entity``, repeatable, as a map.

    A mistyped pair and a repeated model are both usage errors rather than
    refusals: the invocation is wrong, not the specs. Repetition is refused
    rather than resolved because either answer — first wins, last wins — is a
    silent one, and a caller who wrote two mappings for one model believes
    something about which applies.
    """
    mapping: dict[str, str] = {}

    for pair in pairs or ():
        model, separator, entity = pair.partition("=")
        if not separator or not model or not entity:
            msg = f"--entity {pair!r}: expected 'model=entity'"
            raise _Usage(msg)
        if model in mapping:
            msg = f"--entity: semantic model {model!r} is mapped twice"
            raise _Usage(msg)
        mapping[model] = entity

    return mapping


# ....................... #


def _import(arguments: argparse.Namespace) -> int:
    """``bloomery import`` — an external artifact, as relationships to paste.

    **Prints; writes nothing.** A project holds exactly one ``EntityModel``
    document, so the ``imported.yaml`` S-0075/the-command described could not be
    loaded back — as an unknown kind without a version key, and as a second
    entity model with one. Printing puts the block in front of the author, who
    pastes it into the document they already have and commits it, which is what
    keeps compilation a function of the specs on disk (S-0020).

    The spec directory is read, not written: it is what the artifact's semantic
    model names are checked against, and what a cardinality conflict is judged
    against (S-0075/D-4). Only the entity model is consulted, so this is the
    one spec-reading command with no ``--catalog`` — a canonical field
    definition has no bearing on whether two relations join.

    An artifact stating only relationships this project already declares prints
    nothing and exits ``0``. That is the honest answer — there is nothing to
    paste — and it is not a refusal: two statements that agree are not a
    contradiction.
    """
    # The flags before the files. A malformed `--entity` is a usage error and
    # the specs are allowed to be broken at the same time — parsed second, the
    # spec's refusal answered first and the command exited 1, telling the caller
    # their project was wrong when what was wrong was the invocation.
    entities = _entity_map(arguments.entity)
    sources, _catalog_text = io.read_spec_directory(arguments.directory)
    project = load_project(sources)
    text = io.read_text(arguments.artifact)
    relationships = metricflow_relationships(
        text, project, artifact=arguments.artifact, entities=entities
    )

    if relationships:
        _emit(render_relationships(relationships).rstrip("\n"), as_json=False)

    return EXIT_OK


# ....................... #
# Parser


# ....................... #


def _depth(spelling: str) -> int:
    """``--max-depth`` as a non-negative int, refused by argparse if it is not.

    The library raises :class:`ValueError` for a negative depth, which is right
    for a Python caller and wrong to let reach a shell: ``main`` catches
    :class:`~bloomery.BloomeryError`, so a bare ``ValueError`` would escape as a
    traceback — neither the ``1`` that means the spec was refused nor the ``2``
    that means the invocation was wrong. Validating here makes it the second,
    which is what a bad flag *value* is, exactly as ``--direction up`` already is.
    """

    try:
        depth = int(spelling)
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"--max-depth must be an integer, got {spelling!r}"
        ) from None

    if depth < 0:
        msg = f"--max-depth must be >= 0, got {depth}"
        raise argparse.ArgumentTypeError(msg)

    return depth


# ....................... #


def _add_spec_directory(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("directory", help="directory of spec documents")
    parser.add_argument(
        "--catalog",
        help="catalog document (default: catalog.yaml in the directory, if present)",
    )


# ....................... #


def _add_format(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        choices=("table", "json"),
        default="table",
        help="output format (json emits the same values the Python API returns)",
    )


# ....................... #


def build_parser() -> argparse.ArgumentParser:
    """The whole command line, as data.

    Exposed rather than private so the docs page and the tests read the same
    definition — a usage string transcribed by hand is a usage string that goes
    stale.
    """
    parser = argparse.ArgumentParser(
        prog="bloomery",
        description="Compile, plan and inspect bloomery specs. Reads files; executes nothing.",
    )
    # Not a command — a flag, so it needs no subcommand to reach. The bug
    # report template asks for a bloomery version, and until this existed the
    # only way to answer was to know the package name well enough to query the
    # installed metadata by hand.
    parser.add_argument(
        "--version",
        action="version",
        version=f"bloomery {__version__}",
        help="print the installed bloomery version and exit",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    compile_parser = commands.add_parser("compile", help="compile specs to target artifacts")
    _add_spec_directory(compile_parser)
    compile_parser.add_argument(
        "--target",
        default=Target.SQLMESH.value,
        help="emit target (sqlmesh, cube, dbt, metricflow, retrieval, or a registered name)",
    )
    compile_parser.add_argument("--dialect", default="duckdb", help="SQL dialect")
    compile_parser.add_argument("--out", help="write artifacts here (default: JSON on stdout)")
    compile_parser.add_argument(
        "--emit-ir",
        metavar="PATH",
        help="also write the compiled IR as JSON here, for a downstream --upstream",
    )
    compile_parser.add_argument(
        "--upstream",
        action="append",
        metavar="ALIAS=PATH",
        help=(
            "an IR written by --emit-ir, under the alias this project imports it as;"
            " repeatable. The path is read as given — nothing is discovered"
        ),
    )
    compile_parser.set_defaults(run=_compile)

    plan_parser = commands.add_parser(
        "plan", help="diff two spec directories into a migration plan"
    )
    plan_parser.add_argument("old", help="the deployed spec directory")
    plan_parser.add_argument("new", help="the proposed spec directory")
    plan_parser.add_argument("--catalog", help="catalog document used for both sides")
    _add_format(plan_parser)
    plan_parser.set_defaults(run=_plan)

    resolve_parser = commands.add_parser(
        "resolve", help="which metrics are computable, and what is missing for the rest"
    )
    _add_spec_directory(resolve_parser)
    _add_format(resolve_parser)
    resolve_parser.set_defaults(run=_resolve)

    check_parser = commands.add_parser(
        "check", help="semantic gate for CI: what was checked, and what refused"
    )
    _add_spec_directory(check_parser)
    _add_format(check_parser)
    check_parser.set_defaults(run=_check)

    lineage_parser = commands.add_parser(
        "lineage", help="where a node comes from, or what a change to it would reach"
    )
    _add_spec_directory(lineage_parser)
    lineage_parser.add_argument(
        "--node",
        required=True,
        help="node id, e.g. metric.gross_revenue or order_item.unit_price",
    )
    lineage_parser.add_argument(
        "--direction",
        choices=tuple(d.value for d in Direction),
        default=Direction.UPSTREAM.value,
        help=(
            "upstream: what it is built from; downstream: what it feeds;"
            " both: the two walks merged into one sub-DAG"
        ),
    )
    lineage_parser.add_argument(
        "--max-depth",
        type=_depth,
        help="stop the walk this many edges from the node (0 is the node alone)",
    )
    _add_format(lineage_parser)
    lineage_parser.set_defaults(run=_lineage)

    timeline_parser = commands.add_parser(
        "timeline", help="how one node has changed across a series of spec directories"
    )
    timeline_parser.add_argument(
        "directories",
        nargs="+",
        metavar="DIR",
        help="spec directories, oldest first — the order given is the order reported",
    )
    timeline_parser.add_argument(
        "--node",
        required=True,
        help="node id, e.g. metric.gross_revenue or order_item.unit_price",
    )
    timeline_parser.add_argument(
        "--catalog",
        help="catalog document for every version (default: catalog.yaml in each directory)",
    )
    _add_format(timeline_parser)
    timeline_parser.set_defaults(run=_timeline)

    explain_parser = commands.add_parser("explain", help="plan one metric request; print SQL")
    _add_spec_directory(explain_parser)
    explain_parser.add_argument("--metrics", required=True, help="comma-separated metric names")
    explain_parser.add_argument("--by", help="comma-separated dimension names")
    explain_parser.add_argument("--where", help="filter document, as JSON")
    explain_parser.add_argument("--grain", help="time grain to group date-role dimensions by")
    explain_parser.add_argument("--limit", type=int, help="row limit")
    explain_parser.add_argument("--policy", help="row policy, as 'dimension op value'")
    explain_parser.add_argument(
        "--valid-at",
        help="read every scd: type2 dimension as it stood at this ISO date or datetime",
    )
    explain_parser.add_argument(
        "--built-by",
        help="target that built the warehouse a --valid-at request reads: sqlmesh or dbt",
    )
    explain_parser.add_argument("--dialect", default="duckdb", help="SQL dialect")
    _add_format(explain_parser)
    explain_parser.set_defaults(run=_explain)

    schema_parser = commands.add_parser("schema", help="emit the JSON Schema for the spec kinds")
    schema_parser.add_argument(
        "--kind", choices=[kind.value for kind in SpecKind], help="one kind (default: every kind)"
    )
    schema_parser.add_argument("--out", help="write one file per kind here")
    schema_parser.set_defaults(run=_schema)

    fingerprint_parser = commands.add_parser(
        "fingerprint", help="the project's deterministic IR fingerprint"
    )
    _add_spec_directory(fingerprint_parser)
    fingerprint_parser.set_defaults(run=_fingerprint)

    import_parser = commands.add_parser(
        "import", help="read relationships out of an external semantic artifact"
    )
    # A positional choice rather than a nested subparser: one importer exists,
    # the argument is the extension point S-0075/the-command names, and `choices`
    # already refuses `dbt` with the spelling it would have wanted. A second
    # importer that needs flags of its own is when this becomes subparsers.
    import_parser.add_argument(
        "format", choices=("metricflow",), help="the kind of artifact being read"
    )
    import_parser.add_argument("artifact", help="the semantic manifest to read")
    # The positional alone rather than `_add_spec_directory`, which also adds
    # `--catalog`: a catalog carries canonical field definitions and this
    # command reads relationships out of an artifact, so the flag would parse,
    # load a file and change nothing anyone could observe.
    import_parser.add_argument("directory", help="directory of spec documents")
    import_parser.add_argument(
        "--entity",
        action="append",
        metavar="MODEL=ENTITY",
        help=(
            "which bloomery entity a semantic model names; repeatable."
            " Without it the two must be spelled identically"
        ),
    )
    import_parser.set_defaults(run=_import)

    return parser


# ....................... #


def _internal_error(prog: str) -> int:
    """Report a bug in bloomery: the traceback still prints (a report needs
    it), but under a contract line and behind its own exit code, so a script
    can tell "your spec is wrong" (1) and "the invocation is wrong" (2) from
    "bloomery is wrong" (3)."""
    sys.stderr.write(
        f"{prog}: internal error — this is a bug in bloomery, not in your"
        " spec. Please report it: https://github.com/morzecrew/bloomery/issues\n"
    )
    traceback.print_exc(file=sys.stderr)
    return EXIT_INTERNAL


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the ``bloomery`` console script.

    Returns the exit code rather than calling ``sys.exit``, so a test can
    invoke it as a function and read the code — which is the only way the
    refusal-vs-usage split gets tested rather than asserted.

    That promise covers argparse's own refusals too. ``parse_args`` writes its
    message and *raises* ``SystemExit``, so an unparseable flag value —
    ``--limit notanint`` — escaped this function instead of coming back as a
    number. The shell saw the right code either way; a caller using ``main`` as
    a function, which the paragraph above invites, did not.
    """
    # `prog` before the boundary: the handlers below prefix messages with
    # it, and if `build_parser` itself is what raised, there is no parser to
    # ask.
    prog = "bloomery"
    # `exit_code` before the boundary too: the broken-pipe arm returns it, and
    # a pipe can break before the command body has produced one.
    exit_code: int = EXIT_OK
    # One boundary around everything: parser construction and parsing are as
    # capable of a bloomery bug as the command bodies, and a catch-all that
    # started after them would leak exactly the class of traceback it exists
    # to claim. `SystemExit` derives from `BaseException`, so argparse's own
    # exits pass the `except Exception` arm untouched and are handled by
    # their dedicated arm below.
    try:
        parser = build_parser()
        prog = parser.prog
        try:
            arguments = parser.parse_args(argv)
        except SystemExit as request:
            # argparse exits 2 for a usage error and 0 for `--help`; both are
            # already the code this function means to return, so pass them
            # through rather than flattening them to one.
            return request.code if isinstance(request.code, int) else EXIT_USAGE
        exit_code = arguments.run(arguments)
        # Flush while the boundary can still see the error. Python 3.14 raised
        # the default io buffer to 128 KiB, so a command's whole stdout can sit
        # buffered when it returns; without this the broken pipe surfaced at
        # the *interpreter's* shutdown flush — past every handler here — as
        # "Exception ignored while flushing sys.stdout" and exit code 120.
        #
        # The OSError handling is scoped to this flush alone, deliberately: an
        # OSError out of a command body is a defect that belongs to the
        # internal-error contract below, and an arm on the outer try could
        # not tell the two apart. A broken pipe re-raises to its outer arm,
        # which knows what to do with `exit_code`.
        try:
            sys.stdout.flush()
        except BrokenPipeError:
            raise
        except OSError as error:
            # The environment failing at the write — a full disk, an EIO —
            # not bloomery: the same reading `CliIoError` gives a full disk
            # under `--out`, and the same exit code. Stdout is silenced first
            # so the interpreter's shutdown flush cannot retry the buffer and
            # stamp exit code 120 over this one.
            io.silence_stdout()
            sys.stderr.write(f"{prog}: stdout: {error}\n")
            return EXIT_USAGE
    except InvariantViolated:
        # An `InvariantViolated` subclasses `BloomeryError` but is not a spec
        # refusal: a guarantee an earlier stage was supposed to establish did
        # not hold, so it is a bug in bloomery and reads as one at the shell —
        # the same internal-error contract as any other unclaimed exception
        # (S-0090/D-2). Caught ahead of the `BloomeryError` arm, which would
        # otherwise claim it as a refusal and return 1.
        return _internal_error(prog)
    except BloomeryError as error:
        # A refusal, not a crash: bloomery read the spec and said no.
        #
        # The source path is prepended here because a *single* error carries it
        # as an attribute and not in its message — only the batched aggregate
        # renders paths inline (S-0019/D-6). Printing the message alone turns
        # "the type string is wrong" into a sentence with no file, no key and
        # nothing to act on, which is the one thing S-0019/source-paths exists to
        # prevent.
        location = f"{error.source_path}: " if error.source_path else ""
        sys.stderr.write(f"{location}{error}\n")
        return EXIT_REFUSED
    except (io.CliIoError, _Usage) as error:
        sys.stderr.write(f"{prog}: {error}\n")
        return EXIT_USAGE
    except BrokenPipeError:
        # `bloomery schema | head` — the reader hung up, which is its right,
        # not our failure. Point stdout at devnull before returning so the
        # interpreter's shutdown flush cannot raise the same error again
        # noisily (the flush happens after any `except` here can run).
        #
        # The command's own verdict survives the hang-up: a refused `resolve`
        # whose reader left mid-stream is still a refusal, so this returns
        # `exit_code` — set by the command when it completed, and still
        # `EXIT_OK` when the pipe broke before it could finish.
        io.silence_stdout()
        return exit_code
    except Exception:
        # Anything else is a bug in bloomery, not in the spec or the
        # invocation — a refusal it should have raised as a BloomeryError, or
        # a defect. Same contract as `InvariantViolated` above.
        return _internal_error(prog)

    return exit_code


# ....................... #


def _run() -> None:  # pragma: no cover — console-script shim
    raise SystemExit(main())


# ....................... #


if __name__ == "__main__":  # pragma: no cover
    _run()
