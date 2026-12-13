"""The MetricFlow planner adapter (S-0030/the-adapter-and-the-render-only-client, S-0030 R2): the shipped backend
behind S-0028's ``Planner`` port. ``plan()`` validates, runs the coverage
precheck (refusal before delegation — S-0030/D-6), hydrates the manifest
lookup through the injected :class:`~bloomery.runtime.LruManifestHydrator`,
drives ``MetricFlowEngine.explain()`` — which renders SQL and **never
executes** (the render-only client raises on every execution member) — and
translates the result back into a :class:`~bloomery.planner.result.QueryPlan`
in bloomery names.

MetricFlow types never cross the port boundary (S-0030/D-2): its
exceptions are translated into the S-0028 taxonomy at :func:`translate_mf_error`
(an unrecognized one becomes a plain ``PlannerError`` preserving the
message), and its spec objects are consumed inside
:mod:`bloomery.planner.names` / :mod:`bloomery.planner.explain` only.

``limit`` is clamped to ``max_limit`` (default 50 000, S-0028/D-4);
clamping appends a ``QueryPlan.warnings`` entry, as does a ``time_grain``
with no date-role dimension to apply to.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
from datetime import datetime
from typing import TYPE_CHECKING, Final

from metricflow.engine.metricflow_engine import (
    MetricFlowEngine,
    MetricFlowQueryRequest,
    OutputColumnOrderMode,
)
from metricflow_semantics.errors.error_classes import (
    InvalidQueryException,
    InvalidQuerySyntax,
    MetricFlowException,
    MetricNotFoundError,
    UnknownMetricError,
)
from sqlglot import TokenType
from sqlglot.dialects.dialect import Dialect

import bloomery.planner.compose as compose
import bloomery.planner.coverage as coverage
import bloomery.planner.explain as explain
import bloomery.planner.filters as filters
import bloomery.planner.instant as instant
import bloomery.planner.names as names
from bloomery.compile import Target
from bloomery.dialects import get_dialect
from bloomery.errors import (
    AmbiguousDimension,
    InvalidRequest,
    PlannerError,
    UnknownMember,
    UnreachableAtGrain,
    guaranteed,
)
from bloomery.ir import COMPUTED
from bloomery.naming import DefaultNaming
from bloomery.planner import semantic_plan
from bloomery.planner.result import ColumnDescriptor, QueryPlan
from bloomery.runtime import sql_client_for_dialect

if TYPE_CHECKING:
    from collections.abc import Sequence

    from metricflow.engine.metricflow_engine import MetricFlowExplainResult

    from bloomery.ir import MetricIR, ProjectIR
    from bloomery.naming import NamingPolicy
    from bloomery.planner.names import ResolvedDimension
    from bloomery.planner.policy import RowPolicy
    from bloomery.planner.request import MetricRequest, Scalar
    from bloomery.runtime import LruManifestHydrator

# ----------------------- #

__all__ = [
    "MetricFlowPlanner",
    "translate_mf_error",
]

#: The aggregations whose answer over no rows is 0 (S-0101/D-1).
_COUNTED: Final = frozenset({"count", "count_distinct"})

#: The delegation boundary (S-0004 (§4)).
_LOG = logging.getLogger("bloomery.planner")

#: Message fragments classifying ``InvalidQueryException`` — MetricFlow
#: raises one class for many causes; the coverage precheck catches nearly
#: all of them first, so this table is the belt-and-braces second net.
_UNKNOWN_FRAGMENTS = ("does not match", "unknown", "not found", "no matching items")


def translate_mf_error(error: MetricFlowException) -> PlannerError:
    """One MetricFlow exception as its bloomery-taxonomy equivalent
    (S-0030/D-2): callers never catch a MetricFlow class. Unrecognized
    errors become a plain :class:`PlannerError` preserving the message."""
    message = str(error)

    if isinstance(error, InvalidQuerySyntax):
        return InvalidRequest(f"MetricFlow rejected the request syntax: {message}")

    if isinstance(error, (UnknownMetricError, MetricNotFoundError)):
        return UnknownMember(message)

    if isinstance(error, InvalidQueryException):
        lowered = message.lower()
        if "ambiguous" in lowered:
            return AmbiguousDimension(message)
        if any(fragment in lowered for fragment in _UNKNOWN_FRAGMENTS):
            return UnknownMember(message)
        if "join" in lowered or "common semantic model" in lowered:
            return UnreachableAtGrain(message)
        return InvalidRequest(message)

    return PlannerError(f"MetricFlow failed to plan the request: {message}")


# ....................... #


class MetricFlowPlanner:
    """S-0028's ``Planner`` port, backed by an embedded MetricFlow.

    ``naming`` must be the policy the hydrated manifests were emitted with
    (it shapes the gold relations named in refusal messages and
    explanations); it defaults to :class:`~bloomery.naming.DefaultNaming`,
    matching :class:`~bloomery.runtime.LruManifestHydrator`'s build path.

    **Safe to share across threads.** Every attribute below is set here and
    only read afterwards; :meth:`plan` takes the IR, the request and the
    dialect as arguments and holds no state between calls, so one planner
    serving a whole service is the intended shape rather than a tolerated
    one. The obligations that remain are the hydrator's — see
    :class:`~bloomery.runtime.LruManifestHydrator`.
    """

    def __init__(
        self,
        hydrator: LruManifestHydrator,
        max_limit: int = 50_000,
        default_limit: int | None = None,
        *,
        naming: NamingPolicy | None = None,
        built_by: Target | None = None,
    ) -> None:
        # The target that built the warehouse's silver layer, which is where a
        # point-in-time request reads versions from (S-0100/D-5). Only the two
        # that build one can be named.
        if built_by is not None and built_by not in (Target.SQLMESH, Target.DBT):
            msg = (
                f"built_by {built_by!r} builds no silver layer to read versions from "
                "(S-0100/D-5). Fix: pass Target.SQLMESH or Target.DBT, whichever built "
                "the warehouse"
            )
            raise InvalidRequest(msg)
        self._hydrator = hydrator
        self._max_limit = max_limit
        self._default_limit = default_limit
        self._naming = naming if naming is not None else DefaultNaming()
        self._built_by = built_by

    # ....................... #

    def _effective_limit(self, request: MetricRequest) -> tuple[int | None, tuple[str, ...]]:
        limit = request.limit if request.limit is not None else self._default_limit

        if limit is not None and limit > self._max_limit:
            warning = (
                f"limit {limit} exceeds the planner's max_limit {self._max_limit}; "
                f"clamped to {self._max_limit}"
            )
            return self._max_limit, (warning,)

        return limit, ()

    # ....................... #

    def _branch(
        self,
        engine: MetricFlowEngine,
        resolved: coverage.Coverage,
        metrics_by_name: dict[str, MetricIR],
        *,
        request: MetricRequest,
        policy: RowPolicy | None,
        binds: filters.Binds | None,
    ) -> tuple[str, tuple[ColumnDescriptor, ...], MetricFlowExplainResult]:
        """One branch, rendered by MetricFlow as the single-mart request it is.

        The request's filters and the row policy **do** reach it, resolved
        against this branch's own mart: a restriction that could not reach
        every branch had the whole request refused before this ran
        (logs/T-0027.md, D-176), so a branch here is one that can evaluate all
        of them. They go through the same :mod:`~bloomery.planner.filters`
        pipeline the single-mart path uses — one renderer, one set of
        injection rules, policy prepended.

        ``order_by`` and ``limit`` do not. Both belong to the composed
        statement, because a branch sorted before the join has its order undone
        by it and a branch truncated before the join answers from a prefix
        (D-182).

        The metrics asked for are the branch's **components**, which for a
        computed metric are not the names the caller requested (D3).
        """

        entity = names.entity_key(resolved.mart)
        mf_request = MetricFlowQueryRequest.create(
            metric_names=names.to_mf_metrics(resolved.metrics),
            group_by_names=names.to_mf_group_by(resolved.dimensions, entity=entity),
            where_constraints=list(
                filters.to_where(
                    request.filters,
                    resolved.filter_dimensions,
                    mart=resolved.mart,
                    entity=entity,
                    policy=policy,
                    policy_dimension=resolved.policy_dimension,
                    binds=binds,
                )
            )
            or None,
            output_column_order_mode=OutputColumnOrderMode.INPUT_ORDER,
        )

        try:
            result = engine.explain(mf_request)
        except MetricFlowException as error:
            raise translate_mf_error(error) from error

        return (
            result.sql_statement.sql,
            names.columns_from(
                result.query_spec, mart=resolved.mart, metrics_by_name=metrics_by_name
            ),
            result,
        )

    # ....................... #

    def _measures(
        self,
        ir: ProjectIR,
        request: MetricRequest,
        branches: tuple[coverage.Coverage, ...],
    ) -> tuple[compose.Measure, ...]:
        """Every requested metric as the composed statement produces it.

        The projection comes from :func:`coverage.composed_projection` rather
        than being read off the request a second time — the precheck accepted
        the request on exactly those projections, and a planner deriving its
        own would be S-0055/D-11's divergence one level up. What is added
        here is the only thing coverage does not know: which branch index each
        component landed on.
        """

        owner = {
            component: index
            for index, resolved in enumerate(branches)
            for component in resolved.metrics
        }

        return tuple(
            compose.Measure(
                name=projection.name,
                inputs=tuple(
                    (alias, owner[component], component) for alias, component in projection.inputs
                )
                or ((projection.name, owner[projection.name], projection.name),),
                expr=projection.expr.ast() if projection.expr is not None else None,
            )
            for projection in coverage.composed_projection(ir, request)
        )

    # ....................... #

    def _composed(
        self,
        ir: ProjectIR,
        request: MetricRequest,
        branches: tuple[coverage.Coverage, ...],
        *,
        dialect: str,
        policy: RowPolicy | None,
        binds: filters.Binds | None,
        paramstyle: str | None,
    ) -> QueryPlan:
        """A cross-mart request, answered by joining branch aggregates
        (S-0055/D-9).

        Every branch is a request this planner already answered; what is new
        is the statement around them, which is bloomery's own SQL and carries
        bloomery's null semantics (D13). The branches arrive sorted by mart
        name so two runs compose the same query; the result's **columns** stay
        in request order, because that is part of the answer.
        """

        metrics_by_name = {metric.name: metric for metric in ir.metrics}
        lookup = self._hydrator.get(ir)
        engine = MetricFlowEngine(
            semantic_manifest_lookup=lookup, sql_client=sql_client_for_dialect(dialect)
        )

        def branch_request(resolved: coverage.Coverage) -> MetricRequest:
            """The request as *this branch* answers it.

            Its own components rather than the caller's metrics, and neither
            `order_by` nor `limit`: both are the composed statement's
            (D-182), and `order_by` naming a metric no branch was asked for
            would not even construct — `MetricRequest` refuses an order field
            that is not a requested metric or dimension (S-0028/D-4). The
            filters stay, because the branch is where they are applied.
            """

            return dataclasses.replace(request, metrics=resolved.metrics, order_by=(), limit=None)

        rendered = [
            self._branch(
                engine, resolved, metrics_by_name, request=request, policy=policy, binds=binds
            )
            for resolved in branches
        ]
        width = len(request.dimensions)
        keys = coverage.composed_keys(request, branches)
        measures = self._measures(ir, request, branches)
        limit, warnings = self._effective_limit(request)
        # A date-role dimension is answered under its re-bucketed name, so an
        # `order_by` naming the requested spelling has to be translated to the
        # one the composed statement projects (`ordered_day` → `ordered_month`).
        #
        # An identity map today, and kept rather than dropped. A date role may
        # only name a column of its mart's **base** entity, so two marts at
        # different grains cannot expose one date column as a role, and D12
        # refuses two roles of different origin — no composed request re-buckets
        # anything (logs/T-0027.md, finding 3). What is unreachable is the
        # grammar's doing rather than this planner's, and the day a mart may
        # carry a flattened role, the translation has to already be here: its
        # absence answers, it does not fail.
        effective = dict(zip(request.dimensions, keys, strict=True))
        ordering = tuple(
            (effective.get(spec.field, spec.field), spec.direction) for spec in request.order_by
        )
        projected = {*keys, *(measure.name for measure in measures)}

        # The composed statement can only order by what it projects, and the
        # field reaches `_ordering` as SQL text. `MetricRequest` already refuses
        # an order field that is not a requested metric or dimension (S-0028
        # D4), so this cannot fire — it is the second net `names.to_mf_order`
        # holds under the single-mart path, kept because this path builds the
        # clause itself instead of handing a name to MetricFlow.
        if unknown := sorted(field for field, _direction in ordering if field not in projected):
            raise PlannerError(  # pragma: no cover — MetricRequest refuses this first
                f"order_by names {unknown}, which the composed statement does not project "
                "— a cross-grain answer can only be ordered by its own columns (S-0028/D-4)"
            )

        sql = compose.compose(
            [
                compose.Branch(
                    sql=branch_sql,
                    keys=tuple(column.sql_alias for column in columns[:width]),
                )
                for branch_sql, columns, _result in rendered
            ],
            keys=keys,
            measures=measures,
            order_by=ordering,
            limit=limit,
            dialect=get_dialect(dialect),
        )
        # The key columns keep the type and role the branch resolved them to
        # and take the composed statement's own alias, since that is what the
        # SQL projects (logs/T-0026.md, D-165). A stored measure is already
        # what its branch called it; a computed one belongs to no branch and
        # is described here (D3).
        columns = tuple(
            dataclasses.replace(column, name=name, sql_alias=name)
            for column, name in zip(rendered[0][1][:width], keys, strict=True)
        ) + tuple(
            names.composed_column(metrics_by_name[measure.name])
            if measure.expr is not None
            else guaranteed(
                (
                    descriptor
                    for descriptor in rendered[measure.inputs[0][1]][1][width:]
                    if descriptor.name == measure.name
                ),
                expected=f"a column descriptor for measure {measure.name!r}",
                by="the branch that was asked for it, which returns one per metric",
            )
            for measure in measures
        )
        # Kept per branch as well as merged. The merged explanation speaks the
        # *requested* spelling of a dimension, which is right for a reader and
        # wrong for a branch's plan: `SemanticPlan` is lowered rather than
        # shown, so a branch whose `Filter` said `region` while its scan
        # restricts `order_region` would lower into a predicate on a column
        # that relation does not have — and the `Aggregate` beside it already
        # names the branch-local column, so the plan contradicted itself
        # (logs/T-0027.md, finding 7).
        per_branch = [
            explain.build(
                result,
                resolved,
                ir,
                branch_request(resolved),
                naming=self._naming,
                policy_applied=policy is not None,
            )
            for resolved, (_sql, _columns, result) in zip(branches, rendered, strict=True)
        ]
        explanation = explain.merge(
            per_branch,
            order=request.metrics,
            computed=tuple(
                explain.composed_measure(metrics_by_name[measure.name], metrics_by_name)
                for measure in measures
                if measure.expr is not None
            ),
            filters=explain.composed_clauses(request),
            policy_applied=policy is not None,
        )
        warnings += self._composed_warnings(request, branches)

        composed = semantic_plan.compose(
            [
                (
                    semantic_plan.build(
                        resolved,
                        branch_request(resolved),
                        metrics_by_name,
                        filters=explain.applied_predicates(
                            branch,
                            branch_request(resolved),
                            resolved,
                            metrics_by_name,
                            policy=policy,
                        ),
                    ),
                    tuple(dimension.name for dimension in resolved.dimensions),
                )
                for resolved, branch in zip(branches, per_branch, strict=True)
            ],
            keys,
            request.metrics,
            # A metric computed above the join is stated by a `Compute`
            # node (S-0071/compute-arithmetic-above-an-aggregate). It used to withhold the plan: the
            # vocabulary had no arithmetic, so the alternative was a plan
            # claiming the join produced a column it does not
            # (logs/T-0027.md, D-178).
            computed=tuple(
                (measure.name, semantic_plan.expression(metrics_by_name[measure.name]))
                for measure in measures
                if measure.expr is not None
            ),
            computed_inputs=tuple(
                dict.fromkeys(
                    column
                    for measure in measures
                    if measure.expr is not None
                    for _alias, _branch, column in measure.inputs
                )
            ),
        )

        sql = _zeroed(sql, dialect=dialect, aliases=_counted(columns, metrics_by_name))
        sql, params = _spelled(sql, binds, paramstyle)
        return QueryPlan(
            sql=sql,
            columns=columns,
            mart=branches[0].mart.name,
            marts=tuple(resolved.mart.name for resolved in branches),
            warnings=warnings,
            explanation=explanation,
            fingerprint=_fingerprint(sql, params),
            params=params,
            shape=_shape(sql),
            semantic=guaranteed(
                (plan for plan in (composed,) if plan is not None),
                expected="a semantic plan for every composed request this planner answers",
                by=(
                    "`compose`, which withholds only where a branch could not be stated, and "
                    "every branch is the same `build` that is total for a request "
                    "`coverage.resolve_request` accepted"
                ),
            ),
        )

    # ....................... #

    def _composed_warnings(
        self, request: MetricRequest, branches: tuple[coverage.Coverage, ...]
    ) -> tuple[str, ...]:
        """What a composed plan has to say about what it did not do.

        Only the `time_grain` case is left. P1 also dropped the planner's
        default limit and said so, because a limit pushed into a branch
        truncates it before the join; P2 puts the limit on the composed
        statement instead, where it means what the caller asked for
        (logs/T-0027.md, D-182).
        """

        warnings: tuple[str, ...] = ()

        if request.time_grain is not None and not any(
            dimension.role is not None for resolved in branches for dimension in resolved.dimensions
        ):
            warnings += (
                (
                    f"time_grain {request.time_grain.value!r} has no date-role dimension "
                    "in the request to apply to; ignored"
                ),
            )

        return warnings

    # ....................... #

    def _instant(
        self,
        ir: ProjectIR,
        request: MetricRequest,
        *,
        dialect: str,
        policy: RowPolicy | None,
        paramstyle: str | None,
    ) -> QueryPlan:
        """A point-in-time request (S-0100): the plan without ``valid_at``,
        with its statement replaced by one that reads every ``type2``
        dimension at the instant.

        The plain plan is planned first, so a request is refused for what it
        asks before it is refused for when, and its columns, warnings and
        explanation are the ones the same request gets without an instant
        (S-0100/D-10). Only the statement around the branch is new.
        """

        at = guaranteed(
            (value for value in (request.valid_at,) if isinstance(value, datetime)),
            expected="valid_at, as a datetime, on a request routed to the instant path",
            by="plan, which routes here only when it is set, and MetricRequest, which normalizes it",
        )
        rendered_at = at.isoformat()
        plain_request = dataclasses.replace(request, valid_at=None)
        plain = self.plan(ir, plain_request, dialect=dialect, policy=policy, paramstyle=paramstyle)
        branches = coverage.resolve_branches(ir, plain_request, naming=self._naming, policy=policy)
        read = instant.admitted(ir, plain_request, branches, at=rendered_at)

        if read is None:
            warning = (
                f"valid_at {rendered_at} reads no scd: type2 dimension in this request; ignored"
            )
            return dataclasses.replace(plain, warnings=(*plain.warnings, warning))

        if self._built_by is None:
            msg = (
                f"valid_at {rendered_at} reads an scd: type2 dimension from its history "
                "relation, whose name depends on the target that built the warehouse, and "
                "this planner was not told which (S-0100/D-5). Fix: construct "
                "MetricFlowPlanner(..., built_by=Target.SQLMESH) or built_by=Target.DBT"
            )
            raise InvalidRequest(msg)

        resolved = branches[0]  # `admitted` refused a request served by several
        port = get_dialect(dialect)
        metrics_by_name = {metric.name: metric for metric in ir.metrics}
        under = instant.branch_request(ir, plain_request, resolved, read)
        beneath = dataclasses.replace(
            coverage.resolve_branches(ir, under, naming=self._naming, policy=policy)[0],
            metrics=under.metrics,
        )
        binds = filters.Binds(dialect) if paramstyle is not None else None
        engine = MetricFlowEngine(
            semantic_manifest_lookup=self._hydrator.get(ir),
            sql_client=sql_client_for_dialect(dialect),
        )
        branch_sql, branch_columns, branch_result = self._branch(
            engine, beneath, metrics_by_name, request=under, policy=policy, binds=binds
        )
        width = len(under.dimensions)
        branch_dimensions = {
            spelling: column.sql_alias
            for spelling, column in zip(under.dimensions, branch_columns[:width], strict=True)
        }
        branch_measures = {column.name: column.sql_alias for column in branch_columns[width:]}

        def reference(dimension: ResolvedDimension) -> str:
            return port.render(read.column(dimension.name))

        re_read = [
            (clause, resolutions)
            for clause, resolutions in zip(
                plain_request.filters, resolved.filter_dimensions, strict=True
            )
            if any(read.reads(dimension) for dimension in resolutions)
        ]
        at_sql = instant.at_expression(at, binds.marker if binds is not None else None)
        where = tuple(
            filters._clause(
                clause,
                resolutions,
                mart=resolved.mart,
                entity=names.entity_key(resolved.mart),
                binds=binds,
                reference_of=reference,
            )
            for clause, resolutions in re_read
        )
        # Each dimension keeps the plain plan's own alias, entity-qualified, so
        # the columns are the plain plan's unchanged and a metric sharing a
        # dimension's name cannot collide with it (S-0100/D-10).
        dimension_columns = plain.columns[: len(request.dimensions)]
        outputs = {
            spelling: column.sql_alias
            for spelling, column in zip(request.dimensions, dimension_columns, strict=True)
        }
        sql = instant.statement(
            instant.Statement(
                branch_sql=branch_sql,
                branch_dimensions=branch_dimensions,
                branch_measures=branch_measures,
                dimensions=tuple(
                    (outputs[spelling], spelling, dimension.name if read.reads(dimension) else None)
                    for spelling, dimension in zip(
                        request.dimensions, resolved.dimensions, strict=True
                    )
                ),
                measures=tuple(
                    (projection.name, projection)
                    for projection in coverage.composed_projection(ir, plain_request)
                ),
                where=where,
                filtered=tuple(
                    dict.fromkeys(
                        dimension.name
                        for _clause, resolutions in re_read
                        for dimension in resolutions
                    )
                ),
                order_by=tuple(
                    (outputs.get(spec.field, spec.field), spec.direction)
                    for spec in request.order_by
                ),
                limit=self._effective_limit(request)[0],
            ),
            read,
            ir,
            at=at_sql,
            naming=self._naming,
            built_by=self._built_by,
            dialect=port,
        )
        sql = _zeroed(sql, dialect=dialect, aliases=_counted(plain.columns, metrics_by_name))
        sql, params = _spelled(sql, binds, paramstyle)

        branch_explanation = explain.build(
            branch_result,
            beneath,
            ir,
            under,
            naming=self._naming,
            policy_applied=policy is not None,
        )
        branch_plan = guaranteed(
            (
                plan
                for plan in (
                    semantic_plan.build(
                        beneath,
                        under,
                        metrics_by_name,
                        filters=explain.shared_predicates(
                            branch_explanation, beneath, policy=policy
                        ),
                    ),
                )
                if plan is not None
            ),
            expected="a semantic plan for the branch beneath an instant",
            by="admitted, which admits only additive components a mart stores",
        )
        relationships = {relationship.name: relationship for relationship in ir.relationships}
        named = (
            *(dimension.name for dimension in resolved.dimensions if read.reads(dimension)),
            *(dimension.name for _clause, resolutions in re_read for dimension in resolutions),
        )
        semantic = semantic_plan.instant(
            branch_plan,
            mart=resolved.mart,
            at=rendered_at,
            reads=tuple(
                (
                    root.joins[0].entity,
                    tuple(
                        (
                            join.entity,
                            join.relationship,
                            guaranteed(
                                (
                                    relationships[name].cardinality.value
                                    for name in (join.relationship,)
                                    if name in relationships
                                ),
                                expected=f"relationship {join.relationship!r} of the mart's join",
                                by="the mart flattener, which resolved the join through it",
                            ),
                            historical,
                        )
                        for join, historical in zip(root.joins, root.historical, strict=True)
                    ),
                    tuple(column for column, _entity_column in root.keys),
                    tuple(name for name in dict.fromkeys(named) if read.columns[name][0] == index),
                )
                for index, root in enumerate(read.roots)
            ),
            predicates=tuple(
                explain._human_clause(clause, resolutions) for clause, resolutions in re_read
            ),
            dimensions=tuple(column.name for column in dimension_columns),
            requested=request.metrics,
            metrics=metrics_by_name,
        )

        return dataclasses.replace(
            plain,
            sql=sql,
            explanation=dataclasses.replace(plain.explanation, valid_at=at),
            fingerprint=_fingerprint(sql, params),
            params=params,
            shape=_shape(sql),
            semantic=semantic,
        )

    # ....................... #

    def plan(
        self,
        ir: ProjectIR,
        request: MetricRequest,
        *,
        dialect: str,
        policy: RowPolicy | None = None,
        paramstyle: str | None = None,
    ) -> QueryPlan:
        """Pure request-time planning: SQL text plus metadata out, nothing
        executed (S-0028/D-1). Refusals raise the S-0028 taxonomy —
        ``UnknownMember`` / ``UnreachableAtGrain`` / ``AmbiguousDimension`` /
        ``InvalidRequest`` / ``FilterTypeMismatch`` — before delegation
        wherever the coverage precheck can see the problem.

        A request whose measures live on several marts is answered by
        :meth:`_composed` when S-0055/phasing (P-1)'s conditions hold, and refused by
        the precheck exactly as before when they do not — the branch is taken
        on the precheck's answer rather than on a second reading of the
        request here.

        A request with ``valid_at`` is answered by :meth:`_instant`, and one
        without it by exactly the code below (S-0100/D-2)."""
        if request.valid_at is not None:
            return self._instant(ir, request, dialect=dialect, policy=policy, paramstyle=paramstyle)

        branches = coverage.resolve_branches(ir, request, naming=self._naming, policy=policy)
        # The delegation boundary (S-0004 (§4)): one record per request, naming
        # what was asked and how many marts it takes to answer. DEBUG for the
        # reason the hydrator's record is — this runs per request, not per
        # compile, and §4's INFO budget is per compile.
        _LOG.debug(
            "planner: %d metric(s) over %d branch(es), dialect %s",
            len(request.metrics),
            len(branches),
            dialect,
        )

        # Request values bind in the caller's driver style, or stay inline
        # literals as before (S-0097/D-1).
        if paramstyle is not None and paramstyle not in filters.PARAMSTYLES:
            msg = (
                f"paramstyle {paramstyle!r} is not one of PEP 249's "
                f"{sorted(filters.PARAMSTYLES)} (S-0097/D-1)"
            )
            raise InvalidRequest(msg)
        binds = filters.Binds(dialect) if paramstyle is not None else None

        if len(branches) > 1:
            return self._composed(
                ir,
                request,
                branches,
                dialect=dialect,
                policy=policy,
                binds=binds,
                paramstyle=paramstyle,
            )

        resolved = branches[0]
        entity = names.entity_key(resolved.mart)
        warnings: tuple[str, ...] = ()

        if request.time_grain is not None and not any(
            dimension.role is not None for dimension in resolved.dimensions
        ):
            warnings += (
                (
                    f"time_grain {request.time_grain.value!r} has no date-role dimension "
                    "in the request to apply to; ignored"
                ),
            )

        limit, limit_warnings = self._effective_limit(request)
        warnings += limit_warnings
        dimensions_by_request = dict(zip(request.dimensions, resolved.dimensions, strict=True))
        mf_request = MetricFlowQueryRequest.create(
            metric_names=names.to_mf_metrics(request.metrics),
            group_by_names=names.to_mf_group_by(resolved.dimensions, entity=entity),
            where_constraints=list(
                filters.to_where(
                    request.filters,
                    resolved.filter_dimensions,
                    mart=resolved.mart,
                    entity=entity,
                    policy=policy,
                    policy_dimension=resolved.policy_dimension,
                    binds=binds,
                )
            )
            or None,
            order_by_names=names.to_mf_order(
                request.order_by,
                entity=entity,
                metrics=request.metrics,
                dimensions=dimensions_by_request,
            )
            or None,
            limit=limit,
            # metricflow 0.212 replaced the boolean
            # `order_output_columns_by_input_order=True` with this enum. The
            # successor value is `INPUT_ORDER`; the parameter's own default is
            # `LEGACY_TYPE_GROUPED`, which orders columns within each spec group
            # "in an arbitrary order that depends on how MF generates the SQL"
            # — so dropping the argument rather than porting it would trade a
            # deterministic column order for an engine-internal one, and S-0020
            # forbids that (`sql` is fingerprinted, and `columns` is a contract).
            output_column_order_mode=OutputColumnOrderMode.INPUT_ORDER,
        )
        lookup = self._hydrator.get(ir)
        engine = MetricFlowEngine(
            semantic_manifest_lookup=lookup,
            sql_client=sql_client_for_dialect(dialect),
        )

        try:
            result = engine.explain(mf_request)
        except MetricFlowException as error:
            raise translate_mf_error(error) from error

        sql = result.sql_statement.sql
        metrics_by_name = {metric.name: metric for metric in ir.metrics}
        explanation = explain.build(
            result,
            resolved,
            ir,
            request,
            naming=self._naming,
            policy_applied=policy is not None,
        )
        single = semantic_plan.build(
            resolved,
            request,
            metrics_by_name,
            filters=explain.shared_predicates(explanation, resolved, policy=policy),
        )

        columns = names.columns_from(
            result.query_spec, mart=resolved.mart, metrics_by_name=metrics_by_name
        )
        sql = _zeroed(sql, dialect=dialect, aliases=_counted(columns, metrics_by_name))
        sql, params = _spelled(sql, binds, paramstyle)
        return QueryPlan(
            sql=sql,
            columns=columns,
            mart=resolved.mart.name,
            warnings=warnings,
            explanation=explanation,
            fingerprint=_fingerprint(sql, params),
            params=params,
            shape=_shape(sql),
            # Built from the same `Coverage` and the same renderers the
            # explanation reads, so the two are one account of the request
            # rather than two (S-0005 (§7)) — over every predicate the query
            # applies, not only the ones the explanation lists as `filters`.
            semantic=guaranteed(
                (plan for plan in (single,) if plan is not None),
                expected="a semantic plan for every request this planner answers",
                by=(
                    "`coverage.resolve_request`, which refuses a measure no mart carries, "
                    "and the additivity guardrail, which refuses a non-additive metric with "
                    "no decomposition — the only two states `_measures_are_embedded` rejects"
                ),
            ),
        )


# ....................... #


def _counted(
    columns: Sequence[ColumnDescriptor], metrics_by_name: dict[str, MetricIR]
) -> tuple[str, ...]:
    """The output aliases of the projected ``count`` and ``count_distinct``
    metrics, cumulative ones included: the columns :func:`_zeroed` answers 0
    for (S-0101/D-1). A measure column always names a metric of the IR, so a
    missing one is a planner bug and raises rather than going unzeroed.

    A metric computed over others (``COMPUTED``: a ratio, or a non-additive
    metric's ``derived:`` block) emits no measure, so its ``agg:`` aggregates nothing, and an
    ``agg: count`` written on one anyway must not turn its NULL into 0."""

    return tuple(
        column.sql_alias
        for column in columns
        if column.role == "measure"
        and metrics_by_name[column.name].additivity not in COMPUTED
        and metrics_by_name[column.name].agg in _COUNTED
    )


# ....................... #


def _zeroed(sql: str, *, dialect: str, aliases: Sequence[str]) -> str:
    """``sql`` with each item of its outermost SELECT named in ``aliases``
    wrapped as ``COALESCE(<item>, 0) AS <alias>``, and every other character
    as it was (S-0101/D-3).

    The outermost SELECT is the first ``SELECT`` at parenthesis depth 0: a
    CTE body and a subquery are both inside parentheses. Its items run to the
    depth-0 ``FROM``, split at depth-0 commas, and an item's name is the token
    after ``AS``, or a bare column's own name. Tokenized as :meth:`filters.Binds.spelled`
    reads the same text, so a comment or a quoted string never reads as SQL.

    An alias the outermost SELECT does not project means the columns and the
    statement disagree, which is a planner bug, so it raises rather than
    return a statement that answers NULL after all.
    """

    if not aliases:
        return sql

    tokens = Dialect.get_or_raise(dialect).tokenize(sql)
    depth = 0
    begin: int | None = None
    items: list[tuple[int, int]] = []

    for index, token in enumerate(tokens):
        if token.token_type is TokenType.L_PAREN:
            depth += 1
        elif token.token_type is TokenType.R_PAREN:
            depth -= 1
        elif (depth == 0 and begin is None and token.token_type is TokenType.SELECT) or (
            begin == index and token.token_type is TokenType.DISTINCT
        ):
            begin = index + 1
        elif depth == 0 and begin is not None and token.token_type is TokenType.COMMA:
            items.append((begin, index))
            begin = index + 1
        elif depth == 0 and begin is not None and token.token_type is TokenType.FROM:
            items.append((begin, index))
            break

    pieces: list[str] = []
    cursor = 0
    found: set[str] = set()

    for first, end in items:
        name = tokens[end - 1]
        aliased = end - first >= 3 and tokens[end - 2].token_type is TokenType.ALIAS
        bare = all(
            token.token_type in {TokenType.VAR, TokenType.IDENTIFIER, TokenType.DOT}
            for token in tokens[first:end]
        )
        if name.text not in aliases or not (aliased or bare):
            continue

        last = tokens[end - 3] if aliased else name
        pieces += [
            sql[cursor : tokens[first].start],
            f"COALESCE({sql[tokens[first].start : last.end + 1]}, 0) AS ",
            sql[name.start : name.end + 1],
        ]
        cursor = name.end + 1
        found.add(name.text)

    if missing := [alias for alias in aliases if alias not in found]:
        msg = (
            f"the statement's outermost SELECT projects no column {missing[0]!r}, which the "
            "plan's columns name as a count to answer 0 over no rows (S-0101/D-3)"
        )
        raise PlannerError(msg)

    return "".join([*pieces, sql[cursor:]])


# ....................... #


def _spelled(
    sql: str, binds: filters.Binds | None, paramstyle: str | None
) -> tuple[str, tuple[tuple[str, Scalar], ...]]:
    """The rendered SQL with its bind markers spelled in ``paramstyle``, and
    the params in placeholder order; inline, the SQL as it is (S-0097/D-5)."""

    if binds is None or paramstyle is None:
        return sql, ()
    return binds.spelled(sql, paramstyle)


# ....................... #


def _shape(sql: str) -> str:
    """``sha256(sql)``: under binds, one value for every request of one shape,
    the key a prepared statement or a plan cache wants (S-0097/D-6)."""

    return hashlib.sha256(sql.encode("utf-8")).hexdigest()


# ....................... #


def _fingerprint(sql: str, params: tuple[tuple[str, Scalar], ...]) -> str:
    """The query's identity, values included, as the planner how-to documents a
    result cache keying on it (S-0097/D-6): ``sha256(sql)`` inline, as before,
    and over the text and the params under binds, so two filters' rows never
    share a key. Each placeholder compares one dimension, whose values
    :func:`filters._typed` gives one type, so a value's text is its identity."""

    if not params:
        return _shape(sql)

    encoded = json.dumps(params, default=str, separators=(",", ":"))
    return hashlib.sha256(f"{sql}\x00{encoded}".encode()).hexdigest()
