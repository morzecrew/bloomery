"""The SQLMesh emitter (S-0025/sqlmesh-emitter-primary) — the primary target.

One ``MODEL (...)`` block plus ``SELECT`` per entity at
``models/<namespace>/<relation>.sql``, or ``models/<catalog>/<namespace>/<relation>.sql``
where the naming policy names a catalog (S-0025/D-23). The SELECT is built as a SQLGlot AST
by the shared lowering (:mod:`bloomery.emit.lower` — the same AST dbt
renders) and rendered through the dialect port; Jinja renders only the
envelope, from a template that interpolates *pre-rendered strings*, never SQL
fragments (S-0025/D-4). Every artifact carries a header comment with the
project fingerprint (S-0025/D-9).

``kind`` maps from the IR's resolved materialization: ``full`` → ``FULL``,
``incremental_by_key`` → ``INCREMENTAL_BY_UNIQUE_KEY``,
``incremental_by_partition`` → ``INCREMENTAL_BY_TIME_RANGE`` over the first
partition column. SCD type 2 entities use the native kind first (S-0025
§5.3): ``SCD_TYPE_2_BY_COLUMN (unique_key (...), columns *, valid_from_name
valid_from, valid_to_name valid_to)`` — ``BY_COLUMN`` over all columns, not
``BY_TIME``, because the IR declares no updated-at marker and inventing one
would be silent degradation (syntax verified against the pinned sqlmesh). The
two ``_name`` arguments are SQLMesh's own defaults, spelled out because the
as-of predicate (S-0040/phase-2-the-as-of-join) references those columns by name and dbt has
to be moved onto them.

Audits (S-0023/range-sanity, S-0023/D-7 → S-0025/sqlmesh-emitter-primary): ``not_null`` and ``enum`` lower
builtin-style into the MODEL block (``not_null(columns := (...))``,
``accepted_values(column := …, is_in := (...))``); ``min``/``max``/``regex``
and the path-conflict ``reconcile`` need a custom body, so each becomes an
``audits/<entity>_<column>_<kind>.sql`` artifact (``ArtifactKind.AUDIT``)
selecting the violating rows from ``@this_model``, referenced by name in the
MODEL block.

Marts (S-0027 / S-0025/D-11): one gold-layer model per ``MartIR`` at
``NamingPolicy.relation(name, Layer.GOLD)`` — the base entity's silver
relation joined once per resolved ``MartJoinIR`` (LEFT, so flattening never
drops base rows) and date roles bucketed via ``DATE_TRUNC`` cast to ``DATE``,
projecting the full flattened column set. This is the **only** join-emitting
path. When the catalog declares a date dimension, a deterministic
``gold.dim_date`` model is emitted from its year bounds (S-0025/D-13) — a
generate-series calendar, no clock involved.

Data quality (S-0033/fixed-pipeline-order-and-lowering: SQLMesh emits the **full** quality set): the
split silver model with its blocking audits, the ``<entity>__reject`` model
and its replay merge (§5.6), one ``<check>__reconcile`` model per reconcile
check together with its deliberately **non-blocking** audit (§5.3), and
``gold.mart_data_quality`` — emitted through the ordinary mart path, because
§5.8's whole claim is that it is an ordinary mart. Its ``run_date`` comes from
SQLMesh's ``@execution_ds`` macro and its ``run_id`` is declared NULL: the run
context belongs to the engine, and bloomery reads no clock (S-0020).
"""

from __future__ import annotations

import jinja2
from sqlglot import exp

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
    enum_literal,
    fail_audits,
    mart_assert_name,
    mart_assert_select,
    mart_select,
    metadata_audit_select,
    quality_mart_select,
    reconcile_audit_blocking,
    reconcile_audit_predicate,
    reconcile_keys,
    reconcile_relation,
    reconcile_select,
    reject_relation,
    reject_select,
    reject_when_matched,
    replay_statements,
    rollup_select,
    text_literal,
)
from bloomery.emit.lower.silver import (
    COLLISION_NOTE,
    THIS_MODEL,
    key_unique_audit,
    key_unique_audit_select,
)
from bloomery.emit.steps import step_artifacts
from bloomery.errors import UnsupportedByTarget, guaranteed
from bloomery.ir import (
    VALID_FROM,
    VALID_TO,
    AuditIR,
    DateDimensionIR,
    EntityIR,
    GrantsIR,
    Layer,
    MartIR,
    Materialization,
    PartitionSpec,
    ProjectIR,
    ReconcileIR,
    RollupIR,
    SCDKind,
)
from bloomery.ir.nodes import with_imported
from bloomery.naming import qualified
from bloomery.quality import RunContext, is_quality_mart
from bloomery.typing import DateType, LogicalType, TimestampType

# ----------------------- #

__all__ = [
    "WHOLE_MODEL",
    "SQLMeshEmitter",
]

# The envelope sees pre-rendered strings only (S-0025/D-4). SQL is not HTML:
# autoescaping would corrupt it, and no untrusted input reaches the template.
#
# `owner` is the one value here an author writes freely (S-0062/D-8 refuses a
# spelling rule), so it arrives *already rendered as a SQL string literal* —
# `_owner_clause` — rather than as the bare token SQLMesh's own examples use.
# An owner is a person, and people are spelled `o'brien@example.com`; a bare
# token there would end the MODEL property list early. Renders left without an
# `owner` are the artifacts of nodes that have no owner to carry: a rollup, a
# reconcile model, the quality mart, `dim_date`.
_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
MODEL (
  name {{ name }},
  kind {{ kind }},{% if interval_unit %}
  interval_unit {{ interval_unit }},{% endif %}{% if owner %}
  owner {{ owner }},{% endif %}{% if grants %}
  grants ({{ grants }}),{% endif %}
  grain ({{ grain }}){% if depends_on %},
  depends_on ({{ depends_on }}){% endif %}{% if partitioned_by %},
  partitioned_by ({{ partitioned_by }}){% endif %}{% if audits %},
  audits ({{ audits }}){% endif %}
);

