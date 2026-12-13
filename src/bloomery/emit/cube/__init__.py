"""The Cube emitter (S-0025/cube-emitter-semantic) — the semantic target.

One ``model/cubes/<mart>.yml`` per mart (``sql_table`` from
``NamingPolicy.relation(mart, Layer.GOLD)``, catalog included — the same name
the SQLMesh mart build uses, so the cube and the built table cannot disagree) plus one
``model/views/<mart>_view.yml`` exposing the mart's members (S-0025 (§10) → D17:
one view per **mart**, and not per metric-grain group — two marts may share
a grain, and merging them would need a ``join_path`` between cubes that
bloomery models no relationship to build from; per metric would repeat the
whole dimension set once per measure, since each metric already resolves to
exactly one mart).
The YAML is **dialect-independent**: measure SQL is the metric's canonical
neutral expression and ``ctx.dialect`` is never consulted — Cube renders SQL
against its own configured database.

Deterministic choices pinned here (each golden/unit-tested):

- Dimensions come from ``MartIR.dimensions``. A date-role bucket column
  (``ref.role`` set) is a ``time`` dimension with ``meta.granularity`` naming
  its bucket; every other column maps by logical type (string / number /
  boolean / time) — an int dimension is never declared a string. A column
  flattened under a declared ``role_of:`` additionally carries
  ``meta.role_of``, the ``<dimension>.<member>`` the role serves
  (S-0007/what-each-fact-buys): two roles of one dimension carry one string
  there rather than two unrelated column names.
- A metric served by several marts lands as a measure on exactly one:
  :func:`bloomery.emit.metricflow.measure_owners` — the same cheapest-mart
  rule the MetricFlow emitter and the planner's coverage precheck apply, so
  the three surfaces cannot disagree.
- Measures carry ``meta.additivity`` / ``meta.grain`` from ``MetricIR``;
  a semi-additive measure additionally carries ``meta.semi_additive``
  (``over``/``rule``). The measure still emits with its declared aggregation:
  S-0025/ports gates *trusting* Cube's semi-additive behavior on the
  equivalence suite (S-0026/equivalence-tier-three-way-metricflow-cube-reference-sql), not on emission — the meta is what that
  suite (and any consumer) audits against.
- A ``count`` metric emits ``type: count`` with no ``sql``: Cube's ``count``
  counts rows, which at the mart's grain equals counting the non-null key
  expression the metric declares.
- A non-additive ratio is **never a stored aggregate**: it emits as a
  calculated ``number`` measure over its additive components
  (``{num} / NULLIF({den}, 0)`` via Cube's ``{member}`` templating), and only
  on the mart owning both components. Naming it in ``MartIR.measures`` is an
  ordinary request — that field is "metrics this mart serves" — so it is
  skipped by the stored-measure pass and picked up by the calculated one. A
  named ratio whose components are *not* on the mart is simply absent, which
  is what the MetricFlow emitter does with the same spec.
- A ``non_additive`` metric on a mart's ``measures:`` is refused with
  :class:`~bloomery.errors.UnsupportedByTarget`: only the ratio has a Cube
  shape, ``{num} / NULLIF({den}, 0)``. From a spec this is defense in depth.
  The guardrail admits a ``non_additive`` metric only with a ``derived:`` block
  (S-0053/D-14), and every ``derived:`` metric is refused project-wide before
  any cube is built. It guards an IR assembled some other way, where skipping
  the metric would drop it from the artifact silently, and a ratio naming it as
  a component would emit ``{member}`` templating against a measure the cube
  does not define (S-0025/D-3: fail loud, never approximate).
- Cube has no SCD/incremental concepts — their absence here is *irrelevance
  rather than error*: Cube consumes tables SQLMesh maintains (S-0025/cube-emitter-semantic).
- **Nothing about how a relation is built is Cube's to refuse** (S-0034/D-52).
  This emitter writes no silver model, no reject table, no replay statement and
  no audit — a project full of quality rules compiles to cubes and views and
  nothing else, and always has. Steps and mart assertions were briefly singled
  out for a refusal on the grounds that "their output relations would simply be
  missing", which is equally true of every silver entity here and was never a
  reason to refuse one. The sentence above is the whole contract: Cube consumes
  tables SQLMesh maintains, and it is deliberately silent about *how*.
"""

