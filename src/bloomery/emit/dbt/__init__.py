"""The dbt emitter (S-0025/dbt-emitter-compatibility) — the compatibility target.

**Compatible with dbt ``>=1.10.8,<2``** (S-0025/D-22). Stated because "the
compatibility target" had never said compatible with *what*: the emitted
``schema.yml`` nests generic-test arguments under ``arguments``, so the range
and the emitted form are one decision.

The floor is where dbt makes that nesting the **default**, not where the
property arrived — and that boundary is not a minor version. 1.9 rejects the
nested form outright, and so do 1.10.0–1.10.7: through 1.10.7 it needs the
``require_generic_test_arguments_property`` behaviour flag, and without it dbt
passes ``arguments`` to the macro as a literal keyword. Measured rather than
read off a changelog: the matrix lives in ``tests/unit/test_emit/test_dbt.py``
beside the test that pins the emitted form, and covers six real installs from
1.9.10 to 1.12.0 — including the pair that locates the boundary: 1.10.7, the
last release that rejects the nested form without the flag, and 1.10.8, the
first that accepts it without one. ``pyproject.toml`` carries the same bound.
An earlier version of this line said ``>=1.10``, which admits the seven
patch releases that reject what this emitter writes.


Its real job is proving the port abstraction (S-0025/D-5, spec §9): every
SELECT is the **same** dialect-port-rendered AST the SQLMesh emitter renders
(:mod:`bloomery.emit.lower`) — only the envelope and the way inputs are *named*
differ. Do not read it as production-grade dbt scaffolding.

It used to say "minimal but honest", which was S-0025/dbt-emitter-compatibility's sentence about an
emitter that produced no audits whatsoever. S-0043 gave it the whole audit
surface and S-0060 the whole data-quality one, so the coverage claim is now
the artifact list below plus two refusals: ``python_model`` steps, and
``on_fail: quarantine`` on a *step output* — the second on every target, and
unrelated to the entity-level ``quarantine:`` that this emitter now lowers.

That last qualifier is D20's. A dbt model states its inputs as ``ref()`` and
``source()`` rather than as literal relations, because a project without those
edges is one dbt cannot order — so the lowered AST is rendered through
:func:`_render`, which rewrites table nodes and touches nothing else. D5's
claim survives it exactly: resolve the references and the two targets' SQL is
identical, which is the tighter statement of "no lowering is duplicated".

Artifacts:

- ``dbt_project.yml`` — the scaffold, plus one ``+schema`` per model
  directory so each relation materializes where the naming policy put it, and
  one ``+database`` per catalog directory where the policy names a catalog
  (``models/<catalog>/<namespace>/``, S-0025/D-23).
- ``macros/generate_schema_name.sql`` — the override making ``+schema`` mean
  the namespace verbatim rather than dbt's default ``<target>_<custom>``
  (S-0025/D-20). Without it ``ref()`` really would cost the naming port its
  ownership of namespaces, which is the objection S-0026/D-22 raised.
- ``models/sources.yml`` — every bronze relation the entities read, grouped
  by bronze namespace under the naming policy, with its ``database`` where the
  policy names a catalog. Sources do not pass through
  ``generate_schema_name``, so their namespace was always the policy's.
- ``models/<silver_ns>/<entity>.sql`` per SCD type 1 entity, with a
  ``{{ config(...) }}`` header. Materialization maps honestly: ``full`` →
  ``table``; both incremental kinds → ``incremental`` with the entity key as
  ``unique_key`` — dbt has no native time-range kind, and merge-on-key is the
  equivalent that can never silently duplicate rows (S-0025/D-3: adapt
  loudly-documented, never degrade silently).
- ``snapshots/<entity>_snapshot.sql`` per SCD type 2 entity — dbt's native
  SCD2. Strategy is ``check`` over all columns (``check_cols: all``): the IR
  declares no updated-at marker, so a ``timestamp`` strategy would invent
  one. A composite-key SCD2 entity raises
  :class:`~bloomery.errors.UnsupportedByTarget` — dbt snapshot ``unique_key``
  is a single expression, and concatenating key parts would be a silent
  approximation. The snapshot **replaces** the silver model: dbt builds the
  history table directly at ``<silver_ns>.<entity>_snapshot``.
- ``models/<gold_ns>/<mart>.sql`` per mart and the ``dim_date`` calendar —
  the same gold SELECTs SQLMesh emits.
- ``models/<namespace>/<relation>.sql`` per Tier 2 step output (S-0034/D-52) —
  the same SELECT SQLMesh emits, in a ``config(materialized='table')`` envelope.
  Tier 1 needs nothing (spliced at lowering); Tier 3 is refused, because dbt's
  Python models run only on adapters bloomery does not target.
- ``models/schema.yml`` — audits lowered to schema tests (S-0023 →
  S-0025/dbt-emitter-compatibility, S-0025 (§10) → D16): ``not_null`` and ``enum``/``accepted_values``
  builtin, because dbt-core has a native test meaning exactly that clause;
  ``min``/``max``/``regex``/``reconcile`` as ``bloomery_expression_is_true``
  tests whose row-level assertion is the shared audit predicate rendered
  through the dialect port, because dbt-core has none. SCD type 2
  entities' tests attach under ``snapshots:``. Native tests stay preferred
  where dbt has one (S-0043/D-4) — a builtin names its column in ``dbt test``
  output and appears in ``dbt docs``, and a hand-rolled query does neither.
- ``tests/<audit>.sql`` — a **singular test** per check that groups, joins or
  aggregates (S-0043): a ``.sql`` file whose query returns the rows that
  fail, which is dbt's own artifact for a check that is not a row predicate.
  Its model reference goes through the same reference map every model body
  does, so the test participates in dbt's DAG rather than naming a table by
  accident. **On dbt these run under ``dbt build``, not ``dbt run``** — the
  operator contract in ``pages/docs/how-to/emit-dbt.md`` states it, along with
  the mirror case that ``--warn-error`` promotes a flagging check.
- ``macros/bloomery_expression_is_true.sql`` — the generic test the above
  names, emitted iff ``schema.yml`` declares it (S-0025/D-18). bloomery's
  own rather than ``dbt_utils``': a package reference leaves the emitted
  project *incomplete*, declaring a test no ``dbt compile`` can build until
  someone runs ``dbt deps`` against the network — which is the opposite of a
  compiler whose output is a pure function of its input.
- ``models/<silver_ns>/<entity>__reject.sql`` per quarantining entity
  (S-0060/the-reject-table) — ``materialized='incremental'`` on ``reject_id``, with
  ``incremental_strategy='delete+insert'`` named rather than left to the
  adapter. Two **pre-rendered** SELECTs chosen by ``{% if is_incremental() %}``:
  the first-run one is :func:`~bloomery.emit.lower.reject_select`, exactly as
  SQLMesh emits it, and the incremental one resolves ``first_seen`` and
  ``last_evaluated_at`` against ``{{ this }}`` because dbt has no
  ``when_matched`` clause that can express a ``COALESCE``.
- ``macros/replay_<entity>.sql`` per quarantining entity — the replay
  statements as a ``run-operation``, kind :data:`ArtifactKind.REPLAY` despite
  the path. A bare ``.sql`` file would be runnable by nothing: the statements
  name relations through ``ref()``, which resolves only inside dbt's Jinja.
- ``models/<silver_ns>/<check>__reconcile.sql`` and
  ``tests/<check>_reconcile.sql`` per reconcile check (S-0060/the-reconcile-model-and-its-audit) — the
  comparison SQLMesh renders, and a singular test over it whose ``severity``
  is the check's own ``on_fail``.
- ``models/<gold_ns>/mart_data_quality.sql`` — the quality mart, an ordinary
  gold model, with dbt's run context: ``invocation_id`` and
  ``run_started_at``. The pinned sqlmesh exposes no run-identifier macro and
  emits ``run_id`` declared-but-NULL, so this target has the fuller column.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import jinja2
import yaml
from sqlglot import exp
from sqlglot.expressions.core import Expression

from bloomery.emit.base import (
    ArtifactKind,
    EmitContext,
    EmittedArtifact,
    assert_unique_paths,
)
from bloomery.emit.lower import (
    REJECT_KEY,
    audit_predicate,
    collision_audit,
    collision_audit_select,
    column_type,
    conservation_audit,
    conservation_audit_select,
    coverage_audit_name,
    coverage_audit_select,
    coverage_owner,
    dim_date_select,
    entity_select,
    fail_audits,
    mart_assert_name,
    mart_assert_select,
    mart_select,
    metadata_audit_select,
    quality_mart_select,
    reconcile_audit_blocking,
    reconcile_audit_select,
    reconcile_relation,
    reconcile_select,
    reject_incremental_select,
    reject_relation,
    reject_select,
    replay_statements,
    rollup_select,
    source_columns,
)
from bloomery.emit.lower.silver import (
    DBT_COLLISION_NOTE,
    key_unique_audit,
    key_unique_audit_select,
)
from bloomery.emit.steps import (
    consistency_audits,
    quality_audits,
    refuse_python_models,
    step_output_body,
    step_output_relation,
)
from bloomery.errors import UnsupportedByTarget, guaranteed
from bloomery.ir import (
    VALID_FROM,
    VALID_TO,
    AuditIR,
    ColumnIR,
    DateDimensionIR,
    EntityIR,
    FreshnessIR,
    Layer,
    MartIR,
    Materialization,
    ProjectIR,
    ReconcileIR,
    RollupIR,
    SCDKind,
    StepKind,
    StepOutputIR,
    UpstreamIR,
)
from bloomery.ir.nodes import with_imported
from bloomery.naming import QualifiedName, qualified
from bloomery.quality import RunContext, is_quality_mart
from bloomery.typing import IntType

# ----------------------- #

__all__ = [
    "DbtEmitter",
]

#: The custom audit kinds that lower to :data:`_EXPRESSION_TEST`.
_EXPRESSION_KINDS = frozenset({"min", "max", "regex", "reconcile"})

#: The generic test carrying the shared audit predicate on the dbt side, and
#: the name of the macro file that defines it. bloomery's own rather than
#: ``dbt_utils``' (S-0025/D-18): a package reference makes the emitted project
#: incomplete — it declares a test no ``dbt compile`` can build until someone
#: runs ``dbt deps`` against the network.
_EXPRESSION_TEST = "bloomery_expression_is_true"

# The macro body is dbt-Jinja that must reach the file *verbatim*, so it is a
# plain literal: a template would consume the very braces this exists to emit,
# and interpolating the name above would be one more escaping layer to get
# wrong. The name is therefore spelled twice; a mismatch is not a silent
# defect, because the schema entry would then reference a macro the project
# does not define and `dbt compile` refuses that outright (S-0025/D-19).
#
# The body is ``dbt_utils``' ``default__test_expression_is_true`` minus the
# ``column_name`` branch bloomery never takes, so the semantics of the test it
# replaces are preserved exactly — including that a NULL expression *passes*,
# since ``NOT NULL`` is NULL and selects no row. That is S-0033/D-19's Kleene
# discipline, reached from dbt's side.
_EXPRESSION_TEST_MACRO = """\
{% test bloomery_expression_is_true(model, expression) %}
SELECT *
FROM {{ model }}
WHERE NOT ({{ expression }})
{% endtest %}
"""

# The envelope sees pre-rendered strings only (S-0025/D-4) — the config
# header is built in Python, the SELECT arrives through the dialect port.
# SQL is not HTML: autoescaping would corrupt it (cf. the SQLMesh envelope).
_MODEL_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
{{ config_line }}

{{ select }}
""",
    autoescape=False,
)