{{ select }}
""",
    autoescape=False,
)

# Custom audit bodies select the violating rows from @this_model — an audit
# passes when the query returns none. The predicate arrives pre-rendered
# through the dialect port, same doctrine as the MODEL envelope (D4).
_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
AUDIT (
  name {{ name }}
);

SELECT * FROM @this_model WHERE {{ predicate }}
""",
    autoescape=False,
)

# The ingestion-metadata audit (S-0033/D-21) needs a window count, and SQL
# forbids window functions in WHERE — so its body wraps @this_model once and
# filters over the projected count.
#
# The **whole body** arrives rendered, not just the predicate. It used to be a
# template with `PARTITION BY _source_row_id` written into it, which was true
# for as long as every entity had one source: S-0041/D-34 partitions a merged
# entity by `(_source, _source_row_id)`, because the row identity is unique
# only within one source relation and two shops with ordinary per-table
# sequences collide on the first run — and this audit is blocking, so correct
# data would stop the run. That change reached `metadata_audit_select`, which
# only dbt called, and this template went on emitting the old body on the one
# target that supports quarantine at all. One lowering, both targets, is what
# stops that; a second copy of a body is what caused it.
_METADATA_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
AUDIT (
  name {{ name }}
);

{{ select }}
""",
    autoescape=False,
)


# A reconcile check's audit carries the check's **own** disposition (S-0033
# §5.3): ``on_fail: fail`` stops the run — that is the pipeline-stopping gate
# §5.3 nominates reconcile for — and ``flag`` does not, because a reconcile
# disagreement means the numbers are wrong, which is exactly when a human needs
# to read the comparison table. ``blocking`` is declared here, in the audit
# itself, rather than as an override at each reference — verified against the
# pinned sqlmesh's AUDIT grammar. SQLMesh audits block unless told otherwise,
# so the blocking form omits the property entirely.
_RECONCILE_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
AUDIT (
  name {{ name }}{% if not blocking %},
  blocking false{% endif %}
);

SELECT * FROM @this_model WHERE {{ predicate }}
""",
    autoescape=False,
)

# The reject model's ``kind`` clause (S-0033/quarantine-one-reject-table-per-entity). A template rather than an
# f-string for the same reason every other envelope here is one (D4): the
# assignments arrive pre-rendered through the dialect port, and the clause
# around them is envelope text. ``when_matched`` is what makes the merge
# selective — ``first_seen`` keeps its existing value while every other column
# takes the arriving one.
_REJECT_KIND = jinja2.Template(
    "INCREMENTAL_BY_UNIQUE_KEY (unique_key ({{ key }}),"
    " when_matched (WHEN MATCHED THEN UPDATE SET {{ assignments }}))",
    autoescape=False,
)

# A whole-query audit body (the conservation law, and every ``on_fail: fail``
# quality rule): these read relations the model was built *from*, so a
# predicate over ``@this_model`` cannot express them. The SELECT arrives
# pre-rendered through the dialect port, the same doctrine as every other
# envelope here (D4).
_SELECT_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
AUDIT (
  name {{ name }}
);

{{ select }}
""",
    autoescape=False,
)


# A mart assertion's audit (S-0033/D-89): a whole-query body like the
# conservation audit's, because it aggregates — and a blocking branch like the
# reconcile audit's, because the clause declares whether it stops the run. Its
# own template rather than a ``blocking`` parameter on
# ``_SELECT_AUDIT_ENVELOPE``: every existing user of that one blocks, and an
# undefined Jinja variable is falsy, so adding the branch there would have
# stamped ``blocking false`` onto every quality-rule audit in the corpus.
_MART_ASSERT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
AUDIT (
  name {{ name }}{% if not blocking %},
  blocking false{% endif %}
);

{{ select }}
""",
    autoescape=False,
)


# The conservation audit (S-0033/tests-rfc-0009-amendment): a whole-query body rather than a
# predicate over ``@this_model``, because the law relates the model to the
# bronze source it was built from. The SELECT arrives pre-rendered through the
# dialect port, the same doctrine as every other envelope here (D4).
_COLLISION_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
-- The disjointness law (S-0041/what-is-refused-at-run-time) as a runtime audit: a union merge
-- requires the sources' key sets to be disjoint, and the compiler has no data
-- to establish it with. Blocking, and not configurable to a weaker
-- disposition (D5) — a key in two sources is either genuine duplication or a
-- shared key space by accident, and both are refusals. Flagging it would let a
-- double-counted entity into the warehouse marked merely suspect.
{{ note }}AUDIT (
  name {{ name }}
);

{{ select }}
""",
    autoescape=False,
)


_CONSERVATION_AUDIT_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
-- The conservation law (S-0033/tests-rfc-0009-amendment) as a runtime audit: every bronze row
-- lands in exactly one of the entity, an unresolved reject, or the deduped
-- count. Blocking — a row in neither side of the split has been silently
-- dropped, which is the failure this package exists to make impossible.
AUDIT (
  name {{ name }}
);

{{ select }}
""",
    autoescape=False,
)


# The project file (S-0061). `model_defaults` and nothing else: a
# `gateways:` block carries hosts and credentials, and the compiler reads no
# environment (S-0020) — the same line already drawn for dbt, where
# `dbt_project.yml` is emitted and `profiles.yml` deliberately is not.
#
# dbt keeps those two in separate files and SQLMesh keeps them in one, so this
# artifact *competes* with the caller's connection in a way `dbt_project.yml`
# never does: a gateway edited into the emitted file is gone at the next
# compile. The header therefore points at the environment rather than at the
# block below — see `logs/T-0015.md` (D-076), where this repo's own replan
# test was the first caller to lose its gateway to it.
_CONFIG_ENVELOPE = jinja2.Template(
    """\
# Generated by bloomery — do not edit.
# fingerprint: {{ fingerprint }}
#
# The gateway is yours. A connection carries hosts and credentials, which this
# compiler never reads — supply one through SQLMESH__GATEWAYS__… in the
# environment, or from a config this file does not own. Editing a `gateways:`
# block into *this* file works until the next compile overwrites it.
model_defaults:
  dialect: {{ dialect }}
{% if start %}  start: '{{ start }}'
{% endif %}""",
    autoescape=False,
)