from __future__ import annotations

from typing import Final

import yaml

from bloomery.emit.base import (
    ArtifactKind,
    EmitContext,
    EmittedArtifact,
)
from bloomery.emit.lower import (
    mart_column_type,
    measure_metrics,
    measure_owners,
    metric_filter_sql,
    rollup_measures,
    source_columns,
)
from bloomery.errors import UnsupportedByTarget
from bloomery.ir import (
    COMPUTED,
    Additivity,
    Layer,
    MartIR,
    MetricIR,
    ProjectIR,
    mart_expr,
)
from bloomery.ir.nodes import with_imported
from bloomery.naming import qualified
from bloomery.typing import (
    BoolType,
    DateType,
    DecimalType,
    IntType,
    LogicalType,
    StringType,
    TimestampType,
    VariantType,
    VectorType,
)

# ----------------------- #

__all__ = [
    "CubeEmitter",
]

#: Logical type → Cube dimension type. ``variant`` degrades to ``string`` —
#: Cube has no semi-structured dimension type, and string is the widest
#: faithful projection of a JSON value.
_DIMENSION_TYPES: dict[type[LogicalType], str] = {
    StringType: "string",
    IntType: "number",
    DecimalType: "number",
    BoolType: "boolean",
    DateType: "time",
    TimestampType: "time",
    VariantType: "string",
}

#: Metric ``agg`` → Cube measure type (the closed honest set; anything else
#: is ``UnsupportedByTarget``, never approximated).
_MEASURE_TYPES: dict[str, str] = {
    "avg": "avg",
    "count": "count",
    "count_distinct": "count_distinct",
    "max": "max",
    "min": "min",
    "sum": "sum",
}


def _header(ctx: EmitContext) -> str:
    return f"# Generated by bloomery — do not edit.\n# fingerprint: {ctx.fingerprint}\n"


# ....................... #


def _yaml(document: dict[str, object]) -> str:
    """Byte-stable YAML: keys keep the deterministic insertion order built
    here (member order is semantic surface; ``sort_keys`` would shuffle
    ``name`` below ``sql_table``), block style, pinned width."""

    return yaml.safe_dump(
        document, sort_keys=False, default_flow_style=False, width=100, allow_unicode=True
    )


# ....................... #


def _annotations(description: str | None, label: str | None) -> dict[str, object]:
    """A member's ``title`` and ``description`` (S-0094/D-5, D-6): Cube's
    display name and explanation, each present only when authored. Metadata
    only: no member's ``sql`` changes with them (S-0094/D-1)."""

    return {
        **({"title": label} if label is not None else {}),
        **({"description": description} if description is not None else {}),
    }


# ....................... #


def _metric_meta(metric: MetricIR) -> dict[str, object]:
    meta: dict[str, object] = {"additivity": metric.additivity.value}

    # A metric's owner reaches Cube and nowhere else (S-0062/owner): a metric
    # has no SQLMesh model and no dbt schema entry of its own, so a measure's
    # `meta` is the only owner slot it has. First, because it is the one key
    # here a person reads rather than a machine.
    if metric.owner is not None:
        meta["owner"] = metric.owner

    if metric.grain:
        # A metric with no measure of its own — a ratio, and since S-0050 a
        # `derived:` metric — has no grain: its components carry theirs, and an
        # empty grain entry would be noise rather than metadata.
        meta["grain"] = metric.grain

    if metric.semi_additive is not None:
        meta["semi_additive"] = {
            "over": metric.semi_additive.over.qualified,
            "rule": metric.semi_additive.rule.value,
        }

    if metric.synonyms:
        # Other names a front end may match the measure by, never its title
        # (S-0094/D-5).
        meta["synonyms"] = list(metric.synonyms)

    if metric.better is not None:
        # Which direction of change is good news, for a front end colouring a
        # delta (S-0094/D-11).
        meta["better"] = metric.better

    return meta


# ....................... #


#: Classifications that mark a Cube member `public: false` (S-0062/classification).
#:
#: **What that does, measured rather than assumed.** §5.2 says it "removes it
#: from Cube's API surface"; against Cube v1.7.18 it does not. `/meta` still
#: lists the member, carrying `public: false` and `isVisible: false`, and a
#: client that names it in a query still gets an answer
#: (`tests/e2e/test_cube_meta.py`). It is a visibility hint Cube's own UIs
#: honour — the column stops appearing in pickers — and it is not an access
#: control. `grants:` is the annotation with a mechanism behind it.
#:
#: `public` and `internal` route to metadata and nothing else, which is the same
#: amount of enforcement by a shorter road.
_UNSERVED: Final[frozenset[str]] = frozenset({"pii", "secret"})