# A singular test (S-0043/what-a-singular-test-is): a `.sql` file under `test-paths` whose query
# returns the rows that fail. dbt puts no shape constraint on it whatsoever —
# no per-column binding, no requirement that it be a row predicate — which is
# exactly the shape a check that groups or joins needs, and exactly what every
# bloomery audit body already is. The envelope is the model one with a
# `severity` config in place of a materialization; it is spelled separately
# because a test is not a model and a shared template would invite one to grow
# a branch for the other.
_TEST_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
{{ note }}{{ config_line }}

{{ select }}
""",
    autoescape=False,
)

# Two **pre-rendered** SELECTs chosen by the envelope (S-0060/D-2), never one
# SELECT with Jinja spliced through it: S-0025/D-4's rule is that envelopes
# interpolate rendered strings, and a conditional inside a rendered SQL string
# is a template no dialect port ever saw. The dbt-Jinja markers are
# pre-rendered strings for the same reason the snapshot's are.
_REJECT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
{{ config_line }}

{{ open_line }}

{{ incremental }}

{{ else_line }}

{{ first_run }}

{{ close_line }}
""",
    autoescape=False,
)

# The replay macro (S-0060/replay-as-a-run-operation-macro, S-0060/D-3, S-0060/D-14). Each statement arrives already
# wrapped in its own `{% set %}…{% endset %}` block and `run_query` call —
# built in Python, like every other dbt-Jinja marker this module writes.
_REPLAY_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
--
{% if redelivers and transactional %}\
-- Run this with `dbt run-operation {{ macro }}`. The statements below are one
-- unit of work and the macro says so to the engine; bloomery executes nothing
-- — this file is text until you run it.
--
-- This entity's history is dbt's (it is scd: type2), so a recovered row does
-- not appear in the snapshot when you run this: it is re-delivered to bronze,
-- and the next `dbt snapshot` versions it (S-0003/D-2, S-0003/D-8).
{% elif redelivers %}\
-- Run this with `dbt run-operation {{ macro }}`. Each statement below commits
-- on its own: this engine has no multi-statement transaction, so a statement
-- that fails leaves the ones before it committed; bloomery executes nothing —
-- this file is text until you run it.
--
-- This entity's history is dbt's (it is scd: type2), so a recovered row does
-- not appear in the snapshot when you run this: it is re-delivered to bronze,
-- and the next `dbt snapshot` versions it (S-0003/D-2, S-0003/D-8).
{% elif transactional %}\
-- Run this with `dbt run-operation {{ macro }}`. The three statements below are
-- one unit of work and the macro says so to the engine; bloomery executes
-- nothing — this file is text until you run it.
{% else %}\
-- Run this with `dbt run-operation {{ macro }}`. Each of the three statements
-- below commits on its own: this engine has no multi-statement transaction, so
-- a statement that fails leaves the ones before it committed; bloomery
-- executes nothing — this file is text until you run it.
{% endif %}{{ open_line }}
{{ guard_line }}
{{ columns_line }}
{{ begin_line }}

{{ body }}
{% if commit_line %}
{{ commit_line }}
{% endif %}{{ close_line }}
""",
    autoescape=False,
)


# The dbt-Jinja block markers are pre-rendered strings too — this template
# never nests Jinja inside Jinja.
_SNAPSHOT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
{{ open_line }}
{{ config_line }}

{{ select }}

{{ close_line }}
""",
    autoescape=False,
)


def _header(ctx: EmitContext) -> str:
    return f"# Generated by bloomery — do not edit.\n# fingerprint: {ctx.fingerprint}\n"


# ....................... #


def _yaml(document: dict[str, object]) -> str:
    """Byte-stable YAML: deterministic insertion order (``sort_keys`` would
    shuffle ``name`` below ``schema``), block style, pinned width."""

    return yaml.safe_dump(
        document, sort_keys=False, default_flow_style=False, width=100, allow_unicode=True
    )


# ....................... #


def _unique_key(key: tuple[str, ...]) -> str:
    if len(key) == 1:
        return f"unique_key='{key[0]}'"

    members = ", ".join(f"'{part}'" for part in key)
    return f"unique_key=[{members}]"


# ....................... #


def _config_line(materialization: Materialization, key: tuple[str, ...]) -> str:
    if materialization is Materialization.FULL:
        return "{{ config(materialized='table') }}"

    # `fail`, not dbt's default `ignore`: a column added to an incremental model
    # is otherwise silently absent from its table (S-0086/D-9).
    return (
        f"{{{{ config(materialized='incremental', {_unique_key(key)}, on_schema_change='fail') }}}}"
    )


# ....................... #


def _severity(*, blocking: bool) -> str:
    """``on_fail``/``blocking`` as dbt spells it (S-0043/D-3).

    ``error`` is dbt's default and is written out anyway, for the same reason
    every other emitted config line is explicit: an artifact that states its
    own disposition cannot be misread by someone who does not know the
    default.

    The mapping is exact and the *disposition* is not, in both directions —
    ``dbt run`` does not run tests at all, and ``--warn-error`` promotes a
    ``warn`` to an error. Both sentences are in the operator contract, because
    a reader given one and not the other has the wrong model of the target.
    """

    return f"{{{{ config(severity='{'error' if blocking else 'warn'}') }}}}"


# ....................... #


def _singular_test(
    *, name: str, select: str, blocking: bool, ctx: EmitContext, note: str = ""
) -> EmittedArtifact:
    """One audit as ``tests/<name>.sql`` (S-0043/D-1, S-0043/D-6, S-0043/D-7).

    The name is the audit's own, unprefixed (D6): audit names are already
    unique per project and constrained to ``[a-z0-9_]+``, and dbt's generic
    tests are named mechanically from their model, column and arguments
    (``accepted_values_order_segment__business__consumer``), so nothing they
    generate can collide with ``<entity>_<rule>``. A prefix would buy nothing
    and cost every failure report its readable name.

    It carries the fingerprint header like every other emitted file (D7). The
    alternative needs a rule about which artifact classes carry one, and no
    such rule exists — uniformity is the cheaper claim to keep true.

    ``note`` is SQL comment lines above the config, for the one test whose
    failure has to name its way out (S-0041/D-5); empty everywhere else.
    """

    return EmittedArtifact.create(
        path=f"tests/{name}.sql",
        content=_TEST_ENVELOPE.render(
            fingerprint=ctx.fingerprint,
            note=note,
            config_line=_severity(blocking=blocking),
            select=select,
        ).rstrip("\n")
        + "\n",
        kind=ArtifactKind.AUDIT,
    )


# ....................... #


#: dbt's name for "the relation this model is being written into", which is
#: what the incremental branch joins against. It resolves nowhere but inside a
#: dbt model body.
_THIS = "{{ this }}"


def _reject_artifacts(
    entity: EntityIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> tuple[EmittedArtifact, EmittedArtifact]:
    """The ``<entity>__reject`` model and its replay macro (S-0033/quarantine-one-reject-table-per-entity,
    S-0060/the-reject-table, S-0060/replay-as-a-run-operation-macro).

    **The model preserves its own columns.** SQLMesh keeps ``first_seen`` and
    ``last_evaluated_at`` in a ``when_matched`` clause; dbt has none that can
    express a ``COALESCE``, so :func:`reject_incremental_select` resolves them
    in the projection instead and the write is left to replace the whole row
    (D1). ``delete+insert`` materializes this SELECT *before* deleting the
    matching keys, so the join against ``{{ this }}`` reads the incumbent row
    rather than the hole where it was.

    **Replay is a macro because a bare `.sql` file would be runnable by
    nothing.** Its statements name relations through ``ref()``, which resolves
    only inside dbt's Jinja — not in a SQL client, which sees braces, and not
    through ``dbt``, which does not execute loose files (D3). It keeps
    :data:`ArtifactKind.REPLAY` despite living under ``macros/``: the kind means
    "a statement the caller runs, not a relation the framework maintains", and a
    caller routing the stream must be able to tell those apart without reading a
    path (D5).
    """
    physical = qualified(ctx.naming, reject_relation(entity), Layer.SILVER)
    model = _REJECT_ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        config_line=(
            f"{{{{ config(materialized='incremental', unique_key='{REJECT_KEY}', "
            "incremental_strategy='delete+insert', on_schema_change='fail') }}"
        ),
        open_line="{% if is_incremental() %}",
        incremental=_render(
            reject_incremental_select(entity, ctx, incumbent=_THIS), references, ctx
        ),
        else_line="{% else %}",
        first_run=_render(reject_select(entity, ctx), references, ctx),
        close_line="{% endif %}",
    )
    macro = f"replay_{entity.name}"
    return (
        EmittedArtifact.create(
            path=f"models/{physical.path}.sql",
            content=model.rstrip("\n") + "\n",
            kind=ArtifactKind.MODEL,
        ),
        EmittedArtifact.create(
            path=f"macros/{macro}.sql",
            content=_REPLAY_ENVELOPE.render(
                fingerprint=ctx.fingerprint,
                macro=macro,
                open_line=f"{{% macro {macro}() %}}",
                # S-0086/D-1, S-0086/D-2: the macro is compared with the project
                # it runs against, never with the spec that quarantined a row,
                # and refuses before its first statement on a mismatch. Not a
                # `{% set statement_` block: those are the statements.
                guard_line=(
                    f"  {{% if var('bloomery_fingerprint', none) != '{ctx.fingerprint}' %}}\n"
                    f"    {{{{ exceptions.raise_compiler_error("
                    f'"{macro} was emitted under {ctx.fingerprint}, but this dbt project '
                    f"carries bloomery_fingerprint \" ~ var('bloomery_fingerprint', none) ~ "
                    f'"; compile into a clean directory and rebuild {entity.name} and its '
                    f'reject table from the same checkout before replaying") }}}}\n'
                    f"  {{% endif %}}"
                ),
                columns_line=_replay_columns_guard(entity, ctx, references),
                # A port with no multi-statement transaction (Databricks: every
                # statement is its own Delta commit, `BEGIN` is rejected) says
                # so with an empty spelling; the envelope then opens nothing,
                # commits nothing, and states the guarantee it does have.
                begin_line=(
                    f'  {{% do run_query("{ctx.dialect.begin_transaction}") %}}'
                    if ctx.dialect.begin_transaction
                    else "  -- No transaction: each statement below commits on its own."
                ),
                body=_replay_body(entity, ctx, references),
                redelivers=entity.scd is SCDKind.TYPE2,
                transactional=bool(ctx.dialect.begin_transaction),
                commit_line=(
                    '  {% do run_query("COMMIT") %}' if ctx.dialect.begin_transaction else ""
                ),
                close_line="{% endmacro %}",
            ).rstrip("\n")
            + "\n",
            kind=ArtifactKind.REPLAY,
        ),
    )