# The replay artifact (S-0033/quarantine-one-reject-table-per-entity): statements the *caller* runs, never
# bloomery — the package emits and never executes (hard invariant). It is not
# a MODEL block, so SQLMesh never picks it up as a relation to build.
_REPLAY_ENVELOPE = jinja2.Template(
    """\
-- Generated by bloomery — do not edit.
-- fingerprint: {{ fingerprint }}
-- Quarantine replay for {{ entity }} (S-0033/quarantine-one-reject-table-per-entity). bloomery emits this
-- artifact and never executes it: run the statements below, in order, as one
{% if redelivers %}-- unit of work — the passers are re-delivered to bronze, the rows that made it
-- resolve, and the rest have their failed_rules re-derived from the very same
-- evaluation. Winners are decided by the pipeline's own dedupe total order, so
-- re-running replay re-derives identical semantic state (D22). Retention —
-- never replay — deletes reject rows; resolved rows are kept as audit history.
--
-- This entity's history is the framework's ({{ entity }} is scd: type2), so a
-- recovered row does NOT appear in it when you run this. It appears when the
-- framework next builds the entity, versioned with the interval the framework
-- assigns (S-0003/D-2, S-0003/D-8) — and its reject row resolves on the replay after
-- that. Nothing has gone wrong if the entity is unchanged here.
{% else %}-- unit of work — the passers merge, the rows that made it resolve, and the
-- rest have their failed_rules re-derived from the very same evaluation.
-- Winners are decided by the pipeline's own dedupe total order, so re-running
-- replay re-derives identical semantic state (D22). Retention — never replay —
-- deletes reject rows; resolved rows are kept as audit history.
{% endif %}{% for statement in statements %}
{{ statement }};
{% endfor %}
""",
    autoescape=False,
)


def _kind_clause(entity: EntityIR) -> str:
    if entity.scd is SCDKind.TYPE2:
        # Native SCD (S-0025/sqlmesh-emitter-primary): the SCD kind *is* the materialization —
        # it supersedes the resolved incrementality strategy.
        #
        # The interval names are stated rather than defaulted, although they
        # are SQLMesh's own defaults: an as-of join emits a predicate against
        # these exact columns (S-0040/phase-2-the-as-of-join), so a SQLMesh release that
        # changed its default would move the relation out from under a mart
        # that still compiles. Spelling them is what makes the two facts one.
        return (
            f"SCD_TYPE_2_BY_COLUMN (unique_key ({', '.join(entity.key)}), columns *,"
            f" valid_from_name {VALID_FROM}, valid_to_name {VALID_TO})"
        )

    if entity.materialization is Materialization.INCREMENTAL_BY_KEY:
        return f"INCREMENTAL_BY_UNIQUE_KEY (unique_key ({', '.join(entity.key)}))"

    if entity.materialization is Materialization.INCREMENTAL_BY_PARTITION:
        declared = {column.name: column.type for column in entity.columns}
        kind = _time_range_kind(f"entity {entity.name!r}", entity.partition_by, declared)
        if entity.arrival_lag_hours is None:
            return kind
        # S-0087/D-5: the lag in whole days, rounded up, against the daily
        # interval the envelope pins — so an operator's cron cannot shrink it.
        return f"{kind[:-1]}, lookback {-(-entity.arrival_lag_hours // 24)})"

    return "FULL"


# ....................... #


def _time_range_kind(
    owner: str, partition_by: tuple[PartitionSpec, ...], declared: dict[str, LogicalType]
) -> str:
    """The ``INCREMENTAL_BY_TIME_RANGE`` clause, or a refusal.

    The kind takes exactly one time column, documented as the first
    ``partition_by`` entry. A leading column that is not a date or timestamp —
    or names no column of the model at all — would emit a model whose
    ``time_column`` SQLMesh fails on (or filters wrongly by) only at run time,
    the compile-and-fail degradation S-0025/D-3 refuses. Shared by the entity
    and mart kind clauses so the two paths cannot diverge.
    """
    leading = partition_by[0].column
    column_type = declared.get(leading)

    if not isinstance(column_type, DateType | TimestampType):
        described = (
            "names no column of the model" if column_type is None else "is not a date or timestamp"
        )
        msg = (
            f"{owner} is incremental_by_partition, whose SQLMesh kind "
            f"INCREMENTAL_BY_TIME_RANGE takes the first partition column as its "
            f"time_column — but {leading!r} {described}. Fix: put the time column "
            "first in partition_by, or use incremental_by_key"
        )
        raise UnsupportedByTarget(msg)

    return f"INCREMENTAL_BY_TIME_RANGE (time_column {leading})"


# ....................... #


def _partitioned_by(specs: tuple[PartitionSpec, ...], ctx: EmitContext) -> str:
    # An optional port member (S-0087/D-8): a port that does not spell the
    # transform its own way takes the spec's plural grammar as written.
    spell = getattr(ctx.dialect, "partition_transform", lambda transform: transform)
    return ", ".join(
        f"{spell(spec.transform)}({spec.column})" if spec.transform else spec.column
        for spec in specs
    )


# ....................... #