def _classifications(mart: MartIR, ir: ProjectIR) -> dict[str, str]:
    """Each mart column's classification, read through its provenance.

    `MartColumnIR` carries `source_entity` and `source_column`, so the
    classification is looked up rather than copied onto the mart column: one
    home for the fact means a mart's view of a column cannot drift from the
    entity's. A column whose source entity is gone is not possible here — the
    mart guardrail refused that long before emission — and a lookup miss
    therefore leaves the column unclassified rather than guessing.
    """
    by_entity = {
        entity.name: {column.name: column.classification for column in entity.columns}
        for entity in ir.entities
    }
    return {
        column.name: classification
        for column in mart.columns
        if (classification := by_entity.get(column.source_entity, {}).get(column.source_column))
        is not None
    }


# ....................... #


def _dimensions(mart: MartIR, ir: ProjectIR) -> list[object]:
    types_by_column = {column.name: column.type for column in mart.columns}
    classifications = _classifications(mart, ir)
    # The shared dimension a role-playing column serves (S-0007/what-each-fact-buys),
    # spelled ``<dimension>.<member>``: two roles of one dimension carry the
    # same string here, which is the whole of what the prefixes could not say.
    shared = {
        column.name: f"{column.role_of}.{column.source_column}"
        for column in mart.columns
        if column.role_of is not None
    }
    dimensions: list[object] = []
    # Each mart column's source, whose annotations it carries (S-0094/D-7).
    sources = source_columns(ir)
    provenance = {column.name: column for column in mart.columns}

    for dimension in mart.dimensions:  # sorted by column name on MartIR
        mart_column = provenance.get(dimension.column)
        source = (
            sources.get((mart_column.source_entity, mart_column.source_column))
            if mart_column is not None
            else None
        )
        entry: dict[str, object] = {
            "name": dimension.column,
            **(_annotations(source.description, source.label) if source is not None else {}),
            "sql": dimension.column,
        }
        meta: dict[str, object] = {}
        if dimension.ref.role is not None:
            # A date-role bucket column (S-0027/D-4): a time dimension whose
            # bucket is recorded as meta.granularity.
            entry["type"] = "time"
            meta["granularity"] = dimension.ref.dimension
        else:
            column_type = types_by_column[dimension.column]

            if isinstance(column_type, VectorType):
                # Cube has no dimension type for an embedding vector, and the
                # column is a retrieval surface rather than something to group
                # by: refused by name (S-0025/D-3) rather than a KeyError from
                # the type map.
                msg = (
                    f"cube cannot carry the vector column {dimension.column!r} as a "
                    "dimension: Cube has no dimension type for an embedding. Fix: leave the "
                    "vector out of the mart's dimensions — a retrieval profile reads it "
                    "from the relation (S-0011/D-10)"
                )
                raise UnsupportedByTarget(msg)

            entry["type"] = _DIMENSION_TYPES[type(column_type)]

        role_of = shared.get(dimension.column)

        if role_of is not None:
            meta["role_of"] = role_of

        classification = classifications.get(dimension.column)

        if classification is not None:
            meta["classification"] = classification

        if classification in _UNSERVED:
            entry["public"] = False

        if source is not None and source.synonyms:
            meta["synonyms"] = list(source.synonyms)

        if meta:
            entry["meta"] = meta

        dimensions.append(entry)

    return dimensions


# ....................... #