# ....................... #


def _replay_columns_guard(
    entity: EntityIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> str:
    """Refuse before the first statement when the entity or its reject table
    lacks a column the statements write (S-0086/D-3).

    The columns are read off the statements themselves — every ``SET`` target
    and ``INSERT`` column, by the relation it writes — so the list cannot drift
    from what the macro does. Only the entity and its reject table are checked:
    a type 2 entity's re-delivery writes bronze, which bloomery does not build.

    ``adapter.get_columns_in_relation`` was measured on dbt-core 1.10.8 and
    1.12.3 (dbt-duckdb): it answers names in their stored case and ``[]`` for a
    relation not built yet, so the comparison lowers both sides and an unbuilt
    relation refuses with every column it would need.
    """
    entity_relation = qualified(ctx.naming, entity.name, Layer.SILVER)
    reject = qualified(ctx.naming, reject_relation(entity), Layer.SILVER)
    # An incremental model adds no column on a plain run, so either relation
    # rebuilds with `--full-refresh` unless it is a table already.
    entity_refresh = "" if entity.materialization is Materialization.FULL else "--full-refresh "
    rebuilds = {
        entity_relation: (
            f"dbt run {entity_refresh}--select {_entity_model(entity, entity_relation.relation)}"
        ),
        reject: f"dbt run --full-refresh --select {reject.relation}",
    }
    written: dict[QualifiedName, list[str]] = {}

    for statement in replay_statements(entity, ctx):
        key = _named(statement.this)
        if key not in rebuilds:
            continue
        columns = written.setdefault(key, [])
        for clause in statement.find_all(exp.Update, exp.Insert):
            assigned = (
                [assignment.this for assignment in clause.expressions]
                if isinstance(clause, exp.Update)
                else clause.this.expressions
            )
            columns.extend(c.name.lower() for c in assigned if c.name.lower() not in columns)

    lines: list[str] = []
    for key, columns in written.items():
        relation = references[key].removeprefix("{{ ").removesuffix(" }}")
        lines.append(
            f"  {{% set missing = {columns!r} | reject('in', "
            f"adapter.get_columns_in_relation({relation}) | map(attribute='name') "
            f"| map('lower') | list) | list %}}\n"
            f"  {{% if missing %}}\n"
            f"    {{{{ exceptions.raise_compiler_error("
            f'"replay_{entity.name} writes " ~ missing | join(", ") ~ " into {key.dotted}, '
            f"which does not have them; rebuild it from the checkout this macro was compiled "
            f'from with `{rebuilds[key]}` before replaying") }}}}\n'
            f"  {{% endif %}}"
        )

    # The column reads open dbt's own transaction where the engine has one, and
    # the macro's `BEGIN` would then nest inside it — DuckDB refuses that
    # outright. Measured on dbt-core 1.10.8 and 1.12.3. Whether a column read
    # opens one is the adapter's business — dbt-duckdb's runs through
    # `statement`, a read through `run_query` or an API call does not — and
    # dbt's base commit raises when nothing is open, so an `auto_begin`
    # statement first makes sure there is exactly one transaction to commit.
    if ctx.dialect.begin_transaction:
        lines.append(
            f"  {{% call statement('replay_{entity.name}_columns', auto_begin=True) %}}"
            "select 1{% endcall %}\n"
            "  {% do adapter.commit() %}"
        )

    return "\n".join(lines)


def _replay_body(entity: EntityIR, ctx: EmitContext, references: dict[QualifiedName, str]) -> str:
    """Each replay statement captured into a variable, then run.

    **A `{% set %}…{% endset %}` block rather than a quoted string**, and this
    is load-bearing rather than stylistic: Jinja renders a block-set's body and
    does *not* render ``{{ ... }}`` inside a string literal. Measured at both
    ends of the supported dbt range — a quoted statement reaches the engine
    with ``{{ ref('order_item') }}`` in it verbatim (`logs/T-0016.md` D-081).

    The statements run in the order :func:`replay_statements` returns them,
    which is the order S-0033/quarantine-one-reject-table-per-entity requires: the resolution stamp before the
    re-evaluation stamp, so the second's ``resolved_at IS NULL`` filter means
    "the rest".
    """
    blocks: list[str] = []

    for index, statement in enumerate(replay_statements(entity, ctx)):
        blocks.append(
            f"  {{% set statement_{index} %}}\n"
            f"{_render(statement, references, ctx)}\n"
            f"  {{% endset %}}\n"
            f"  {{% do run_query(statement_{index}) %}}"
        )

    return "\n".join(blocks)


# ....................... #


def _reconcile_artifacts(
    check: ReconcileIR,
    ir: ProjectIR,
    ctx: EmitContext,
    references: dict[QualifiedName, str],
) -> tuple[EmittedArtifact, EmittedArtifact]:
    """One reconcile check → a comparison model and a singular test over it
    (S-0033/spec-schema, S-0060/the-reconcile-model-and-its-audit).

    The two halves of S-0033/D-58's refusal expired separately. The audit half
    went with S-0043: a singular test carrying ``severity='warn'`` *is* a
    non-blocking check, and this target emits five families of them. The model
    half is what this builds, from :func:`reconcile_select` — the same function
    SQLMesh renders, because a second lowering for a comparison both targets
    already agree on is the drift ``emit/lower/`` exists to prevent.

    Blocking-ness is :func:`reconcile_audit_blocking`, also shared, so a check's
    ``on_fail`` means one thing on both targets: ``fail`` stops the run,
    ``flag`` reports and leaves the comparison table readable — which is the
    point of it, since a disagreement is exactly when someone needs to read the
    rows.

    The model is ``materialized='table'``, SQLMesh's ``FULL`` said in dbt's
    vocabulary. A comparison is recomputed whole or it is stale.
    """
    physical = qualified(ctx.naming, reconcile_relation(check), Layer.SILVER)
    return (
        _model_artifact(
            path=f"models/{physical.path}.sql",
            # `FULL` takes no unique key, and the comparison's grain reaches
            # the artifact through the SELECT rather than through the config —
            # SQLMesh states it in the model's `grain` and dbt has nowhere to
            # put it. Passing `reconcile_keys` here would be a value the
            # envelope discards, which reads as a grain that travelled.
            config_line=_config_line(Materialization.FULL, ()),
            select=_render(reconcile_select(check, ir, ctx), references, ctx),
            ctx=ctx,
        ),
        _singular_test(
            name=f"{check.name}_reconcile",
            select=_render(
                reconcile_audit_select(relation=references[physical]),
                references,
                ctx,
            ),
            blocking=reconcile_audit_blocking(check),
            ctx=ctx,
        ),
    )


# ....................... #


def _step_artifacts(
    ir: ProjectIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> list[EmittedArtifact]:
    """Tier 2 step outputs as dbt models (S-0034/D-52).

    ``sql_macro`` contributes nothing here for the same reason it contributes
    nothing to SQLMesh — it was spliced into the consuming SELECT at lowering,
    so it is already inside whichever model reads it, on every target. Tier 3
    is refused before this runs.

    Materialized ``table``, matching the ``FULL`` the SQLMesh wrapper declares:
    a step writes its whole output, and an IR that means one thing on one
    target and another on the next is the drift the shared lowering exists to
    prevent.
    """
    artifacts: list[EmittedArtifact] = []

    for step in ir.steps:
        if step.kind is not StepKind.SQL_MODEL:
            continue
        for output in step.outputs:
            physical = step_output_relation(output, ctx)
            artifacts.append(
                _model_artifact(
                    path=f"models/{physical.path}.sql",
                    config_line=_config_line(Materialization.FULL, output.key),
                    select=_render(step_output_body(step, output, ir, ctx), references, ctx),
                    ctx=ctx,
                )
            )

    return artifacts


# ....................... #


def _model_artifact(
    *, path: str, config_line: str, select: str, ctx: EmitContext
) -> EmittedArtifact:
    content = _MODEL_ENVELOPE.render(
        fingerprint=ctx.fingerprint, config_line=config_line, select=select
    )
    return EmittedArtifact.create(
        path=path, content=content.rstrip("\n") + "\n", kind=ArtifactKind.MODEL
    )


# ....................... #


def _snapshot_artifact(
    entity: EntityIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> EmittedArtifact:
    if len(entity.key) != 1:
        msg = (
            f"entity {entity.name!r} is SCD type 2 with composite key "
            f"({', '.join(entity.key)}) — dbt snapshot unique_key takes a single "
            "expression, and concatenating key parts would be a silent approximation "
            "(feature: scd_type_2)"
        )
        raise UnsupportedByTarget(msg)

    physical = qualified(ctx.naming, entity.name, Layer.SILVER)
    # `snapshot_meta_column_names` renames dbt's `dbt_valid_from`/`dbt_valid_to`
    # to the interval names the IR owns (S-0040/phase-2-the-as-of-join, S-0040/D-7). Without it the two
    # targets name the same interval differently — which is precisely why no
    # as-of predicate could be emitted before — and a mart's join, lowered once
    # for every target, would reference columns that exist on SQLMesh's relation
    # and not on dbt's. The other meta columns keep their dbt names: nothing
    # bloomery emits reads them.
    config_line = (
        f"{{{{ config({_target_database(physical)}target_schema='{physical.namespace}', "
        f"unique_key='{entity.key[0]}', "
        "strategy='check', check_cols='all', "
        f"snapshot_meta_column_names={{'dbt_valid_from': '{VALID_FROM}', "
        f"'dbt_valid_to': '{VALID_TO}'}}) }}}}"
    )
    content = _SNAPSHOT_ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        open_line=f"{{% snapshot {entity.name}_snapshot %}}",
        close_line="{% endsnapshot %}",
        config_line=config_line,
        select=_render(entity_select(entity, ctx), references, ctx),
    )
    return EmittedArtifact.create(
        path=f"snapshots/{entity.name}_snapshot.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _dim_date_artifact(
    dim: DateDimensionIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> EmittedArtifact:
    physical = qualified(ctx.naming, dim.name, Layer.GOLD)._replace(relation=dim.name)
    return _model_artifact(
        path=f"models/{physical.path}.sql",
        config_line="{{ config(materialized='table') }}",
        select=_render(dim_date_select(dim), references, ctx),
        ctx=ctx,
    )


# ....................... #


#: dbt's run context (S-0033/the-quality-mart, S-0060/D-8). Both columns are engine-side
#: expressions rather than values bloomery read — `invocation_id` is dbt's own
#: per-run identifier and `run_started_at` is the run's start as a Python
#: datetime, formatted to the `YYYY-MM-DD` the schema declares.
#:
#: Worth stating rather than discovering: this is **more** complete than the
#: SQLMesh context beside it, which emits `run_id` declared-but-NULL because
#: the pinned sqlmesh exposes no run-identifier macro. The compatibility target
#: ends up with the fuller column, which is a fact about the two frameworks.
_DBT_RUN = RunContext(
    run_id="'{{ invocation_id }}'",
    run_date="'{{ run_started_at.strftime(\"%Y-%m-%d\") }}'",
)


def _mart_artifact(
    mart: MartIR, ir: ProjectIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> EmittedArtifact:
    physical = qualified(ctx.naming, mart.name, Layer.GOLD)

    if is_quality_mart(mart):
        # Not a mart over a base entity: its rows are rule evaluations, so the
        # base lookup below has nothing to find. S-0033/fixed-pipeline-order-and-lowering put this in
        # SQLMesh's set alone and this target refused it until S-0060/the-quality-mart-and-a-refusal-deleted-rather-than-narrowed,
        # on the ground that it counts rows in reject tables and reconcile
        # models dbt did not build. Both are built now, so the refusal is
        # deleted rather than narrowed (D7) — narrowing it is the right change
        # only in the world where this RFC did not ship.
        return _model_artifact(
            path=f"models/{physical.path}.sql",
            config_line=_config_line(Materialization.FULL, ()),
            select=_render(quality_mart_select(ir, ctx, _DBT_RUN), references, ctx),
            ctx=ctx,
        )

    base = guaranteed(
        (entity for entity in ir.entities if entity.name == mart.base),
        expected=f"the base entity {mart.base!r} of mart {mart.name!r}",
        by="the mart-base guardrail (S-0027)",
    )
    return _model_artifact(
        path=f"models/{physical.path}.sql",
        config_line=_config_line(mart.materialization, base.key),
        select=_render(mart_select(mart, ctx), references, ctx),
        ctx=ctx,
    )


# ....................... #


def _rollup_artifact(
    rollup: RollupIR, ir: ProjectIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> EmittedArtifact:
    """One gold model per rollup (S-0065/targets, S-0065/phasing (P-2)).

    An ordinary derived model reading the parent mart — nothing exotic, which
    is the point: what makes it a rollup is the obligation discharged at
    compile, not the SQL. It has no base entity, so the unique key for an
    incremental build is ``keep``: one row comes out per distinct combination,
    by construction.
    """

    physical = qualified(ctx.naming, rollup.name, Layer.GOLD)

    return _model_artifact(
        path=f"models/{physical.path}.sql",
        config_line=_config_line(rollup.materialization, rollup.keep),
        select=_render(rollup_select(rollup, ir, ctx), references, ctx),
        ctx=ctx,
    )


# ....................... #
# Audit lowering → schema.yml (S-0023 → S-0025/dbt-emitter-compatibility)


# ....................... #


def _test(name: str, **arguments: object) -> dict[str, object]:
    """One parameterized generic test, arguments nested (S-0025/D-22).

    dbt < 1.10 took them at the top level and 1.10 moved them under
    ``arguments``, deprecating the flat form — and the two spellings are
    mutually exclusive, not merely stylistic: nesting is a *compilation error*
    on 1.9, which is why adopting it is what sets the floor rather than
    something the floor happens to allow.
    """

    return {name: {"arguments": arguments}}


# ....................... #


def _accepted_values(entity: EntityIR, audit: AuditIR) -> dict[str, object]:
    member_type = column_type(entity, audit.column)
    values: list[object] = [
        int(value) if isinstance(member_type, IntType) else value for _name, value in audit.params
    ]
    return _test("accepted_values", values=values)


# ....................... #


def _entity_tests(
    entity: EntityIR, ctx: EmitContext
) -> tuple[dict[str, list[object]], list[object]]:
    """The per-column tests (column → test list) and the model-level
    expression tests for one entity, in the deterministic ``EntityIR.audits``
    order (sorted by kind, column).

    Native tests stay preferred where dbt has an equivalent (S-0043/D-4): a
    builtin ``not_null`` names its column in ``dbt test`` output and appears in
    ``dbt docs``, and a hand-rolled query does neither. Everything else routes
    to :func:`unmapped_audits`.
    """
    column_tests: dict[str, list[object]] = {}
    model_tests: list[object] = []

    for audit in entity.audits:
        if audit.kind == "not_null":
            column_tests.setdefault(audit.column, []).append("not_null")
        elif audit.kind == "enum":
            column_tests.setdefault(audit.column, []).append(_accepted_values(entity, audit))
        elif audit.kind in _EXPRESSION_KINDS:
            expression = ctx.dialect.render(audit_predicate(entity, audit, violations=False))
            model_tests.append(_test(_EXPRESSION_TEST, expression=expression))
        else:
            # S-0043/which-refusals-lift-and-which-do-not expected this branch to become a singular-test
            # route and it cannot: there is nothing to route. The `assert:`
            # vocabulary is closed at the six kinds above — `guardrails/
            # asserts.py` and `guardrails/conflict.py` are the only places an
            # `AuditIR` is built — and `audit_predicate` knows exactly the four
            # custom ones, so a seventh kind has no body on *any* target. The
            # guard therefore stays, saying what is actually wrong, and the
            # kind it guards is unreachable from any spec. See
            # logs/T-0003.md D-013.
            msg = (
                f"entity {entity.name!r} audit kind {audit.kind!r} on column "
                f"{audit.column!r} is outside the closed assert: vocabulary "
                "(not_null, enum, min, max, regex, reconcile), so no target has a "
                "predicate to build a check from — refusing rather than approximating "
                "(S-0025/D-3). Fix: this is an internal inconsistency, not a spec "
                "error; a new audit kind needs a lowering in audit_predicate and a "
                "mapping in every emitter"
            )
            raise UnsupportedByTarget(msg)

    return column_tests, model_tests


# ....................... #


def _entity_test_artifacts(
    entity: EntityIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> list[EmittedArtifact]:
    """The checks over one silver model that no ``schema.yml`` entry can carry.

    Four, and they are the four S-0033 and S-0041 already generate for
    SQLMesh — this list and the SQLMesh one are asserted equal, per fixture,
    rather than kept in step by whoever edits them
    (``test_the_two_targets_emit_the_same_audits``):

    - the **collision** audit on a merged entity, which groups by the key and
      counts distinct sources (S-0041/D-5) — the condition the merge is not
      correct without, and the reason a merged entity was SQLMesh-only;
    - the **ingestion-metadata** audit, whose duplicate-identity half is a
      window count and so cannot be a row predicate (S-0033/D-21);
    - one per ``on_fail: fail`` rule, whose body is a union of two populations
      read from two relations (S-0033/D-32, S-0033/D-67).

    The last two were never *refused* here — they were silently absent, under
    S-0033/fixed-pipeline-order-and-lowering's target-coverage sentence. That sentence was written when
    this emitter had no artifact for them; keeping it after the artifact
    exists would leave a step's ``on_fail: fail`` audit emitting while an
    entity's does not, which is one disposition with two answers decided by
    which spec block the rule sits in.

    The **conservation** audit is the fourth, and it arrived with the reject
    table (S-0060/the-reject-table). It was absent for one reason — the refusal above it
    fired first — and that reason is gone, so leaving it out would mean this
    target builds both sides of the routing split and never checks they add
    up. That is the one audit whose absence is invisible: every model
    materializes, every other test passes, and a silently dropped row is
    exactly what nothing else looks for.

    **The ``fail_audits`` leg went live**, and this paragraph used to say it
    never fired. The reasoning was right: an ``on_fail: fail`` rule needs a
    ``quality:`` surface, declaring one opts the entity into coercion routing
    whose implicit ``coercible`` rules default to ``quarantine``, so every
    entity that reaches this line carries a quarantine disposition — and
    ``_refuse_quarantine`` raised first. It said the leg "goes live the day dbt
    grows a reject model", named that as S-0033/fixed-pipeline-order-and-lowering's out-of-scope item, and
    kept the lowering with a test that built the IR directly rather than
    waiting to discover it (`logs/T-0003.md` D-014). S-0060 was that day.
    ``quality_precedence`` alone now emits three of these, and
    ``dirty_corpus`` a fourth.
    """
    relation = references[qualified(ctx.naming, entity.name, Layer.SILVER)]
    artifacts: list[EmittedArtifact] = []

    if collision_audit(entity):
        artifacts.append(
            _singular_test(
                name=f"{entity.name}_source_collision",
                select=_render(collision_audit_select(entity, ctx), references, ctx),
                # S-0041/D-5: blocking, and not configurable to a weaker
                # disposition. A key in two sources is either genuine
                # duplication or a shared key space by accident, and both are
                # refusals.
                blocking=True,
                ctx=ctx,
                note=DBT_COLLISION_NOTE,
            )
        )

    if entity.dedupe is not None or entity.quarantine is not None:
        artifacts.append(
            _singular_test(
                name=f"{entity.name}_ingestion_metadata",
                select=_render(
                    metadata_audit_select(entity, ctx, relation=relation), references, ctx
                ),
                blocking=True,
                ctx=ctx,
            )
        )

    if conservation_audit(entity):
        artifacts.append(
            _singular_test(
                name=f"{entity.name}_conservation",
                select=_render(
                    conservation_audit_select(entity, ctx, relation=relation), references, ctx
                ),
                # Blocking, as it is on SQLMesh: a bronze row in neither side of
                # the split has been silently dropped, which is the failure this
                # package exists to make impossible.
                blocking=True,
                ctx=ctx,
            )
        )

    if key_unique_audit(entity):
        artifacts.append(
            _singular_test(
                name=f"{entity.name}_key_unique",
                # The whole model on every materialization (S-0083/D-6): no
                # dbt incremental strategy hands a test the run's window.
                select=_render(key_unique_audit_select(entity, relation=relation), references, ctx),
                blocking=True,
                ctx=ctx,
            )
        )

    artifacts.extend(
        _singular_test(
            name=name,
            select=_render(select, references, ctx),
            blocking=True,
            ctx=ctx,
        )
        for name, select in fail_audits(entity, ctx, relation=relation)
    )

    return artifacts


# ....................... #


def _mart_test_artifacts(
    mart: MartIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> list[EmittedArtifact]:
    """One singular test per mart assertion (S-0033/D-89).

    Blocking-ness is the clause's own, as it is on SQLMesh: ``fail`` stops the
    build, ``flag`` reports beside it. An assertion aggregates, so there is no
    per-row predicate that expresses "this month's total is out of bounds" and
    therefore no ``schema.yml`` entry that could have carried it.
    """
    relation = references[qualified(ctx.naming, mart.name, Layer.GOLD)]
    return [
        _singular_test(
            name=mart_assert_name(mart, clause),
            select=_render(mart_assert_select(mart, clause, relation=relation), references, ctx),
            blocking=clause.blocking,
            ctx=ctx,
        )
        for clause in mart.asserts
    ]


# ....................... #


def _coverage_test_artifacts(
    ir: ProjectIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> list[EmittedArtifact]:
    """One singular test per coverage check (S-0033/D-90).

    The body joins the referenced entity to the dependent one and groups, which
    is why this was refused: two relations and a ``GROUP BY``, and a schema test
    is neither. Both relations resolve through the reference map — the
    dependent side because it is passed in as this test's own relation, the
    referenced side because it is namespaced and the map rewrites it like any
    other input. dbt orders the test after both, which is what SQLMesh needed
    an explicit ``depends_on`` for.
    """
    artifacts: list[EmittedArtifact] = []

    for check in ir.coverage:
        dependent = coverage_owner(check, ir).from_entity
        relation = references[qualified(ctx.naming, dependent, Layer.SILVER)]
        artifacts.append(
            _singular_test(
                name=coverage_audit_name(check),
                select=_render(
                    coverage_audit_select(check, ir, ctx, relation=relation), references, ctx
                ),
                blocking=check.blocking,
                ctx=ctx,
            )
        )

    return artifacts


# ....................... #


def _step_test_artifacts(
    ir: ProjectIR, ctx: EmitContext, references: dict[QualifiedName, str]
) -> list[EmittedArtifact]:
    """Step-output audits as singular tests (S-0034/D-39, S-0034/D-40).

    Both kinds are whole-query checks — a join between sibling outputs, or an
    ``on_fail: fail`` rule's blocking body — and neither is a row predicate,
    which is the whole of why they were refused.

    ``quality_audits`` is told how this target spells "the relation this audit
    judges": a ``ref()`` rather than SQLMesh's ``@this_model`` macro, so the
    body is built with dbt's spelling from the start (S-0043/D-10).
    ``consistency_audits`` needs no such resolver — it compares two siblings,
    and both are namespaced relations the reference map already rewrites.
    """

    def output_reference(output: StepOutputIR) -> str:
        return references[step_output_relation(output, ctx)]

    artifacts: list[EmittedArtifact] = []

    for step in ir.steps:
        # `is not SQL_MODEL`, matching `_step_artifacts`, rather than the
        # `is SQL_MACRO` the SQLMesh side skips on: Tier 3 has no `ref()` in
        # the reference map, so a Tier 3 step reaching `output_reference`
        # would be a KeyError rather than a refusal. `refuse_python_models`
        # runs first today and makes that unreachable — which is exactly why
        # the condition should not be the one that depends on it.
        if step.kind is not StepKind.SQL_MODEL:
            continue
        for body in (
            *consistency_audits(step, ctx),
            *quality_audits(step, ir, ctx, self_relation=output_reference),
        ):
            artifacts.append(
                _singular_test(
                    name=body.name,
                    select=_render(body.select, references, ctx),
                    blocking=body.blocking,
                    ctx=ctx,
                )
            )

    return artifacts


# ....................... #


def _schema_entry(entity: EntityIR, name: str, ctx: EmitContext) -> dict[str, object]:
    column_tests, model_tests = _entity_tests(entity, ctx)
    entry: dict[str, object] = {"name": name}

    # dbt has no first-class owner field, so `meta` is where the ecosystem puts
    # one (S-0062/owner). Absent rather than null when nothing is declared:
    # every project before this RFC has no owner at all, and an empty `meta` on
    # every model would move every existing golden to say nothing new.
    if entity.owner is not None:
        entry["meta"] = {"owner": entity.owner}

    if entity.grants is not None:
        # In the schema entry rather than `dbt_project.yml`, which is the other
        # place dbt reads a `+grants` config from. Both work; this one keeps a
        # node's three annotations in one document instead of naming the same
        # model in two files, and it is where the owner above already is
        # (logs/T-0050.md). An empty list is emitted rather than skipped — that
        # is D6, and dbt reads `{select: []}` as "no role", not as silence.
        entry["config"] = {"grants": {"select": list(entity.grants.select)}}

    if model_tests:
        entry["data_tests"] = model_tests

    # Tests, classifications and annotations are three reasons for a column to
    # appear, and the entry is one list — a column with several must be one
    # entry carrying them all, not entries dbt would read as duplicates.
    by_name = {column.name: column for column in entity.columns}
    named = sorted(set(column_tests) | {name for name, column in by_name.items() if _noted(column)})

    if named:
        entry["columns"] = [
            {
                **_column_entry(column, by_name[column]),
                **({"data_tests": column_tests[column]} if column in column_tests else {}),
            }
            for column in named
        ]

    return entry


# ....................... #


def _noted(column: ColumnIR) -> bool:
    """Whether a column carries anything `schema.yml` writes about it besides
    tests: a classification, a description or synonyms (S-0094/D-5). A label
    has no dbt slot."""

    return (
        column.classification is not None or column.description is not None or bool(column.synonyms)
    )


# ....................... #


def _column_entry(name: str, column: ColumnIR) -> dict[str, object]:
    """``{name, description?, meta?}`` for one column, ``meta`` holding its
    classification and synonyms (S-0062, S-0094/D-5). Synonyms never go into
    the description, and no model's SQL reads any of it (S-0094/D-1)."""

    meta = {
        **({"classification": column.classification} if column.classification is not None else {}),
        **({"synonyms": list(column.synonyms)} if column.synonyms else {}),
    }
    return {
        "name": name,
        **({"description": column.description} if column.description is not None else {}),
        **({"meta": meta} if meta else {}),
    }


# ....................... #


def _mart_metadata_entry(
    mart: MartIR, ctx: EmitContext, sources: dict[tuple[str, str], ColumnIR]
) -> dict[str, object]:
    """A mart's `schema.yml` entry — the metadata half only.

    A mart carries no schema entry otherwise: its tests are singular tests of
    their own and its columns are the entity columns it flattened. So this
    entry exists exactly when there is metadata to put in it, and the quality
    mart and rollups — which have no authored node — never have any.
    """

    relation = qualified(ctx.naming, mart.name, Layer.GOLD).relation
    entry: dict[str, object] = {"name": relation}

    if mart.owner is not None:
        entry["meta"] = {"owner": mart.owner}

    if mart.grants is not None:
        entry["config"] = {"grants": {"select": list(mart.grants.select)}}

    # A mart column carries the description and synonyms of the column it was
    # flattened from, prefixed or not, listed for the first time (S-0094/D-7).
    # Its classification stays the entity's, as S-0062 already routes it.
    annotated = [
        _column_entry(column.name, replace(source, classification=None))
        for column in mart.columns  # sorted by name on MartIR
        if (source := sources.get((column.source_entity, column.source_column))) is not None
        and (source.description is not None or source.synonyms)
    ]
    if annotated:
        entry["columns"] = annotated

    return entry


# ....................... #


def _schema_artifact(ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact | None:
    models: list[object] = []
    snapshots: list[object] = []

    for entity in ir.entities:  # sorted by name on ProjectIR
        # Audits *or* metadata. The gate was audits alone, which is why a
        # project with no quality rules has no `schema.yml` at all — and an
        # owner declared on such an entity would have had nowhere to go
        # (S-0062/owner; logs/T-0050.md). Adding an owner therefore makes the
        # file appear for projects that have none today.
        if (
            not entity.audits
            and entity.owner is None
            and entity.grants is None
            and not any(_noted(column) for column in entity.columns)
        ):
            continue
        if entity.scd is SCDKind.TYPE2:
            snapshots.append(_schema_entry(entity, f"{entity.name}_snapshot", ctx))
        else:
            relation = qualified(ctx.naming, entity.name, Layer.SILVER).relation
            models.append(_schema_entry(entity, relation, ctx))

    # A granted entity's reject relation is granted with it. The reject model
    # is a *separate* dbt model, so the entity's own entry does not reach it —
    # and a reject table left open while the silver table is closed publishes
    # exactly the rows an author restricted. SQLMesh got this in the same
    # commit that added grants because there the reject model is rendered
    # through the same envelope; here it is a second entry, and it was missing
    # (PR #112 review).
    #
    # Grants only: an owner and a classification say something about the entity
    # that its reject rows do not restate, and dbt reads a `meta:` on a model
    # nobody queries directly as noise.
    models.extend(
        {
            "name": qualified(ctx.naming, reject_relation(entity), Layer.SILVER).relation,
            "config": {"grants": {"select": list(entity.grants.select)}},
        }
        for entity in ir.entities
        if entity.grants is not None and entity.quarantine is not None
    )

    # A mart's owner reaches the same document, as its own `models:` entry.
    # In the config line instead would mean interpolating an authored string
    # into a Jinja call — `{{ config(meta={'owner': '...'}) }}` — where a
    # spelling D8 explicitly permits (`o'brien@example.com`) ends the call
    # early. Here the quoting is the YAML dumper's. Marts carry no schema entry
    # otherwise, so one appears only for a mart that declares an owner; the
    # quality mart and rollups have no authored node and so never do.
    sources = source_columns(ir)
    models.extend(
        mart_entry
        for mart in ir.marts
        if (mart_entry := _mart_metadata_entry(mart, ctx, sources)).keys() - {"name"}
    )

    # A rollup declares its own audience (S-0062/D-12) and does not inherit
    # its parent's, so it gets its own entry when it declares one.
    models.extend(
        {
            "name": qualified(ctx.naming, rollup.name, Layer.GOLD).relation,
            "config": {"grants": {"select": list(rollup.grants.select)}},
        }
        for rollup in ir.rollups
        if rollup.grants is not None
    )

    # An exported model is `access: public` (S-0002/D-1): a two-argument
    # `ref()` from another dbt project resolves only against a public model,
    # and dbt's default is `protected`. Merged into the entry a model already
    # has, or an entry of its own — the exported surface is what the boundary
    # publishes, not what happened to carry audits. A snapshot takes no
    # `access`, so an exported SCD2 entity's snapshot is left as it is; dbt
    # cannot reference one across projects either way (PR #172 review).
    if ir.exports is not None:
        public: set[str] = set()
        for entity in ir.entities:
            if entity.name in ir.exports.entities and entity.scd is not SCDKind.TYPE2:
                public.add(qualified(ctx.naming, entity.name, Layer.SILVER).relation)
        for mart in ir.marts:
            if mart.name in ir.exports.marts:
                public.add(qualified(ctx.naming, mart.name, Layer.GOLD).relation)
        for entry in models:
            if isinstance(entry, dict) and entry.get("name") in public:
                entry["access"] = "public"
                public.discard(entry["name"])
        models.extend({"name": name, "access": "public"} for name in sorted(public))

    if not models and not snapshots:
        return None

    document: dict[str, object] = {"version": 2}

    if models:
        document["models"] = models

    if snapshots:
        document["snapshots"] = snapshots

    return EmittedArtifact.create(
        path="models/schema.yml",
        content=_header(ctx) + _yaml(document),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


#: dbt's freshness ``period`` vocabulary, and what each unit of the spec's
#: duration grammar becomes in it. **There is no week**, so ``2w`` is emitted as
#: fourteen days — the conversion lives here, at the boundary with the target,
#: rather than narrowing a grammar ``quarantine.retention`` shares (S-0064/D-3;
#: logs/T-0047.md).
_DBT_PERIOD: Final[dict[str, tuple[int, str]]] = {
    "h": (1, "hour"),
    "d": (1, "day"),
    "w": (7, "day"),
}


def _dbt_after(duration: str) -> dict[str, object]:
    """``"6h"`` -> ``{"count": 6, "period": "hour"}``, ``"2w"`` -> 14 days.

    ``count`` before ``period`` because that is dbt's own spelling in its
    documentation, and the emitted document is read by people as well as
    parsers. Both key orders parse; only one of them looks like the thing it
    was copied from.
    """

    multiplier, period = _DBT_PERIOD[duration[-1]]

    return {"count": int(duration[:-1]) * multiplier, "period": period}


def _freshness_entry(freshness: FreshnessIR | None, ctx: EmitContext) -> dict[str, object]:
    """The two keys a dbt table entry gains for a declared threshold, or
    nothing at all (S-0064/targets).

    The column is ``_ingested_at``, and it is safe to name unconditionally
    precisely because the guardrail refused every configuration where it is not
    required: a threshold is admitted only on a mapping whose entity
    quarantines or dedupes, and S-0033/D-21 makes all three ingestion columns
    mandatory there.

    **It is emitted cast, not bare** (``logs/T-0047.md``). ``_ingested_at`` is a
    bronze landing column, and D21 requires it to *exist*; what asserts it is a
    timestamp is a generated audit that ``TRY_CAST``s it, which is why every
    other emitted reference to it goes through a cast too. Handed the bare
    name, dbt refuses the check at run time — *expected a timestamp value ...
    received value of type 'str'* — on a project that compiled clean, which is
    the failure §5.2's refusal exists to prevent, met one layer down.
    ``loaded_at_field`` is interpolated into the adapter's
    ``SELECT MAX(...)``, so an expression is what it takes.

    A plain cast rather than the audit's ``TRY_CAST``: an uncastable value must
    fail the freshness check loudly, and the blocking ingestion audit —
    mandatory on exactly the entities where a threshold is admitted — is what
    already names the offending rows.

    An empty dict for an absent block, so the caller merges rather than
    branches — and so ``sources.yml`` for a project that declares nothing is
    byte-identical to what it was before this key existed (D5).
    """

    if freshness is None:
        return {}

    loaded_at = exp.cast(exp.column("_ingested_at"), exp.DataType.build("TIMESTAMP"))

    return {
        "loaded_at_field": ctx.dialect.render(loaded_at),
        "freshness": {
            "warn_after": _dbt_after(freshness.warn_after),
            "error_after": _dbt_after(freshness.error_after),
        },
    }


# ....................... #


def _sources_artifact(ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact | None:
    relations_by_namespace: dict[tuple[str | None, str], dict[str, FreshnessIR | None]] = {}

    # One ``source()`` per mapping (S-0041/D-20): a merged entity reads every
    # relation its branches do, and a sources.yml naming only the first would
    # leave dbt unable to resolve the rest.
    #
    # The threshold is keyed by the *physical* relation, which is the grain dbt
    # gives it — one table entry per relation, however many mappings read it.
    # The first threshold seen wins, and D2a is what makes that safe rather
    # than arbitrary: two mappings disagreeing about one relation are refused at
    # the guardrail stage, so there is at most one threshold to see. A silent
    # sibling must not erase it, which is why this is `or` and not assignment.
    for entity in ir.entities:
        for origin in entity.sources:
            physical = qualified(ctx.naming, origin.relation, Layer.BRONZE)
            tables = relations_by_namespace.setdefault(physical[:2], {})
            tables[physical.relation] = tables.get(physical.relation) or origin.freshness

    if not relations_by_namespace:
        return None

    claimed: dict[str, tuple[str | None, str]] = {}
    for catalog, namespace in sorted(
        relations_by_namespace, key=lambda key: (key[0] or "", key[1])
    ):
        other = claimed.setdefault(_source_name(catalog, namespace), (catalog, namespace))
        if other != (catalog, namespace):
            msg = (
                f"bronze relations in {_spelled(*other)} and {_spelled(catalog, namespace)} "
                f"would both be the dbt source {_source_name(catalog, namespace)!r}, and dbt "
                "cannot tell two sources of one name apart (S-0025/D-23). Fix: rename the "
                "catalog or the namespace the naming policy gives one of them"
            )
            raise UnsupportedByTarget(msg)

    document: dict[str, object] = {
        "version": 2,
        "sources": [
            {
                "name": _source_name(catalog, namespace),
                **({"database": catalog} if catalog is not None else {}),
                "schema": namespace,
                "tables": [
                    {"name": table} | _freshness_entry(tables[table], ctx)
                    for table in sorted(tables)
                ],
            }
            for (catalog, namespace), tables in sorted(
                relations_by_namespace.items(), key=lambda item: (item[0][0] or "", item[0][1])
            )
        ],
    }
    return EmittedArtifact.create(
        path="models/sources.yml",
        content=_header(ctx) + _yaml(document),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


def _exposures_artifact(ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact | None:
    """``models/exposures.yml`` — the declared consumers, as dbt exposures
    (S-0063/targets).

    The one target that gets anything for an exposure, and not because the
    others degrade: Cube's consumers *are* the API's callers, and SQLMesh's
    nearest thing is a model tag, which is a label rather than an edge. Neither
    has the concept, so there is nothing there to fail to build (S-0063/D-4).

    **A metric dependency lowers to the marts that serve it**, and this is a
    departure from §5.1's emitted block, measured rather than argued: a
    ``metric('…')`` entry makes ``dbt parse`` fail outright — *depends on a
    metric named 'gross_revenue' which was not found* — because this emitter
    declares no metrics at all. dbt's metrics come from semantic models, which
    are MetricFlow's surface and not this one's. Lowering to the serving marts
    keeps the artifact buildable and says something true: the models this
    dashboard's numbers come from. Where several marts serve one measure they
    are all named, which overstates rather than omits — the safe direction for
    a question asked as ``dbt ls --select +exposure:*``.

    The declared metric names are carried in ``meta`` so the artifact still
    records what was authored, which the mart refs alone would lose
    (logs/T-0038.md).
    """

    if not ir.exposures:
        return None

    serving: dict[str, list[str]] = {}
    # A mart's relation as `depends_on` spells it: the local `ref()`, or the
    # two-argument one for a mart another project built (S-0002/D-2, D-9).
    references: dict[str, str] = {}

    for mart in ir.marts:
        relation = qualified(ctx.naming, mart.name, Layer.GOLD).relation
        references[mart.name] = f"ref('{relation}')"
        for measure in mart.measures:
            serving.setdefault(measure, []).append(references[mart.name])

    for up in ir.upstream:  # sorted by alias on ProjectIR
        for mart in up.marts:
            relation = qualified(ctx.naming, mart.name, Layer.GOLD).relation
            references[mart.name] = f"ref('{_upstream_project(up)}', '{relation}')"
            for measure in mart.measures:
                serving.setdefault(measure, []).append(references[mart.name])

    declared = set(references)
    documents: list[dict[str, object]] = []

    for exposure in ir.exposures:  # sorted by name on ProjectIR
        # `guaranteed` rather than a filter: D2 refuses an exposure naming a
        # mart the project does not declare, and the guardrail stage raises
        # before an emitter runs — so a name that is not here means that
        # refusal stopped working, and dropping it silently would emit an
        # exposure short one `ref()` with nothing to say so.
        relations = {
            references[
                guaranteed(
                    (name for name in declared if name == mart),
                    expected=f"mart {mart!r}, named by exposure {exposure.name!r}",
                    by="the dangling-exposure guardrail (S-0063/D-2)",
                )
            ]
            for mart in exposure.marts
        }
        # A metric, unlike a mart, may legitimately be served by no mart at
        # all — an unreachable one, or one no gold relation stores — and then
        # it reaches `meta` and nothing else.
        relations.update(
            relation for metric in exposure.metrics for relation in serving.get(metric, ())
        )

        document: dict[str, object] = {
            "name": exposure.name,
            "type": exposure.kind.value,
            "owner": {"email": exposure.owner},
        }

        if exposure.url is not None:
            document["url"] = exposure.url

        if exposure.metrics:
            document["meta"] = {"bloomery_metrics": list(exposure.metrics)}

        document["depends_on"] = sorted(relations)
        documents.append(document)

    return EmittedArtifact.create(
        path="models/exposures.yml",
        content=_header(ctx) + _yaml({"version": 2, "exposures": documents}),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


def _entity_model(entity: EntityIR, relation: str) -> str:
    """The model an entity's rows are in.

    An SCD2 entity's rows live in the snapshot, which is the only thing dbt
    builds for it — so a reference to the *entity* has to resolve there.
    Referencing ``relation`` would name a model this target never emits, and
    dbt would refuse the project. One answer for both a local entity and an
    imported one: an upstream compiled on this target built the same snapshot,
    and a second rule here is how the two spellings come to disagree.
    """

    return f"{entity.name}_snapshot" if entity.scd is SCDKind.TYPE2 else relation


# ....................... #


def _upstream_project(up: UpstreamIR) -> str:
    """The dbt project name a cross-project ``ref()`` names (S-0002/D-10).

    The upstream's **exported** name, never the local alias: dbt resolves the
    first argument of a two-argument ``ref()`` against the producing project's
    own ``dbt_project.yml``, so the alias — the downstream's private spelling
    (D2) — resolves only where the two happen to coincide.

    An upstream that exports no name is refused here rather than emitted. The
    alternative is a ``dependencies.yml`` and a ``ref()`` naming a project dbt
    cannot find: a tree that parses as bloomery output and fails in dbt, where
    the fix — a name in the *upstream's* export list — is furthest away.
    """

    if up.name is None:
        msg = (
            f"imports from {up.alias!r}, which exports no project name. dbt names the "
            f"producing project in a cross-project ref() and in dependencies.yml, and "
            f"the local alias is this project's own spelling of the upstream rather than "
            f"its identity (S-0002/D-2) — so there is nothing here that dbt could "
            f"resolve. Fix: add `name:` to the upstream's exports document, or emit this "
            f"project for a target that names the relation instead (S-0002/D-10)"
        )
        raise UnsupportedByTarget(msg)

    return up.name


# ....................... #


def _named(table: Expression) -> QualifiedName:
    """The name a lowered table reference carries, catalog and all, as the
    reference map keys it. A statement's target may be an ``INSERT``'s column
    list rather than a table, which names no namespace and so keys nothing."""

    return QualifiedName(table.text("catalog") or None, table.text("db"), table.name)


# ....................... #


def _source_name(catalog: str | None, namespace: str) -> str:
    """The dbt source that holds a bronze namespace: the namespace itself, or
    prefixed by its catalog, so one namespace in two catalogs is two sources
    rather than one name dbt refuses twice (S-0025/D-23)."""

    return namespace if catalog is None else f"{catalog}_{namespace}"


# ....................... #


def _spelled(catalog: str | None, namespace: str) -> str:
    return f"namespace {namespace!r}" + ("" if catalog is None else f" of catalog {catalog!r}")


# ....................... #


def _target_database(physical: QualifiedName) -> str:
    """A snapshot's ``target_database=`` config argument, or nothing in the
    engine's default catalog."""

    return "" if physical.catalog is None else f"target_database='{physical.catalog}', "


# ....................... #


def _reference_map(ir: ProjectIR, ctx: EmitContext) -> dict[QualifiedName, str]:
    """``(namespace, relation)`` → the dbt reference that resolves to it
    (S-0025/D-20).

    Keyed on what the *lowered SQL* says, because that is what the rewrite has
    to match: shared lowering builds every input as ``exp.table_(relation,
    db=namespace)`` under the naming policy, identically for both targets, and
    the dbt emitter's job is to say the same thing in dbt's vocabulary rather
    than to lower differently.

    A namespace-less table is never mapped. Nothing here can produce one — the
    naming policy always answers with a namespace — and the exclusion is what
    keeps a CTE reference (``FROM _quality_order``, which parses as a table
    with no ``db``) from being mistaken for a model.
    """
    references: dict[QualifiedName, str] = {}

    def add(physical: QualifiedName, reference: str) -> None:
        if physical.namespace:
            references[physical] = reference

    def ref(physical: QualifiedName) -> str:
        return f"{{{{ ref('{physical.relation}') }}}}"

    for entity in ir.entities:
        for origin in entity.sources:
            physical = qualified(ctx.naming, origin.relation, Layer.BRONZE)
            source = _source_name(physical.catalog, physical.namespace)
            add(physical, f"{{{{ source('{source}', '{physical.relation}') }}}}")

    for entity in ir.entities:
        physical = qualified(ctx.naming, entity.name, Layer.SILVER)
        add(physical, f"{{{{ ref('{_entity_model(entity, physical.relation)}') }}}}")

    for step in ir.steps:
        if step.kind is not StepKind.SQL_MODEL:
            continue
        for output in step.outputs:
            physical = step_output_relation(output, ctx)
            add(physical, ref(physical))

    # The reject tables and reconcile models are relations like any other, and
    # the quality mart counts over both. Left out of this map they would reach
    # the mart as literal `silver.<name>` — no dependency edge for dbt to order
    # by, and a `FROM` naming a schema the model was not materialized into,
    # which is S-0025/D-20's finding restated. Found by the build tier, which
    # is the only thing that can see it.
    for entity in ir.entities:
        if entity.quarantine is None:
            continue
        add(physical := qualified(ctx.naming, reject_relation(entity), Layer.SILVER), ref(physical))

    for check in ir.reconcile:
        add(
            physical := qualified(ctx.naming, reconcile_relation(check), Layer.SILVER),
            ref(physical),
        )

    for mart in ir.marts:
        add(physical := qualified(ctx.naming, mart.name, Layer.GOLD), ref(physical))

    for rollup in ir.rollups:
        add(physical := qualified(ctx.naming, rollup.name, Layer.GOLD), ref(physical))

    if ir.date_dimension is not None:
        name = ir.date_dimension.name
        add(
            physical := qualified(ctx.naming, name, Layer.GOLD)._replace(relation=name),
            ref(physical),
        )

    # An imported node's relation is the upstream's, named under the policy
    # both projects share (S-0002/D-7), and dbt's way of naming a relation
    # another project builds is the two-argument `ref()` (S-0002/D-2) — a
    # project component on the call rather than a second kind of reference.
    # `_dependencies_artifact` declares the projects these name; without it
    # dbt cannot resolve one. A local name colliding with an imported one is
    # refused at compile, so no entry here overwrites one above.
    for up in ir.upstream:  # sorted by alias on ProjectIR
        project = _upstream_project(up)
        for entity in up.entities:
            physical = qualified(ctx.naming, entity.name, Layer.SILVER)
            model = _entity_model(entity, physical.relation)
            add(physical, f"{{{{ ref('{project}', '{model}') }}}}")
        for mart in up.marts:
            physical = qualified(ctx.naming, mart.name, Layer.GOLD)
            add(physical, f"{{{{ ref('{project}', '{physical.relation}') }}}}")

    return references


# ....................... #


def _dependencies_artifact(ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact | None:
    """``dependencies.yml`` — the projects a cross-project ``ref()`` names
    (S-0002/D-2), or ``None`` where this project imports nothing.

    Each entry is the upstream's **exported** project name (S-0002/D-10), which
    is the name dbt resolves a cross-project ``ref()`` against — the local alias
    is this project's own spelling of the upstream and says nothing about who it
    is (D2). An upstream that exports no name is refused by
    :func:`_upstream_project` rather than written out unresolvable.
    """

    if not ir.upstream:
        return None

    # dbt resolves a cross-project `ref()` by project name, and requires the
    # names in an account to be distinct: two upstreams exporting one name
    # would be one `dependencies.yml` entry and one `ref()` target for two
    # different producers, and an upstream named like this project would be
    # this project. Refused here, where the identity is used, rather than
    # emitted as a tree dbt loads and then cannot tell apart.
    own = ir.exports.name if ir.exports and ir.exports.name else "bloomery"
    claimed: dict[str, str] = {}

    for up in ir.upstream:
        name = _upstream_project(up)
        other = claimed.get(name)

        if other is not None or name == own:
            holder = f"the alias {other!r}" if other is not None else "this project itself"
            msg = (
                f"imports from {up.alias!r}, whose exported dbt project name {name!r} is "
                f"already the name of {holder}. dbt resolves a cross-project ref() by "
                f"project name and needs each one distinct. Fix: give the producing "
                f"projects distinct `name:` entries in their exports documents (S-0002/D-10)"
            )
            raise UnsupportedByTarget(msg)

        claimed[name] = up.alias

    return EmittedArtifact.create(
        path="dependencies.yml",
        content=_header(ctx) + _yaml({"projects": [{"name": name} for name in claimed]}),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


def _render(node: Expression, references: dict[QualifiedName, str], ctx: EmitContext) -> str:
    """Render one lowered SELECT with its inputs stated as dbt references.

    Every model body goes through here rather than through ``ctx.dialect.render``
    directly: a body that reached a file with a literal relation name is exactly
    the defect D20 closes, and a new artifact kind forgetting the rewrite is the
    way it would come back.

    A table the map does not know is **left alone** rather than guessed at. Only
    two kinds reach that branch: a table function (``GENERATE_SERIES`` in the
    date dimension, which parses as a table with no name at all) and a relation
    a step body names that this project does not build. Inventing a ``ref()``
    for the second would name a model dbt cannot find and refuse the whole
    project — the literal name is the honest rendering of "bloomery did not
    write this relation".
    """
    node = node.copy()

    for table in node.find_all(exp.Table):
        reference = references.get(_named(table))
        if reference is None:
            continue
        # `to_identifier(..., quoted=False)` is what lets the braces survive
        # rendering — the same device `_this_model` uses for `@this_model`,
        # which sqlglot would otherwise quote into a literal identifier.
        replacement = exp.Table(this=exp.to_identifier(reference, quoted=False))
        alias = table.args.get("alias")
        if alias is not None:
            replacement.set("alias", alias)
        table.replace(replacement)

    return ctx.dialect.render(node)


# ....................... #


_SCHEMA_MACRO = """\
{% macro generate_schema_name(custom_schema_name, node) -%}
{%- if custom_schema_name is none -%}
{{ target.schema }}
{%- else -%}
{{ custom_schema_name | trim }}
{%- endif -%}
{%- endmacro %}
"""


def _schema_macro_artifact(ctx: EmitContext) -> EmittedArtifact:
    """The override that keeps the naming policy owning namespaces (D20).

    dbt's default ``generate_schema_name`` returns ``<target.schema>_<custom>``,
    so a model configured ``+schema: silver`` against a target schema ``main``
    materializes at ``main_silver`` — while ``sources.yml``, which does not go
    through this macro at all, still says ``bronze``. Half the project would
    honour the naming policy and half would not.

    Returning the configured schema verbatim is what makes ``ref()`` resolve to
    the relation :meth:`NamingPolicy.relation` names. Without it, adopting
    ``ref()`` really would cost the naming port its ownership — which is the
    objection S-0026/D-22 raised against doing so, and this is its answer
    rather than its acceptance.
    """

    return EmittedArtifact.create(
        path="macros/generate_schema_name.sql",
        content=(
            "-- Generated by bloomery — do not edit.\n"
            f"-- fingerprint: {ctx.fingerprint}\n{_SCHEMA_MACRO}"
        ),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


def _expression_macro_artifact(ctx: EmitContext) -> EmittedArtifact:
    """The generic test the ``min``/``max``/``regex``/``reconcile`` audits
    name. :data:`ArtifactKind.AUDIT` rather than ``CONFIG``: it is the custom
    audit *body* for this target, the exact counterpart of the
    ``audits/<name>.sql`` file the SQLMesh emitter writes for the same three
    kinds — and, like it, built from :func:`audit_predicate` so the two targets
    cannot drift (S-0025/D-16)."""

    return EmittedArtifact.create(
        path=f"macros/{_EXPRESSION_TEST}.sql",
        content=(
            "-- Generated by bloomery — do not edit.\n"
            f"-- fingerprint: {ctx.fingerprint}\n{_EXPRESSION_TEST_MACRO}"
        ),
        kind=ArtifactKind.AUDIT,
    )


# ....................... #


#: The operator contract, in the emitted project (S-0043/blocking-and-the-two-honest-weakenings, S-0043 (§10)).
#:
#: It is on the dbt docs page too, and that is not enough on its own: the page
#: is read by whoever compiled the project, and this file is read by whoever
#: *runs* it, who may be neither the same person nor a bloomery user at all.
#: `dbt run` on a bloomery project materializes every model with every check
#: unevaluated, and nothing else in the emitted bytes would say so.
_OPERATOR_CONTRACT = """\
# Build this project with `dbt build`, not `dbt run`. Every check bloomery
# generates is a test — schema tests under models/schema.yml and singular tests
# under tests/ — and `dbt run` does not run tests, so `dbt run` produces models
# with their data-quality gates unevaluated. Some of those gates are the
# correctness condition of the model they guard, not an optional report.
#
# `--warn-error` promotes the other direction: a check bloomery emitted as
# `severity=warn` (an `on_fail: flag` rule) fails the build under that flag.
"""


#: What an unnamed project is called. A project that exports no name is not
#: referenced across a boundary — the refusal in :func:`_upstream_project` is
#: the other half of that — so any constant would do; this one is what every
#: emitted project was called before a name could be exported (S-0002/D-10).
_DEFAULT_PROJECT = "bloomery"


def _assert_placeable(
    namespaces: tuple[tuple[str, ...], ...], artifacts: list[EmittedArtifact]
) -> None:
    """Refuse the two placements dbt cannot express (S-0025/D-23).

    dbt names a model or snapshot by its file alone, across folders, so two
    relations of one name are one resource however their namespaces or
    catalogs differ. And `dbt_project.yml` configures a directory by its name:
    a catalog's directory named like a namespace of the default catalog is one
    key, whose `+database` would reach the default catalog's models too.
    """
    by_name: dict[str, list[str]] = {}
    for artifact in artifacts:
        if artifact.path.startswith(("models/", "snapshots/")) and artifact.path.endswith(".sql"):
            stem = artifact.path.rsplit("/", 1)[-1].removesuffix(".sql")
            by_name.setdefault(stem, []).append(artifact.path)
    shared = {name: paths for name, paths in by_name.items() if len(paths) > 1}

    if shared:
        name, paths = min(shared.items())
        msg = (
            f"{' and '.join(paths)} are both the dbt model {name!r}: dbt names a model by "
            "its file across every folder, so two relations of one name cannot both be "
            "built, whatever namespace or catalog the naming policy gives them "
            "(S-0025/D-23). Fix: have the naming policy give them different relation names"
        )
        raise UnsupportedByTarget(msg)

    catalogs = {parts[0] for parts in namespaces if len(parts) == 2}
    plain = {parts[0] for parts in namespaces if len(parts) == 1}

    if overlap := sorted(catalogs & plain):
        msg = (
            f"{overlap[0]!r} is both a catalog and a namespace of the default catalog, so "
            f"`models/{overlap[0]}/` would be one directory in dbt_project.yml and its "
            "`+database` would move the default catalog's models (S-0025/D-23). Fix: give "
            "the catalog or the namespace another name in the naming policy"
        )
        raise UnsupportedByTarget(msg)


# ....................... #


def _project_artifact(
    ctx: EmitContext, namespaces: tuple[tuple[str, ...], ...], exported: str | None = None
) -> EmittedArtifact:
    name = exported or _DEFAULT_PROJECT
    document: dict[str, object] = {
        "name": name,
        "version": "1.0.0",
        "profile": "bloomery",
        "model-paths": ["models"],
        "snapshot-paths": ["snapshots"],
        # Declared though they match dbt's default, exactly as `model-paths`
        # and `snapshot-paths` above are: the emitted project states its own
        # layout rather than inheriting one that a later dbt could change.
        # Neither declaration is what makes discovery work — dbt already looks
        # in `macros/` and `tests/` — so removing one would not break the
        # emitted project, and that is precisely why the claim under test is
        # "the layout is stated", not "the tests are found".
        "macro-paths": ["macros"],
        "test-paths": ["tests"],
        # S-0086/D-2: what a replay macro compares its own fingerprint with.
        "vars": {"bloomery_fingerprint": ctx.fingerprint},
    }

    if namespaces:
        # One `+schema` per model directory, the directory *being* the
        # namespace the naming policy chose (D20). With the
        # `generate_schema_name` override this puts each model in exactly the
        # relation `NamingPolicy.relation` names — which is what makes the
        # `ref()` in a downstream model resolve to the same relation the
        # SQLMesh target writes.
        # Keyed by the project's own name, which is what dbt matches a `models:`
        # block against: keyed by anything else the block governs no model, and
        # the relation lands wherever dbt's default schema puts it.
        # A relation in a named catalog lives one directory deeper,
        # `models/<catalog>/<namespace>/`, and the catalog's directory carries
        # `+database` the way the namespace's carries `+schema` (S-0025/D-23).
        models: dict[str, object] = {}
        catalogs: dict[str, dict[str, object]] = {}
        for *catalog, namespace in namespaces:
            if catalog:
                tree = catalogs.setdefault(catalog[0], {"+database": catalog[0]})
                tree[namespace] = {"+schema": namespace}
            else:
                models[namespace] = {"+schema": namespace}
        document["models"] = {name: models | catalogs}

    return EmittedArtifact.create(
        path="dbt_project.yml",
        content=_header(ctx) + _OPERATOR_CONTRACT + _yaml(document),
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


class DbtEmitter:
    """S-0025/dbt-emitter-compatibility: the port-abstraction proof (S-0025/D-5) — same
    lowered SELECTs as SQLMesh, dbt envelopes, honest refusals per construct."""

    name = "dbt"

    # ....................... #

    def emit(self, ir: ProjectIR, ctx: EmitContext) -> tuple[EmittedArtifact, ...]:
        """Lower every entity to a model (SCD type 2 → snapshot), every mart
        and the date dimension to gold models, audits to ``schema.yml``, plus
        the project scaffold and bronze sources; artifacts sorted by path,
        content ending in exactly one newline (S-0020/determinism-rules-package-wide rule 5)."""
        refuse_python_models(ir, "dbt")
        # The import guard (S-0002/D-10): asked of every upstream, before any
        # artifact is built, because an upstream whose nodes nothing references
        # still reaches `dependencies.yml` — and half a tree written before the
        # refusal is a tree somebody runs.
        for up in ir.upstream:
            _upstream_project(up)
        references = _reference_map(ir, ctx)
        # The lookup view (S-0002/D-2): a mart base is the only construct that
        # can name an imported node — a rollup's parent must be a mart this
        # document declares (S-0065/D-10), so a rollup over an imported mart is
        # refused before emit sees it. What is built stays `ir`'s own — an
        # imported relation is the upstream's to build.
        composed = with_imported(ir)
        artifacts: list[EmittedArtifact] = list(_step_artifacts(ir, ctx, references))
        artifacts.extend(_step_test_artifacts(ir, ctx, references))

        for entity in ir.entities:
            # A step output is an entity in the DAG (S-0034/D-36) but its rows
            # are the step's to write, and its lowered `expr` is the column
            # referring to itself — emitting the ordinary entity model here
            # would produce a model selecting from the relation it defines.
            if entity.produced_by is not None:
                continue
            # Before the SCD2 branch, which returns to the loop: a snapshot
            # entity carries checks like any other, and its reference resolves
            # to the snapshot because that is where its rows are.
            artifacts.extend(_entity_test_artifacts(entity, ctx, references))
            if entity.quarantine is not None:
                artifacts.extend(_reject_artifacts(entity, ctx, references))

            if entity.scd is SCDKind.TYPE2:
                artifacts.append(_snapshot_artifact(entity, ctx, references))
                continue
            physical = qualified(ctx.naming, entity.name, Layer.SILVER)
            artifacts.append(
                _model_artifact(
                    path=f"models/{physical.path}.sql",
                    config_line=_config_line(entity.materialization, entity.key),
                    select=_render(entity_select(entity, ctx), references, ctx),
                    ctx=ctx,
                )
            )

        for check in ir.reconcile:
            artifacts.extend(_reconcile_artifacts(check, ir, ctx, references))

        artifacts.extend(_mart_artifact(mart, composed, ctx, references) for mart in ir.marts)
        artifacts.extend(
            _rollup_artifact(rollup, composed, ctx, references) for rollup in ir.rollups
        )

        for mart in ir.marts:
            artifacts.extend(_mart_test_artifacts(mart, ctx, references))

        artifacts.extend(_coverage_test_artifacts(ir, ctx, references))

        if ir.date_dimension is not None:
            artifacts.append(_dim_date_artifact(ir.date_dimension, ctx, references))

        schema = _schema_artifact(ir, ctx)

        for optional in (
            schema,
            _sources_artifact(ir, ctx),
            _exposures_artifact(ir, ctx),
            _dependencies_artifact(ir, ctx),
        ):
            if optional is not None:
                artifacts.append(optional)

        # Emitted iff the schema actually names it. Deriving the condition from
        # the emitted bytes rather than re-deriving it from the IR is what keeps
        # the two in step: any future entity filter that changes which tests are
        # written changes this with it, and a project can neither declare the
        # test without the macro nor carry the macro unused.
        if schema is not None and _EXPRESSION_TEST in schema.content:
            artifacts.append(_expression_macro_artifact(ctx))

        # Read off the emitted model paths for the same reason the macro
        # condition is read off the emitted schema: `models/<ns>/<rel>.sql` is
        # the directory dbt will apply the config to, so taking the namespaces
        # from anywhere else invites a `+schema` that governs no model — or a
        # model directory that no `+schema` governs, which lands the relation
        # somewhere the naming policy never named.
        namespaces = tuple(
            sorted(
                {
                    tuple(artifact.path.split("/")[1:-1])
                    for artifact in artifacts
                    if artifact.path.startswith("models/") and artifact.path.count("/") > 1
                }
            )
        )
        # Named after this project's own export name where it has one
        # (S-0002/D-10), so a downstream's `ref('<name>', …)` resolves against
        # the project that published it.
        artifacts.append(
            _project_artifact(ctx, namespaces, ir.exports.name if ir.exports else None)
        )
        artifacts.append(_schema_macro_artifact(ctx))
        # This target writes `tests/<check>.sql` across five families whose
        # names come from author-chosen parts (S-0043), so it needs the guard
        # SQLMesh has had since S-0034 — before that it emitted no audit
        # artifacts at all and had nothing to collide.
        assert_unique_paths(artifacts)
        _assert_placeable(namespaces, artifacts)

        return tuple(sorted(artifacts, key=lambda a: a.path))