def _grants_clause(grants: GrantsIR | None, ctx: EmitContext) -> str:
    """A grants block as SQLMesh spells it, or the empty string for none.

    ``"select" = ('role_a', 'role_b')`` — the permission name **quoted**, which
    is not decoration: `select` is a SQL keyword, and the unquoted spelling
    SQLMesh's own examples suggest is a SQLGlot parse error before SQLMesh ever
    sees it. Verified by loading the emitted block through SQLMesh rather than
    by reading its documentation (logs/T-0050.md).

    An empty grantee tuple is emitted rather than skipped: SQLMesh reads
    ``grants ("select" = ())`` as ``{'select': []}`` and an absent property as
    ``None``, so D6's distinction between "no role may select" and "bloomery
    has no opinion" survives into the target instead of being flattened here.
    """

    if grants is None:
        return ""

    grantees = ", ".join(ctx.dialect.render(text_literal(role)) for role in grants.select)
    return f'"select" = ({grantees})'


# ....................... #


def _owner_clause(owner: str | None, ctx: EmitContext) -> str:
    """An owner as a SQL string literal, or the empty string for none.

    Through the dialect port like every other value that reaches the envelope
    (S-0025/D-4), which is what makes the quoting and the escaping SQLGlot's
    rather than a second implementation here. The empty string is what the
    template tests, so a node with no owner emits no property at all rather
    than an empty one.
    """

    if owner is None:
        return ""

    return ctx.dialect.render(text_literal(owner))


# ....................... #


def _mart_kind_clause(mart: MartIR, base: EntityIR) -> str:
    """A mart is at exactly its base grain (S-0027/D-2), so the base entity's
    key is its unique key when incrementality-by-key is requested."""

    if mart.materialization is Materialization.INCREMENTAL_BY_KEY:
        return f"INCREMENTAL_BY_UNIQUE_KEY (unique_key ({', '.join(base.key)}))"

    if mart.materialization is Materialization.INCREMENTAL_BY_PARTITION:
        declared = {column.name: column.type for column in mart.columns}
        return _time_range_kind(f"mart {mart.name!r}", mart.partition_by, declared)

    return "FULL"


# ....................... #