def _stored_measure(metric: MetricIR, mart: MartIR, ir: ProjectIR) -> dict[str, object]:
    measure_type = _MEASURE_TYPES.get(metric.agg) if metric.agg is not None else None

    if measure_type is None:
        msg = (
            f"metric {metric.name!r} uses aggregation {metric.agg!r}, which has no Cube "
            f"measure type mapping; supported: {sorted(_MEASURE_TYPES)}"
        )
        raise UnsupportedByTarget(msg)

    expr = mart_expr(metric, mart, ir)

    if expr is None:
        msg = (
            f"metric {metric.name!r} has no expression to emit as a Cube measure — only "
            "agg-over-expr metrics lower to stored measures (S-0025/cube-emitter-semantic)"
        )
        raise UnsupportedByTarget(msg)

    entry: dict[str, object] = {
        "name": metric.name,
        **_annotations(metric.description, metric.label),
        "type": measure_type,
    }

    if measure_type != "count":
        # Cube's ``count`` counts rows and takes no sql (see module docstring).
        # As this mart reads it (S-0022/D-12).
        entry["sql"] = expr.sql

    if metric.filter:
        # Cube's own measure-level filter (S-0050): the same clauses the
        # MetricFlow manifest carries, rendered by the shared function and
        # differing only in how a column is spelled — `{CUBE}.col` here,
        # `{{ Dimension('entity__col') }}` there (D15).
        entry["filters"] = [
            {
                "sql": metric_filter_sql(
                    clause,
                    ref=f"{{CUBE}}.{clause.dimension}",
                    declared=mart_column_type(mart, clause.dimension),
                    column_ref=f"{{CUBE}}.{clause.column}",
                )
            }
            for clause in metric.filter
        ]

    entry["meta"] = _metric_meta(metric)
    return entry


# ....................... #


def _measures(mart: MartIR, ir: ProjectIR, owners: dict[str, MartIR]) -> list[object]:
    metrics_by_name = measure_metrics(ir)
    owned = [name for name in mart.measures if owners[name] is mart]  # sorted on MartIR

    # A mart's `measures:` is "metrics this mart serves" (spec reference), not
    # "numbers this mart stores". A computed metric is served by *computing* it
    # from components the mart does store, so it is skipped here and picked up
    # by the ratio pass below — which is what MetricFlow already did with the
    # same spec. Refusing it made Cube the one target that rejected a project the
    # other three compiled, and only when the author named the metric explicitly:
    # leaving it out of `measures:` emitted the very same calculated measure.
    #
    # Only the *ratio* form has a calculated shape, so the skip has to be exactly
    # as wide as the pass that picks it back up — `COMPUTED` minus `RATIO`, which
    # is `NON_ADDITIVE`, is what this loop refuses. From a spec it cannot fire:
    # such a metric must carry a derived: block (S-0053/D-14), and
    # `_refuse_time_shaped` refuses every derived: metric before any cube is
    # built. It stays for an IR assembled some other way, where skipping the
    # metric drops it from the artifact silently, and a ratio naming it as a
    # component then templates `{member}` against a measure the cube does not
    # define.
    for name in owned:
        metric = metrics_by_name[name]
        if metric.additivity is Additivity.NON_ADDITIVE:
            msg = (
                f"metric {name!r} is non_additive, which Cube has no calculated-measure "
                "shape for — only a ratio lowers, to '{num} / NULLIF({den}, 0)' "
                "(S-0025/cube-emitter-semantic). Fix: if it is a quotient, declare "
                "additivity: ratio with ratio: {numerator, denominator} naming its two "
                f"additive components; otherwise drop {name!r} from this mart's measures: "
                "and let a target that can decompose it serve the metric"
            )
            raise UnsupportedByTarget(msg)

    measures: list[object] = [
        _stored_measure(metrics_by_name[name], mart, ir)
        for name in owned
        if metrics_by_name[name].additivity not in COMPUTED
    ]
    owned_set = frozenset(owned)

    for metric in ir.metrics:  # sorted by name on ProjectIR
        ratio = metric.ratio
        if (
            metric.additivity is Additivity.RATIO
            and ratio is not None
            and ratio.numerator in owned_set
            and ratio.denominator in owned_set
        ):
            measures.append(
                {
                    "name": metric.name,
                    **_annotations(metric.description, metric.label),
                    "type": "number",
                    "sql": f"{{{ratio.numerator}}} / NULLIF({{{ratio.denominator}}}, 0)",
                    "meta": _metric_meta(metric),
                }
            )

    return measures


# ....................... #


def _pre_aggregations(mart: MartIR, ir: ProjectIR, owners: dict[str, MartIR]) -> list[object]:
    """The ``pre_aggregations`` block for every rollup of this mart
    (S-0065/targets, S-0065/phasing (P-3)) — the payoff the feature is worth its cost for.

    **This is the whole of P3, and deliberately.** §12 sends §9's third risk —
    whether Cube's own query-time matching agrees with the obligation bloomery
    discharged — to S-0006's capability matrix to be *measured*, rather than
    asserted here. So this function states what a rollup is and lets Cube
    decide when to use it; what it must never do is state more than R013
    proved.

    It states less, in fact, and that is the safety argument. A pre-aggregation
    Cube may serve a query from is bounded by what it contains, so the only
    measures listed are the ones the rollup *stores* and this cube *serves* —
    what it carries, less the computed ones, less the ones ``measure_owners``
    put on a cheaper mart — and the only dimensions are the ones it keeps. A query naming a measure R013 refused, or a dimension
    the rollup dropped, cannot match — Cube falls back to the mart, which is
    the correct answer arrived at by Cube's own rules rather than by trusting
    them.

    **Row 14 (`LOCKED`) needs no filter here.** The block is a key inside the
    parent mart's own document, so :meth:`CubeEmitter.emit` still walks
    ``ir.marts`` alone: a rollup becomes no cube, no view and no member, and
    ``measure_owners`` is never asked about one because a rollup is never among
    its candidates. That is the same argument P2 made about ``ProjectIR.marts``,
    reaching the same place from the emitter side.

    Three shapes are decided here that §5.3 does not settle (logs/T-0035.md):

    - ``time_dimension`` is named only when the rollup keeps exactly **one**
      date-role bucket. Cube allows one per pre-aggregation, and a bucket is
      the only kind of kept column carrying the ``granularity`` that must
      accompany it — a plain ``date`` column would need one invented. With
      zero or several, every kept column is an ordinary dimension: the
      pre-aggregation is semantically identical and only less partitionable,
      which is a performance property rather than a wrong number.
    - No ``refresh_key``. How often Cube rebuilds its own copy is a deployment
      fact bloomery is not a source for, and S-0034/D-52 already says nothing
      about how a relation is built is Cube's to refuse.
    - ``type: rollup`` is written even though it is Cube's default. This file
      is read by people auditing what bloomery generated, ``rollup`` is the
      word the design uses for the thing, and a default that moves in a future
      Cube release would otherwise change what an unchanged artifact means.

    A ratio is absent for the reason it is absent from the gold model:
    :func:`~bloomery.emit.lower.rollup_measures` skips a
    :data:`~bloomery.ir.COMPUTED` metric, and Cube recomputes the quotient from
    the operands R013 required the rollup to carry. Listing the calculated
    measure instead would ask Cube to pre-aggregate a number that is never
    stored.
    """

    granularities = {
        dimension.column: dimension.ref.dimension
        for dimension in mart.dimensions
        if dimension.ref.role is not None
    }
    blocks: list[object] = []

    for rollup in ir.rollups:  # sorted by name on ProjectIR
        if rollup.of != mart.name:
            continue

        buckets = [column for column in rollup.keep if column in granularities]
        timed = buckets[0] if len(buckets) == 1 else None
        grouped = [column for column in rollup.keep if column != timed]
        stored = rollup_measures(rollup, ir)

        if not stored:
            # Decided rather than inherited. A pre-aggregation of nothing is not
            # a valid Cube model, and the compile path cannot produce one — R013
            # requires a ratio's operands be carried and they are additive, so a
            # proven rollup always stores at least one number. This emitter is
            # public and takes any `ProjectIR`, though, so the case is
            # constructible: refused loudly here rather than written out as
            # `measures: []`, which Cube rejects at load with no mention of
            # bloomery (S-0025/D-3).
            msg = (
                f"rollup {rollup.name!r} stores no measure, so its Cube pre-aggregation would "
                "aggregate nothing — a rollup carries at least one number that is not "
                "computed at query time (S-0065/targets). Fix: name an additive measure among "
                "the rollup's measures:"
            )
            raise UnsupportedByTarget(msg)

        # Only the measures *this* cube defines. `MartIR.measures` is "metrics
        # this mart serves", and `measure_owners` puts each one on exactly one
        # cube — so a mart listing a metric a cheaper mart owns emits no measure
        # for it here, and a pre-aggregation naming it would reference a member
        # the cube does not define. Filtered rather than refused, which is what
        # this file already does with a ratio whose components sit elsewhere:
        # the measure is served, on the cube that owns it, and no query against
        # *this* cube can ask for it — so the block would have been unusable
        # rather than merely absent.
        owned = [metric for metric in stored if owners[metric.name] is mart]

        if not owned:
            continue

        entry: dict[str, object] = {
            "name": rollup.name,
            "type": "rollup",
            # `rollup.measures` names what the author declared; this names what
            # the relation stores and this cube serves.
            "measures": [f"CUBE.{metric.name}" for metric in owned],
        }

        if grouped:
            # A rollup keeping only its time bucket groups by nothing else, and
            # an empty `dimensions:` is noise rather than information.
            entry["dimensions"] = [f"CUBE.{column}" for column in grouped]

        if timed is not None:
            entry["time_dimension"] = f"CUBE.{timed}"
            entry["granularity"] = granularities[timed]

        blocks.append(entry)

    return blocks