def _mart_artifact(mart: MartIR, ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact:
    if is_quality_mart(mart):
        return _quality_mart_artifact(mart, ir, ctx)

    physical = qualified(ctx.naming, mart.name, Layer.GOLD)
    base = guaranteed(
        (entity for entity in ir.entities if entity.name == mart.base),
        expected=f"the base entity {mart.base!r} of mart {mart.name!r}",
        by="the mart-base guardrail (S-0027)",
    )
    content = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind=_mart_kind_clause(mart, base),
        grain=", ".join(base.key),
        partitioned_by=_partitioned_by(mart.partition_by, ctx),
        # A bare AUDIT block loads as a *model* audit and runs only where a
        # model's ``audits`` names it, so the assertions have to be listed here
        # or they would ship as artifacts nothing ever executes.
        audits=", ".join(mart_assert_name(mart, clause) for clause in mart.asserts),
        owner=_owner_clause(mart.owner, ctx),
        grants=_grants_clause(mart.grants, ctx),
        select=ctx.dialect.render(mart_select(mart, ctx)),
    )
    return EmittedArtifact.create(
        path=f"models/{physical.path}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _rollup_artifact(rollup: RollupIR, ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact:
    """One gold model per rollup (S-0065/targets, S-0065/phasing (P-2)).

    An ordinary derived model: what makes it a rollup is the obligation
    discharged at compile, not the SQL. Its ``grain`` is ``keep`` rather than a
    base entity's key, because that is what identifies one of its rows — a
    rollup has no base entity, which is why it is not lowered through
    :func:`_mart_artifact` at all.

    Partition types come from the **parent**, since every kept column is one of
    the parent's and a rollup declares no column of its own.
    """

    physical = qualified(ctx.naming, rollup.name, Layer.GOLD)
    parent = guaranteed(
        (mart for mart in ir.marts if mart.name == rollup.of),
        expected=f"the parent mart {rollup.of!r} of rollup {rollup.name!r}",
        by="the rollup guardrail (S-0065/D-5), which lowers no rollup whose parent did not",
    )
    content = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind=_rollup_kind_clause(rollup, parent),
        grain=", ".join(rollup.keep),
        partitioned_by=_partitioned_by(rollup.partition_by, ctx),
        audits="",
        owner=_owner_clause(None, ctx),
        grants=_grants_clause(rollup.grants, ctx),
        select=ctx.dialect.render(rollup_select(rollup, ir, ctx)),
    )
    return EmittedArtifact.create(
        path=f"models/{physical.path}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _rollup_kind_clause(rollup: RollupIR, parent: MartIR) -> str:
    """A rollup's materialization *is* its kind, as a mart's is.

    ``INCREMENTAL_BY_KEY`` takes the columns identifying a row, which for a
    rollup is ``keep`` — the grouping is the key, by construction, since one
    row comes out per distinct combination.

    The partition column's type comes from the parent, because a rollup
    declares no column of its own — but only for the columns it **keeps**. The
    parent's other columns are exactly the ones the rollup dropped, and typing
    a partition column against one of them accepted a ``time_column`` naming a
    column the built table does not have: a model that compiles and fails on
    its first run, which is the degradation S-0025/D-3 refuses. A measure is
    not a candidate either and is absent for the same reason — the check asks
    which kept column the table is partitioned along, and a measure is never
    one (logs/T-0034.md).
    """

    if rollup.materialization is Materialization.INCREMENTAL_BY_KEY:
        return f"INCREMENTAL_BY_UNIQUE_KEY (\n    unique_key ({', '.join(rollup.keep)})\n  )"

    if rollup.materialization is Materialization.INCREMENTAL_BY_PARTITION:
        kept = set(rollup.keep)
        declared = {column.name: column.type for column in parent.columns if column.name in kept}
        return _time_range_kind(f"rollup {rollup.name!r}", rollup.partition_by, declared)

    return "FULL"


# ....................... #


def _coverage_artifacts(ir: ProjectIR, ctx: EmitContext) -> list[EmittedArtifact]:
    """One AUDIT per coverage check (S-0033/D-90), attached to the
    **dependent** entity's model by :func:`_coverage_audits_for`.

    Blocking-ness is the check's own, as a reconcile check's is (D38)."""

    return [
        EmittedArtifact.create(
            path=f"audits/{coverage_audit_name(check)}.sql",
            content=_MART_ASSERT_ENVELOPE.render(
                fingerprint=ctx.fingerprint,
                name=coverage_audit_name(check),
                blocking=check.blocking,
                select=ctx.dialect.render(coverage_audit_select(check, ir, ctx)),
            ).rstrip("\n")
            + "\n",
            kind=ArtifactKind.AUDIT,
        )
        for check in ir.coverage
    ]


# ....................... #


def _coverage_audits_for(
    entity: EntityIR, ir: ProjectIR
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(audit names, relations the body reads)`` for one entity.

    Attached to the relationship's **dependent** side — the entity that already
    reads the referenced one through this very relationship — so the check adds
    no edge the relationship did not already imply, and the pair that most
    wants it does not become a model cycle (D90).

    The read relations are returned so the model can declare ``depends_on``:
    SQLMesh does not rewrite model references inside an AUDIT body (D29), so
    the sibling has to be declared or it resolves to a virtual-layer view that
    may not exist on a first plan — the trap D40 closed for step audits.
    """
    names: list[str] = []
    reads: set[str] = set()

    for check in ir.coverage:
        relationship = coverage_owner(check, ir)
        if relationship.from_entity != entity.name:
            continue
        names.append(coverage_audit_name(check))
        # The *referenced* side only. The dependent side is this very model,
        # reached through ``@this_model``; declaring it would put the model in
        # its own ``depends_on``.
        reads.add(relationship.to_entity)

    return tuple(sorted(names)), tuple(sorted(reads))


# ....................... #


def _mart_assert_artifacts(mart: MartIR, ctx: EmitContext) -> list[EmittedArtifact]:
    """One AUDIT per aggregate assertion (S-0033/D-89).

    Blocking-ness is the clause's own, exactly as a reconcile check's is
    (D38): ``fail`` stops the run, ``flag`` reports beside it. The body is a
    whole query rather than a predicate over ``@this_model`` because it
    aggregates — there is no per-row predicate that expresses "this month's
    total is out of bounds".
    """

    return [
        EmittedArtifact.create(
            path=f"audits/{mart_assert_name(mart, clause)}.sql",
            content=_MART_ASSERT_ENVELOPE.render(
                fingerprint=ctx.fingerprint,
                name=mart_assert_name(mart, clause),
                blocking=clause.blocking,
                select=ctx.dialect.render(mart_assert_select(mart, clause)),
            ).rstrip("\n")
            + "\n",
            kind=ArtifactKind.AUDIT,
        )
        for clause in mart.asserts
    ]


# ....................... #


#: What the executing engine fills the quality mart's run columns with
#: (S-0033/the-quality-mart). ``@execution_ds`` is SQLMesh's own macro for the current
#: run's execution date (``YYYY-MM-DD``), so ``run_date`` is the engine's, not
#: a clock bloomery read at compile time. The pinned sqlmesh exposes **no**
#: run-identifier macro (its date macros are the whole run-context surface), so
#: ``run_id`` is emitted declared-but-NULL with a comment naming what the
#: caller supplies — honest scope rather than an invented macro name that would
#: fail to expand.
_SQLMESH_RUN = RunContext(run_id=None, run_date="@execution_ds")


def _quality_mart_artifact(mart: MartIR, ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact:
    """``gold.mart_data_quality`` (S-0033/the-quality-mart) — an ordinary gold model.

    It takes the mart path rather than a path of its own precisely because it
    is meant to be ordinary: the same gold namespace, the same envelope, the
    same semantic-model emission downstream. Only its SELECT differs, because
    it is built from rule evaluations rather than from a base entity — which
    is also why the base-entity lookup above is skipped here.
    """
    physical = qualified(ctx.naming, mart.name, Layer.GOLD)
    content = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind="FULL",
        grain="entity, rule",
        partitioned_by="",
        audits="",
        select=ctx.dialect.render(quality_mart_select(ir, ctx, _SQLMESH_RUN)),
    )
    return EmittedArtifact.create(
        path=f"models/{physical.path}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _reconcile_artifacts(
    check: ReconcileIR, ir: ProjectIR, ctx: EmitContext
) -> tuple[EmittedArtifact, EmittedArtifact]:
    """One reconcile check → its own model **plus a non-blocking audit**
    (S-0033/spec-schema, S-0033/fixed-pipeline-order-and-lowering).

    The audit's blocking-ness is the check's own ``on_fail``
    (:func:`reconcile_audit_blocking`). At ``flag`` — the common case —
    non-blocking is the point: a reconcile failure says the numbers disagree
    with the source system, which is precisely when the comparison table needs
    to be readable, and a blocking audit would stop the run and withhold the
    evidence. At ``fail`` the author has asked for the opposite, and §5.3
    nominates reconcile as exactly that gate. ``blocking`` is declared in the
    AUDIT block itself, so the property travels with the audit rather than with
    each reference to it.
    """
    physical = qualified(ctx.naming, reconcile_relation(check), Layer.SILVER)
    name = f"{check.name}_reconcile"
    model = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind="FULL",
        grain=", ".join(reconcile_keys(check, ir)),
        partitioned_by="",
        audits=name,
        select=ctx.dialect.render(reconcile_select(check, ir, ctx)),
    )
    audit = _RECONCILE_AUDIT_ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=name,
        blocking=reconcile_audit_blocking(check),
        predicate=ctx.dialect.render(reconcile_audit_predicate()),
    )
    return (
        EmittedArtifact.create(
            path=f"models/{physical.path}.sql",
            content=model.rstrip("\n") + "\n",
            kind=ArtifactKind.MODEL,
        ),
        EmittedArtifact.create(
            path=f"audits/{name}.sql",
            content=audit.rstrip("\n") + "\n",
            kind=ArtifactKind.AUDIT,
        ),
    )


# ....................... #


def _dim_date_artifact(dim: DateDimensionIR, ctx: EmitContext) -> EmittedArtifact:
    # The date dimension is bloomery-owned, not a mart: it keeps its declared
    # relation name; the naming policy still shapes the gold namespace and
    # its catalog.
    physical = qualified(ctx.naming, dim.name, Layer.GOLD)._replace(relation=dim.name)
    content = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind="FULL",
        grain=f"date_{dim.grain}",
        partitioned_by="",
        audits="",
        select=ctx.dialect.render(dim_date_select(dim)),
    )
    return EmittedArtifact.create(
        path=f"models/{physical.path}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _accepted_values(entity: EntityIR, audit: AuditIR, ctx: EmitContext) -> str:
    member_type = column_type(entity, audit.column)
    members = ", ".join(
        ctx.dialect.render(enum_literal(value, member_type)) for _name, value in audit.params
    )
    return f"accepted_values(column := {audit.column}, is_in := ({members}))"


# ....................... #


def _entity_audits(entity: EntityIR, ctx: EmitContext) -> tuple[str, tuple[EmittedArtifact, ...]]:
    """The MODEL block's ``audits`` entry string plus the custom audit
    artifacts. ``EntityIR.audits`` is sorted by (kind, column), so both the
    entry order and the artifact set are deterministic."""
    entries: list[str] = []
    artifacts: list[EmittedArtifact] = []
    quality_entries, quality_artifacts = _quality_audits(entity, ctx)
    entries.extend(quality_entries)
    artifacts.extend(quality_artifacts)

    if key_unique_audit(entity):
        name = f"{entity.name}_key_unique"
        entries.append(name)
        content = _SELECT_AUDIT_ENVELOPE.render(
            fingerprint=ctx.fingerprint,
            name=name,
            select=ctx.dialect.render(_key_unique_select(entity)),
        )
        artifacts.append(
            EmittedArtifact.create(
                path=f"audits/{name}.sql",
                content=content.rstrip("\n") + "\n",
                kind=ArtifactKind.AUDIT,
            )
        )

    for audit in entity.audits:
        if audit.kind == "not_null":
            entries.append(f"not_null(columns := ({audit.column}))")
        elif audit.kind == "enum":
            entries.append(_accepted_values(entity, audit, ctx))
        else:
            name = f"{entity.name}_{audit.column}_{audit.kind}"
            entries.append(name)
            content = _AUDIT_ENVELOPE.render(
                fingerprint=ctx.fingerprint,
                name=name,
                predicate=ctx.dialect.render(audit_predicate(entity, audit, violations=True)),
            )
            artifacts.append(
                EmittedArtifact.create(
                    path=f"audits/{name}.sql",
                    content=content.rstrip("\n") + "\n",
                    kind=ArtifactKind.AUDIT,
                )
            )

    return ", ".join(entries), tuple(artifacts)


# ....................... #


#: The audited model's physical table, unfiltered. In an audit on an
#: ``INCREMENTAL_BY_TIME_RANGE`` model ``@this_model`` is a subquery over the
#: run's interval, and the template resolves against the table beneath it.
WHOLE_MODEL = "@resolve_template('@{catalog_name}.@{schema_name}.@{table_name}', 'table')"


def _key_unique_select(entity: EntityIR) -> exp.Select:
    """The key audit, scoped on a time-range model to the keys the run wrote in
    ``@start_ds``..``@end_ds`` and counted against the whole model; every
    other kind reads the whole model through ``@this_model`` (S-0083/D-6)."""
    if entity.scd is not SCDKind.TYPE2 and (
        entity.materialization is Materialization.INCREMENTAL_BY_PARTITION
    ):
        return key_unique_audit_select(entity, relation=WHOLE_MODEL, written=THIS_MODEL)

    return key_unique_audit_select(entity)


# ....................... #


def _quality_audits(entity: EntityIR, ctx: EmitContext) -> tuple[list[str], list[EmittedArtifact]]:
    """The data-quality audits on a silver model (S-0033/fixed-pipeline-order-and-lowering, S-0033/D-21).

    Two sources, both **blocking** — SQLMesh audits block unless declared
    otherwise, which is what "the run stops" means:

    - one generated audit per entity carrying ingestion metadata, guarding the
      D21/D25 contract (a null or duplicated ``_source_row_id``, or an
      ``_ingested_at`` that does not cast to timestamp, stops the run, because
      the alternative is silently corrupted dedupe order and unstable
      ``reject_id`` values — data properties no compiler can check);
    - one conservation audit per entity with a reject table, carrying §6's
      accounting law onto every production run rather than only into the test
      suite;
    - one **collision** audit per *merged* entity, carrying S-0041's
      disjointness law the same way — the one condition of a union merge that
      compilation cannot check;
    - one per ``on_fail: fail`` quality rule, per §5.4's lowering table.
    """
    entries: list[str] = []
    artifacts: list[EmittedArtifact] = []

    if collision_audit(entity):
        name = f"{entity.name}_source_collision"
        entries.append(name)
        content = _COLLISION_AUDIT_ENVELOPE.render(
            fingerprint=ctx.fingerprint,
            name=name,
            note=COLLISION_NOTE,
            select=ctx.dialect.render(collision_audit_select(entity, ctx)),
        )
        artifacts.append(
            EmittedArtifact.create(
                path=f"audits/{name}.sql",
                content=content.rstrip("\n") + "\n",
                kind=ArtifactKind.AUDIT,
            )
        )

    if entity.dedupe is not None or entity.quarantine is not None:
        name = f"{entity.name}_ingestion_metadata"
        entries.append(name)
        content = _METADATA_AUDIT_ENVELOPE.render(
            fingerprint=ctx.fingerprint,
            name=name,
            select=ctx.dialect.render(metadata_audit_select(entity, ctx)),
        )
        artifacts.append(
            EmittedArtifact.create(
                path=f"audits/{name}.sql",
                content=content.rstrip("\n") + "\n",
                kind=ArtifactKind.AUDIT,
            )
        )

    if conservation_audit(entity):
        name = f"{entity.name}_conservation"
        entries.append(name)
        content = _CONSERVATION_AUDIT_ENVELOPE.render(
            fingerprint=ctx.fingerprint,
            name=name,
            select=ctx.dialect.render(conservation_audit_select(entity, ctx)),
        )
        artifacts.append(
            EmittedArtifact.create(
                path=f"audits/{name}.sql",
                content=content.rstrip("\n") + "\n",
                kind=ArtifactKind.AUDIT,
            )
        )

    for name, select in fail_audits(entity, ctx):
        # A whole query, not a predicate over ``@this_model``: a blocking rule
        # has to see the rows the routing split diverted as well as the ones it
        # kept, or a quarantine disposition would silently outrank it
        # (S-0033/D-18).
        entries.append(name)
        content = _SELECT_AUDIT_ENVELOPE.render(
            fingerprint=ctx.fingerprint, name=name, select=ctx.dialect.render(select)
        )
        artifacts.append(
            EmittedArtifact.create(
                path=f"audits/{name}.sql",
                content=content.rstrip("\n") + "\n",
                kind=ArtifactKind.AUDIT,
            )
        )

    return entries, artifacts


# ....................... #


def _reject_artifact(entity: EntityIR, ctx: EmitContext) -> EmittedArtifact:
    """The ``<entity>__reject`` model (S-0033/quarantine-one-reject-table-per-entity).

    ``INCREMENTAL_BY_UNIQUE_KEY`` on ``reject_id`` is the materialization the
    schema asks for: a re-delivery of the same source row lands on the **same**
    reject row and updates it, which is exactly why ``_load_id`` is an
    attribute rather than part of the identity (D21).

    The ``when_matched`` clause is what makes that update *selective*. The
    default merge overwrites every column from the arriving row, which is right
    for ``last_seen``, ``_load_id`` and ``failed_rules`` — §5.6 names all
    three — and wrong for ``first_seen``, whose whole job is to remember the
    delivery before this one.
    """
    physical = qualified(ctx.naming, reject_relation(entity), Layer.SILVER)
    content = _ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        name=physical.dotted,
        kind=_REJECT_KIND.render(
            key=REJECT_KEY,
            assignments=", ".join(
                ctx.dialect.render(assignment) for assignment in reject_when_matched()
            ),
        ),
        grain=REJECT_KEY,
        partitioned_by="",
        audits="",
        # The reject table is the *same* entity's second artifact rather than a
        # second node, so carrying its owner is not the inheritance D2 refuses.
        owner=_owner_clause(entity.owner, ctx),
        # ...and its grants for a sharper reason than symmetry: a reject row is
        # this entity's data that failed a rule, so a reject table left open
        # while the silver table is closed publishes exactly the rows an author
        # restricted.
        grants=_grants_clause(entity.grants, ctx),
        select=ctx.dialect.render(reject_select(entity, ctx)),
    )
    return EmittedArtifact.create(
        path=f"models/{physical.path}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _backfills_by_time(ir: ProjectIR) -> bool:
    """Whether any emitted model is ``INCREMENTAL_BY_TIME_RANGE``.

    That kind is the only one whose completeness depends on
    ``model_defaults.start``: SQLMesh defaults the window to a single day and
    reports success, so a project carrying one and no start loads one partition
    of history without an error anywhere (S-0061/current-state-measured M4). Every other kind is
    a full refresh, keyed, or a snapshot, and none of them reads the start.

    Asked of the kind clause each entity is actually *emitted* with, never of
    the materialization it resolved to, because ``scd: type2`` supersedes the
    materialization (``_kind_clause``): a partitioned SCD2 entity emits
    ``SCD_TYPE_2_BY_COLUMN`` and reads no start. Measured — that model planned
    with no start takes a one-day window and still lands every row, with
    ``valid_from`` at the epoch rather than at the window. Marts carry no
    ``scd``, so their materialization *is* their kind.
    """

    return (
        any(_kind_clause(entity).startswith("INCREMENTAL_BY_TIME_RANGE") for entity in ir.entities)
        or any(
            mart.materialization is Materialization.INCREMENTAL_BY_PARTITION for mart in ir.marts
        )
        or any(
            rollup.materialization is Materialization.INCREMENTAL_BY_PARTITION
            for rollup in ir.rollups
        )
    )


# ....................... #


def _config_artifact(ir: ProjectIR, ctx: EmitContext) -> EmittedArtifact | None:
    """``config.yaml`` — the file that makes the emitted tree a *project*
    (S-0061).

    Without it SQLMesh does not read the models at all: "SQLMesh project config
    could not be found" (§3 M1). With it, and with a gateway the caller supplies,
    every model loads and the connection succeeds (§3 M2) — so the project half
    and the connection half separate exactly as they do for dbt.

    Two values, both known. ``dialect`` is the compile's own argument, so it
    cannot disagree with the SQL beside it. ``start`` is the catalog date
    dimension's first year, which is what a project's temporal extent already
    means (D3): a second spec key for it would be a second declaration of one
    fact, and two declarations disagree eventually.

    **Returns ``None`` rather than an incomplete file** when the start cannot be
    stated and something needs it — no date dimension, and a model that
    backfills by time. That is today's behaviour exactly, and it is the
    conservative reading of M4 rather than a lesser one: a `config.yaml` whose
    missing start makes `sqlmesh plan` succeed over a single day is worse than a
    directory with no config, because the first runs and the second does not.
    Execution's answer to D5 — see ``logs/T-0015.md`` (D-075).
    """
    start = f"{ir.date_dimension.start_year:04d}-01-01" if ir.date_dimension is not None else ""

    if not start and _backfills_by_time(ir):
        return None

    content = _CONFIG_ENVELOPE.render(
        fingerprint=ctx.fingerprint, dialect=ctx.dialect.name, start=start
    )
    return EmittedArtifact.create(
        path="config.yaml",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.CONFIG,
    )


# ....................... #


def _replay_artifact(entity: EntityIR, ctx: EmitContext) -> EmittedArtifact:
    content = _REPLAY_ENVELOPE.render(
        fingerprint=ctx.fingerprint,
        entity=entity.name,
        statements=[ctx.dialect.render(statement) for statement in replay_statements(entity, ctx)],
        redelivers=entity.scd is SCDKind.TYPE2,
    )
    return EmittedArtifact.create(
        path=f"replay/{entity.name}.sql",
        content=content.rstrip("\n") + "\n",
        kind=ArtifactKind.REPLAY,
    )


# ....................... #


class SQLMeshEmitter:
    """S-0025/sqlmesh-emitter-primary: one model artifact per silver entity, plus one custom
    audit artifact per non-builtin ``AuditIR``."""

    name = "sqlmesh"

    # ....................... #

    def emit(self, ir: ProjectIR, ctx: EmitContext) -> tuple[EmittedArtifact, ...]:
        """Lower every entity to a model artifact (plus its custom audits),
        every reconcile check to its model and non-blocking audit (S-0033
        §5.3), every mart to a gold-layer model (S-0025/D-11) — the quality
        mart (S-0033/the-quality-mart) included, as an ordinary one — and the declared
        date dimension to ``gold.dim_date`` (S-0025/D-13), plus the
        ``config.yaml`` that makes the tree a project SQLMesh will read
        (S-0061); artifacts sorted by path, content ending in exactly one
        newline (S-0020/determinism-rules-package-wide rule 5)."""
        artifacts: list[EmittedArtifact] = []

        for entity in ir.entities:
            if entity.produced_by is not None:
                # A step writes this relation through its own generated
                # wrapper (S-0034/emission-and-the-dag). The entity exists so marts, metrics
                # and downstream mappings can reference it; emitting a SELECT
                # for it too would be two models at one path — the collision
                # refused everywhere else.
                continue
            physical = qualified(ctx.naming, entity.name, Layer.SILVER)
            audits, audit_artifacts = _entity_audits(entity, ctx)
            coverage, coverage_reads = _coverage_audits_for(entity, ir)
            content = _ENVELOPE.render(
                fingerprint=ctx.fingerprint,
                name=physical.dotted,
                kind=_kind_clause(entity),
                interval_unit="'day'" if entity.arrival_lag_hours is not None else None,
                grain=", ".join(entity.key),
                # A coverage audit names two relations, and SQLMesh does not
                # rewrite model references inside an AUDIT body (D29) — so both
                # are declared or the sibling resolves to a virtual-layer view
                # that need not exist on a first plan (the D40 trap).
                depends_on=", ".join(
                    qualified(ctx.naming, name, Layer.SILVER).dotted for name in coverage_reads
                ),
                partitioned_by=_partitioned_by(entity.partition_by, ctx),
                audits=", ".join(filter(None, (audits, *coverage))),
                owner=_owner_clause(entity.owner, ctx),
                grants=_grants_clause(entity.grants, ctx),
                select=ctx.dialect.render(entity_select(entity, ctx)),
            )
            artifacts.append(
                EmittedArtifact.create(
                    path=f"models/{physical.path}.sql",
                    content=content.rstrip("\n") + "\n",
                    kind=ArtifactKind.MODEL,
                )
            )
            artifacts.extend(audit_artifacts)
            if entity.quarantine is not None:
                # The two-way split's other side, plus the merge that drains
                # it (S-0033/quarantine-one-reject-table-per-entity). Both exist exactly when the entity
                # declares a quarantine policy — which the guardrail stage
                # requires wherever a quarantine disposition does.
                artifacts.append(_reject_artifact(entity, ctx))
                artifacts.append(_replay_artifact(entity, ctx))

        # Steps contribute their own models (S-0034/emission-and-the-dag): one generated
        # wrapper per python_model output, one ordinary model per sql_model
        # output, nothing for a sql_macro — that one lives inside a SELECT.
        artifacts.extend(step_artifacts(ir, ctx, _ENVELOPE, _SELECT_AUDIT_ENVELOPE))

        for check in ir.reconcile:  # sorted by name on ProjectIR
            artifacts.extend(_reconcile_artifacts(check, ir, ctx))

        artifacts.extend(_coverage_artifacts(ir, ctx))
        # The lookup view (S-0002/D-2): a mart may name an imported entity as
        # its base, or a rollup an imported mart as its parent. What is built
        # stays `ir`'s own, and an imported relation is named directly — this
        # target has no cross-project reference, which is what makes the shared
        # naming policy a constraint rather than a preference (S-0002/D-7).
        composed = with_imported(ir)
        artifacts.extend(_mart_artifact(mart, composed, ctx) for mart in ir.marts)
        artifacts.extend(_rollup_artifact(rollup, composed, ctx) for rollup in ir.rollups)

        for mart in ir.marts:
            artifacts.extend(_mart_assert_artifacts(mart, ctx))

        if ir.date_dimension is not None:
            artifacts.append(_dim_date_artifact(ir.date_dimension, ctx))

        config = _config_artifact(ir, ctx)

        if config is not None:
            artifacts.append(config)

        assert_unique_paths(artifacts)

        return tuple(sorted(artifacts, key=lambda a: a.path))