# ....................... #


def _cube_artifact(
    mart: MartIR, ir: ProjectIR, owners: dict[str, MartIR], ctx: EmitContext
) -> EmittedArtifact:
    physical = qualified(ctx.naming, mart.name, Layer.GOLD)
    cube: dict[str, object] = {
        "name": mart.name,
        # Cube's display name for the cube (S-0094/D-12), present only when authored.
        **_annotations(None, mart.label),
        "sql_table": physical.dotted,
        "dimensions": _dimensions(mart, ir),
        "measures": _measures(mart, ir, owners),
    }

    if mart.owner is not None:
        # Cube's own `meta`, on the cube rather than on a measure. Absent when
        # undeclared, for the same reason the pre-aggregations key is: an empty
        # `meta` on every cube would move every existing golden to say nothing.
        cube["meta"] = {"owner": mart.owner}
    pre_aggregations = _pre_aggregations(mart, ir, owners)

    if pre_aggregations:
        # Absent rather than empty on a mart nothing rolls up: every project
        # before S-0065 has no rollups at all, and an empty key on every cube
        # would move every existing golden to say nothing new.
        cube["pre_aggregations"] = pre_aggregations

    document: dict[str, object] = {"cubes": [cube]}
    return EmittedArtifact.create(
        path=f"model/cubes/{mart.name}.yml",
        content=_header(ctx) + _yaml(document),
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _view_artifact(mart: MartIR, ctx: EmitContext) -> EmittedArtifact:
    document: dict[str, object] = {
        "views": [
            {
                "name": f"{mart.name}_view",
                # The view a front end lists carries the mart's title too (S-0094/D-12).
                **_annotations(None, mart.label),
                "cubes": [{"join_path": mart.name, "includes": "*"}],
            }
        ]
    }
    return EmittedArtifact.create(
        path=f"model/views/{mart.name}_view.yml",
        content=_header(ctx) + _yaml(document),
        kind=ArtifactKind.MODEL,
    )


# ....................... #


def _refuse_grants(ir: ProjectIR) -> None:
    """Refuse a project declaring grants when the target is Cube (D5).

    Refused rather than dropped, which is the whole of the decision. Cube reads
    relations it does not own — it issues queries against a warehouse someone
    else creates — so it has no mechanism to apply a grant with. Emitting the
    block anyway would put a restriction in a file that never restricts
    anything, and dropping it silently would let a project believe a
    restriction it declared is in force on every target it compiles for. That
    is the silent degradation S-0025/D-3 exists to prevent.

    By existence and project-wide, like the refusal below it: a grant on an
    *entity* has no cube of its own, so a per-cube check would pass a project
    whose silver relations are restricted and say nothing. A rollup has none
    either, and it was missed for exactly that reason (PR #113 review).
    """

    granted = [
        *((f"entity {entity.name!r}") for entity in ir.entities if entity.grants is not None),
        *((f"mart {mart.name!r}") for mart in ir.marts if mart.grants is not None),
        # Rollups too. A rollup declares its own audience (S-0062/D-12), so
        # leaving it out meant a project granting only a rollup compiled here
        # with the restriction dropped — the silent degradation this refusal
        # exists to prevent, reintroduced by adding a third node kind that can
        # carry grants and updating two of the places that read them.
        *((f"rollup {rollup.name!r}") for rollup in ir.rollups if rollup.grants is not None),
    ]

    if granted:
        msg = (
            f"{granted[0]} declares grants:, which Cube cannot apply — it reads relations "
            "it does not own, so a grant emitted here would be a restriction in a file "
            "that restricts nothing (S-0062/D-5). Fix: compile this project for SQLMesh "
            "or dbt, which do apply grants, and keep Cube for the semantic layer over "
            "relations those targets have already restricted"
        )
        raise UnsupportedByTarget(msg)


# ....................... #


def _refuse_time_shaped(ir: ProjectIR) -> None:
    """Refuse the two S-0050 forms Cube has no measure shape for (D11).

    Project-wide rather than per mart, and by *existence* rather than by a
    mart naming the metric: a derived metric need not be listed in any mart's
    ``measures:`` at all (S-0050/D-4), so a per-mart check would let one pass
    unmentioned — Cube would emit a complete-looking model quietly missing the
    metric, which is the silent hole the refusal exists to prevent.

    **Period-over-period is not missing from Cube, it lives elsewhere in it.**
    Cube answers it at query time (``compareDateRange`` over a time dimension)
    rather than as a stored measure definition, so there is nothing here to
    emit and a Cube consumer is not blocked. A cumulative window maps onto
    ``rolling_window`` in its trailing form only, and ``grain_to_date`` has no
    equivalent; refusing both is one rule where supporting half would be a rule
    and an exception.
    """

    for metric in ir.metrics:  # sorted by name on ProjectIR
        if metric.derived is not None:
            msg = (
                f"metric {metric.name!r} is derived: over other metrics, which Cube has no "
                "measure shape for — a stored measure aggregates a column, and an offset "
                "input has no static form at all (Cube compares periods at query time via "
                "compareDateRange). Fix: keep the metric for the MetricFlow manifest and "
                "ask Cube for the comparison at query time, or express a division as "
                "ratio: {numerator, denominator}, which does lower here"
            )
            raise UnsupportedByTarget(msg)

        if metric.cumulative is not None:
            msg = (
                f"metric {metric.name!r} declares cumulative:, which Cube expresses only "
                "as a trailing rolling_window — grain_to_date has no equivalent, and "
                "supporting one form silently would make what a cumulative metric means "
                "depend on which of the two was written. Fix: keep the metric for the "
                "MetricFlow manifest, or drop cumulative: and accumulate downstream"
            )
            raise UnsupportedByTarget(msg)


# ....................... #


class CubeEmitter:
    """S-0025/cube-emitter-semantic: one cube per mart, one view per mart — YAML data model
    files, dialect-independent by construction."""

    name = "cube"

    # ....................... #

    def emit(self, ir: ProjectIR, ctx: EmitContext) -> tuple[EmittedArtifact, ...]:
        """Lower every mart to a cube and a view; artifacts sorted by path,
        content ending in exactly one newline (S-0020/determinism-rules-package-wide rule 5). A
        project without marts emits nothing — Cube has no silver surface."""

        # Grants are refused over *this* project, before the composition
        # (PR review of S-0002): a grant an upstream declared is applied by
        # the upstream's own SQLMesh or dbt compile, and the fix this refusal
        # names is one a downstream cannot carry out — neither SQL target
        # emits a model for an imported relation, so neither can restrict one.
        # Refusing there left a downstream author a message about a node they
        # neither own nor can edit, with no remedy on any target.
        _refuse_grants(ir)
        # An imported mart is read as a mart (S-0002/D-2): this target builds
        # nothing, so describing a relation the upstream maintains is the whole
        # of what it does for a local one too — the relation is named under the
        # policy both projects share (S-0002/D-7).
        composed = with_imported(ir)
        # Over the composition, unlike the refusal above, and for the reason
        # that refusal is project-wide: an imported derived or cumulative
        # metric has no Cube shape either, and a mart need not name it
        # (S-0050/D-4), so narrowing this to the local project would drop it
        # from the artifact in silence rather than say so. The remedy is the
        # downstream's own — its imports: list is what brought the metric in.
        _refuse_time_shaped(composed)
        owners = measure_owners(composed)
        artifacts: list[EmittedArtifact] = []

        for mart in composed.marts:  # sorted by name on ProjectIR
            artifacts.append(_cube_artifact(mart, composed, owners, ctx))
            artifacts.append(_view_artifact(mart, ctx))

        return tuple(sorted(artifacts, key=lambda a: a.path))
