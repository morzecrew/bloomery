"""Point-in-time planner requests (S-0100): ``valid_at`` reads every
``scd: type2`` dimension a request groups or filters by at one instant.

A mart reads each historical hop one way, fixed when it was built: as of the
fact's own date, or current. Asking for the version valid at some other
instant is not a question its columns can answer, so the planner asks
MetricFlow for the measures aggregated to the hop's from-side key, reads the
versions valid at the instant from the entity's own history relation, and
re-aggregates over the two joined (S-0100/D-3).

**No fact row is joined unaggregated** (S-0100/D-4). The branch is unique at
the key by its own aggregate, and the history holds one version per key at the
instant, so the left join meets each branch row at most once and keeps the
rows no version matches. That is R022, and it rests on the same premise the
mart's own as-of join rests on: a key's versions do not overlap (S-0100/D-14).

This module decides what the instant re-reads, refuses what it cannot answer,
and writes the statement around the branch. MetricFlow renders the branch, as
it renders every branch, and the planner orchestrates the two.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, cast

from sqlglot import exp

from bloomery.compile import Target
from bloomery.emit.lower.predicates import as_of_conditions
from bloomery.errors import PlannerError, UnreachableAtGrain
from bloomery.ir import VALID_FROM, VALID_TO, Additivity, Layer, SCDKind
from bloomery.ir.nodes import with_imported
from bloomery.naming import qualified
from bloomery.planner import coverage
from bloomery.planner.compose import _ordering
from bloomery.planner.request import AnyOf
from bloomery.semantic import AsOfState, qualify_as_of

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator, Sequence
    from datetime import datetime

    from sqlglot.expressions.core import Expression

    from bloomery.dialects import DialectPort
    from bloomery.ir import MartIR, MartJoinIR, ProjectIR
    from bloomery.naming import NamingPolicy
    from bloomery.planner.names import ResolvedDimension
    from bloomery.planner.request import MetricRequest

# ----------------------- #

#: The branch MetricFlow rendered, as the statement names it.
BRANCH: Final = "branch"

_VERSIONS: Final = "versions_{index}"

#: How each re-aggregable aggregation rolls up over the branch's rows: a count
#: totals under ``SUM``, and the rest under themselves. The keys are the
#: additivity guardrail's allowlist, so an ``additive`` measure has one.
_ROLLUP: Final[dict[str, type[exp.AggFunc]]] = {
    "count": exp.Sum,
    "max": exp.Max,
    "min": exp.Min,
    "sum": exp.Sum,
}

_FIX: Final = (
    "Fix: request it without valid_at, or group it only by dimensions that cross no "
    "scd: type2 entity"
)


@dataclass(frozen=True, slots=True)
class Root:
    """One ``scd: type2`` hop whose from side the instant leaves alone, and
    every hop reached through it, each after the hop that produces its from
    side (S-0100/D-3).

    The branch groups by the root's from-side columns; the versions are read
    from the root's history at the instant, and each later hop is joined to
    them as the mart joins it, at the instant too where it is ``type2``.
    """

    joins: tuple[MartJoinIR, ...]
    #: Entry *i* says whether ``joins[i]``'s entity is ``scd: type2``.
    historical: tuple[bool, ...]

    @property
    def keys(self) -> tuple[tuple[str, str], ...]:
        """``(mart column, entity column)`` pairs the root is joined on."""

        return self.joins[0].on


@dataclass(frozen=True, slots=True)
class Reading:
    """What ``valid_at`` re-reads on one mart."""

    roots: tuple[Root, ...]
    #: Each mart column an affected hop produces, as ``(root index, join
    #: prefix, entity column)``. A requested dimension is read at the instant
    #: exactly when it is a key here.
    columns: dict[str, tuple[int, str, str]]
    #: Every affected hop's prefix, which a date bucket names as its ``via``.
    prefixes: tuple[str, ...]
    #: Each mart column that buckets a date of an affected hop: a period of
    #: the fact read through the hop, which the instant cannot re-read.
    buckets: tuple[str, ...]
    #: Whether the mart's base is itself ``scd: type2``.
    base_historical: bool

    def reads(self, resolved: ResolvedDimension) -> bool:
        return resolved.name in self.columns

    def column(self, name: str) -> exp.Column:
        """A re-read mart column, as the statement reads it from its versions."""

        return exp.column(name, table=_VERSIONS.format(index=self.columns[name][0]))


# ....................... #


def reading(ir: ProjectIR, mart: MartIR) -> Reading:
    """The hops of ``mart`` the instant re-reads: every ``type2`` hop, and
    every hop whose from side one of those produces."""

    entities = {entity.name: entity for entity in with_imported(ir).entities}
    joins = {join.prefix: join for join in mart.joins}
    producer = {
        f"{join.prefix}{column.name}": join.prefix
        for join in mart.joins
        for column in entities[join.entity].columns
    }
    sources = {
        join.prefix: tuple(
            dict.fromkeys(producer[column] for column, _ in join.on if column in producer)
        )
        for join in mart.joins
    }

    def historical(prefix: str) -> bool:
        # The classification the mart's own guard uses, asked at an instant:
        # a type2 hop reads one version per key there, whatever its anchor
        # (S-0100/D-9).
        join = joins[prefix]
        state = qualify_as_of(
            reading=entities[mart.base],
            target=entities[join.entity],
            as_of=join.as_of,
            current=join.reading == "current",
            instant=True,
        )
        return state is AsOfState.INSTANT

    affected: list[str] = []

    # A fixpoint, bounded by the joins: each pass adds a hop or ends it.
    for _ in mart.joins:
        grown = [
            prefix
            for prefix in joins
            if prefix not in affected
            and (historical(prefix) or any(source in affected for source in sources[prefix]))
        ]
        if not grown:
            break
        affected += grown

    roots: list[Root] = []

    for prefix in affected:
        if any(source in affected for source in sources[prefix]):
            continue

        tree = [prefix]

        for _ in mart.joins:
            grown = [
                later
                for later in affected
                if later not in tree
                and sources[later]
                and all(source in tree for source in sources[later])
            ]
            if not grown:
                break
            tree += grown

        roots.append(
            Root(
                joins=tuple(joins[member] for member in tree),
                historical=tuple(historical(member) for member in tree),
            )
        )

    return Reading(
        roots=tuple(roots),
        columns={
            f"{join.prefix}{column.name}": (index, join.prefix, column.name)
            for index, root in enumerate(roots)
            for join in root.joins
            for column in entities[join.entity].columns
        },
        prefixes=tuple(affected),
        buckets=tuple(column.name for column in mart.columns if column.via in affected),
        base_historical=entities[mart.base].scd is SCDKind.TYPE2,
    )


# ....................... #


def _components(ir: ProjectIR, name: str) -> tuple[str, ...]:
    projection = coverage._projected(ir, name)
    return projection.components if projection is not None else (name,)


# ....................... #


def _metric_reads(ir: ProjectIR, names: Sequence[str]) -> Iterator[tuple[str, str]]:
    """``(metric, mart column)`` for each column a requested metric's own
    ``filter:`` or expression reads, its components' included."""

    metrics = {metric.name: metric for metric in ir.metrics}
    read = dict.fromkeys(member for name in names for member in (name, *_components(ir, name)))

    for name in read:
        metric = metrics.get(name)

        if metric is None:
            continue

        for clause in metric.filter:
            yield name, clause.dimension
            if clause.column is not None:
                yield name, clause.column

        if metric.expr is not None:
            for column in metric.expr.ast().find_all(exp.Column):
                yield name, column.name


# ....................... #


def admitted(
    ir: ProjectIR, request: MetricRequest, branches: Sequence[coverage.Coverage], *, at: str
) -> Reading | None:
    """The reading ``request`` takes at its instant, or ``None`` where it reads
    no ``type2`` dimension and is answered as it is without one (S-0100/D-12).

    A request reads one when a requested dimension, a filter or a requested
    metric's own restriction or expression names a column of a ``type2`` hop
    or a date bucketed through one, or when its mart's base is ``type2``.
    What the instant cannot answer is refused in S-0100 §5.4's order, the
    first winning: a metric not re-summed across keys, a metric reading a
    hop's column, a date role on a hop, a historical base, several marts, and
    an ``any_of`` mixing the two readings.
    """

    readings = [reading(ir, resolved.mart) for resolved in branches]
    reads = list(_metric_reads(ir, request.metrics))

    def historical(read: Reading, name: str) -> bool:
        return name in read.columns or name in read.buckets

    touched = [
        read.base_historical
        or any(historical(read, dimension.name) for dimension in resolved.dimensions)
        or any(
            historical(read, dimension.name)
            for resolutions in resolved.filter_dimensions
            for dimension in resolutions
        )
        or any(historical(read, column) for _metric, column in reads)
        for resolved, read in zip(branches, readings, strict=True)
    ]

    if not any(touched):
        return None

    metrics = {metric.name: metric for metric in ir.metrics}

    for name in request.metrics:
        projection = coverage._projected(ir, name)
        reason = None

        if projection is None:
            own = metrics.get(name)
            reason = (
                "cumulative"
                if own is None or own.cumulative is not None
                else "computed from a time-offset input"
                if own.derived is not None
                else own.additivity.value
            )
        else:
            for component in projection.components:
                found = metrics.get(component)
                if found is None or found.cumulative is not None:
                    reason = f"computed from {component!r}, which is cumulative"
                elif found.additivity is not Additivity.ADDITIVE:
                    reason = f"computed from {component!r}, which is {found.additivity.value}"

        if reason is not None:
            msg = (
                f"metric {name!r} is {reason}, so it is not re-summed across the keys "
                f"valid_at {at} regroups (S-0100/D-6). {_FIX}"
            )
            raise UnreachableAtGrain(msg)

    for reader, read_column in reads:
        if any(historical(read, read_column) for read in readings):
            msg = (
                f"metric {reader!r} reads {read_column!r}, a column of an scd: type2 hop, in its "
                "own filter or expression, which the mart evaluates at its own reading and "
                f"valid_at {at} would not reach (S-0100/D-7). {_FIX}"
            )
            raise UnreachableAtGrain(msg)

    for resolved, read in zip(branches, readings, strict=True):
        named = (
            *resolved.dimensions,
            *(dimension for resolutions in resolved.filter_dimensions for dimension in resolutions),
        )
        for dimension in named:
            if dimension.name in read.buckets:
                msg = (
                    f"dimension {dimension.name!r} buckets a date read through an scd: type2 hop, "
                    f"and a bucket is a period of the fact, not an attribute read at valid_at "
                    f"{at} (S-0100/D-7). Fix: request it without valid_at, or bucket a date of "
                    "the base"
                )
                raise UnreachableAtGrain(msg)

    for resolved, read in zip(branches, readings, strict=True):
        if read.base_historical:
            msg = (
                f"valid_at {at} cannot be answered from mart {resolved.mart.name!r}: its base "
                f"entity {resolved.mart.base!r} is scd: type2, so its rows are versions and the "
                "instant would choose among the facts themselves rather than among the "
                f"dimensions they are grouped by (S-0100/D-7). {_FIX}"
            )
            raise UnreachableAtGrain(msg)

    if len(branches) > 1:
        msg = (
            f"valid_at {at} is answered from one mart, and this request is served by "
            f"{sorted(resolved.mart.name for resolved in branches)} (S-0100/D-7). Fix: "
            "request the metrics of each mart separately, or without valid_at"
        )
        raise UnreachableAtGrain(msg)

    resolved, read = branches[0], readings[0]

    for clause, resolutions in zip(request.filters, resolved.filter_dimensions, strict=True):
        flags = [read.reads(dimension) for dimension in resolutions]

        if isinstance(clause, AnyOf) and any(flags) and not all(flags):
            msg = (
                f"an any_of filter mixes {sorted(d.name for d in resolutions if read.reads(d))}, "
                f"read at valid_at {at}, with "
                f"{sorted(d.name for d in resolutions if not read.reads(d))}, read from the mart; "
                "the two are applied on different sides of the version lookup (S-0100/D-7). "
                "Fix: split it into filters on one side each, or request it without valid_at"
            )
            raise UnreachableAtGrain(msg)

    return read


# ....................... #


def branch_request(
    ir: ProjectIR, request: MetricRequest, resolved: coverage.Coverage, read: Reading
) -> MetricRequest:
    """The request MetricFlow answers beneath the instant: the components of
    every requested metric, grouped by the dimensions the instant leaves alone
    and by each root's from-side key, restricted by the filters it leaves
    alone. No ``order_by`` or ``limit``, which belong to the statement around
    it, and no ``valid_at`` (S-0100/D-3)."""

    kept = tuple(
        spelling
        for spelling, dimension in zip(request.dimensions, resolved.dimensions, strict=True)
        if not read.reads(dimension)
    )
    keys = tuple(column for root in read.roots for column, _ in root.keys)

    return dataclasses.replace(
        request,
        metrics=tuple(
            dict.fromkeys(
                component for name in request.metrics for component in _components(ir, name)
            )
        ),
        dimensions=tuple(dict.fromkeys((*kept, *keys))),
        filters=tuple(
            clause
            for clause, resolutions in zip(request.filters, resolved.filter_dimensions, strict=True)
            if not any(read.reads(dimension) for dimension in resolutions)
        ),
        order_by=(),
        limit=None,
        valid_at=None,
    )


# ....................... #


def at_expression(at: datetime, marker: Callable[[datetime], str] | None) -> Expression:
    """The instant as SQL: a bound parameter's marker, or a timestamp literal
    built as a node and rendered by the dialect (S-0100/D-11)."""

    if marker is not None:
        return exp.var(marker(at))

    # `timestamp(6)`, not `timestamp`: Trino's bare `timestamp` is
    # millisecond precision, so a cast to it rounds 23:59:59.999999 up to the
    # next day and reads the version that starts there. Six digits is what a
    # Python datetime carries, and all three planner dialects accept it.
    return exp.cast(exp.Literal.string(at.isoformat(sep=" ")), exp.DataType.build("timestamp(6)"))


# ....................... #


def _history(
    naming: NamingPolicy, name: str, built_by: Target, alias: str, *, historical: bool
) -> exp.Table:
    """The relation an entity's rows live in, as ``built_by`` built it
    (S-0100/D-5): SQLMesh at the silver name, and dbt there too except for a
    ``type2`` entity, whose rows live in its snapshot."""

    relation = qualified(naming, name, Layer.SILVER)

    if built_by is Target.DBT and historical:
        relation = relation._replace(relation=f"{name}_snapshot")

    return relation.table(alias=alias)


# ....................... #


def _and(conditions: Sequence[Expression]) -> Expression:
    """The conjunction, with each operand parenthesized where it binds looser
    than ``AND``: ``as_of_conditions``' open end is an ``OR``, and a bare
    ``exp.And`` around it renders ``a AND b IS NULL OR c``."""

    return cast("Expression", exp.and_(*conditions))


# ....................... #


def _versions(
    root: Root,
    columns: Sequence[str],
    read: Reading,
    *,
    at: Expression,
    naming: NamingPolicy,
    built_by: Target,
) -> exp.Select:
    """One root's versions at the instant: its key, and every re-read mart
    column the statement selects, filters or groups by."""

    def column(mart_column: str) -> exp.Column:
        _index, prefix, entity_column = read.columns[mart_column]
        return exp.column(entity_column, table=prefix)

    root_join = root.joins[0]
    select = exp.select(
        *(
            exp.Alias(
                this=exp.column(entity_column, table=root_join.prefix),
                alias=exp.to_identifier(mart_column),
            )
            for mart_column, entity_column in root.keys
        ),
        *(exp.Alias(this=column(name), alias=exp.to_identifier(name)) for name in columns),
    ).from_(
        _history(
            naming, root_join.entity, built_by, root_join.prefix, historical=root.historical[0]
        )
    )

    for join, historical in zip(root.joins[1:], root.historical[1:], strict=True):
        on: list[Expression] = [
            exp.EQ(
                this=column(mart_column), expression=exp.column(entity_column, table=join.prefix)
            )
            for mart_column, entity_column in join.on
        ]
        if historical:
            on += as_of_conditions(at, table=join.prefix, valid_from=VALID_FROM, valid_to=VALID_TO)
        select = select.join(
            _history(naming, join.entity, built_by, join.prefix, historical=historical),
            on=_and(on),
            join_type="left",
        )

    return select.where(
        _and(as_of_conditions(at, table=root_join.prefix, valid_from=VALID_FROM, valid_to=VALID_TO))
    )


# ....................... #


@dataclass(frozen=True, slots=True)
class Statement:
    """Everything the statement around the branch is written from."""

    branch_sql: str
    #: The branch's SQL alias for each branch-request dimension, by spelling.
    branch_dimensions: dict[str, str]
    #: The branch's SQL alias for each component, by name. Apart from the
    #: dimensions because a metric and a dimension may share a name.
    branch_measures: dict[str, str]
    #: Per requested dimension, in request order: its output name, and the
    #: re-read mart column it comes from or ``None`` where the branch has it.
    dimensions: tuple[tuple[str, str, str | None], ...]
    #: Per requested metric, in request order: its name and its projection.
    measures: tuple[tuple[str, coverage.Projected], ...]
    #: Each re-read filter clause, rendered against the versions.
    where: tuple[str, ...]
    #: The re-read mart columns those clauses name.
    filtered: tuple[str, ...]
    order_by: tuple[tuple[str, str], ...]
    limit: int | None


def statement(
    plan: Statement,
    read: Reading,
    ir: ProjectIR,
    *,
    at: Expression,
    naming: NamingPolicy,
    built_by: Target,
    dialect: DialectPort,
) -> str:
    """The statement: the branch and each root's versions as CTEs, the
    versions left-joined to the branch on the key, and every metric rolled up
    to the requested dimensions (S-0100/D-3, S-0100/D-4)."""

    metrics = {metric.name: metric for metric in ir.metrics}
    wanted: dict[int, list[str]] = {index: [] for index in range(len(read.roots))}

    for name in (
        *(column for _output, _spelling, column in plan.dimensions if column is not None),
        *plan.filtered,
    ):
        index = read.columns[name][0]
        if name not in wanted[index]:
            wanted[index].append(name)

    def rolled(component: str) -> Expression:
        agg = metrics[component].agg
        rollup = _ROLLUP.get(agg or "")

        if rollup is None:  # pragma: no cover — the additivity guardrail's allowlist
            msg = f"additive metric {component!r} aggregates by {agg!r}, which has no rollup"
            raise PlannerError(msg)

        # Typed to sqlglot's loose function base; every rollup is an expression.
        return cast(
            "Expression", rollup(this=exp.column(plan.branch_measures[component], table=BRANCH))
        )

    def measure(name: str, projection: coverage.Projected) -> Expression:
        if projection.expr is None:
            return rolled(name)

        lookup = dict(projection.inputs)

        def rebind(node: Expression) -> Expression:
            if isinstance(node, exp.Column) and not node.table and node.name in lookup:
                return rolled(lookup[node.name])
            return node

        return projection.expr.ast().transform(rebind)

    dimensions = [
        read.column(column)
        if column is not None
        else exp.column(plan.branch_dimensions[spelling], table=BRANCH)
        for _output, spelling, column in plan.dimensions
    ]
    selected = [
        *(
            exp.Alias(this=expression, alias=exp.to_identifier(output))
            for expression, (output, _spelling, _column) in zip(
                dimensions, plan.dimensions, strict=True
            )
        ),
        *(
            exp.Alias(this=measure(name, projection), alias=exp.to_identifier(name))
            for name, projection in plan.measures
        ),
    ]

    defined = [f"{BRANCH} AS (\n{plan.branch_sql}\n)"] + [
        f"{_VERSIONS.format(index=index)} AS (\n  "
        + dialect.render(
            _versions(root, wanted[index], read, at=at, naming=naming, built_by=built_by)
        )
        + "\n)"
        for index, root in enumerate(read.roots)
    ]
    joined = "".join(
        f"\nLEFT JOIN {_VERSIONS.format(index=index)}\n  ON "
        + dialect.render(
            _and(
                [
                    exp.EQ(
                        this=exp.column(plan.branch_dimensions[mart_column], table=BRANCH),
                        expression=exp.column(mart_column, table=_VERSIONS.format(index=index)),
                    )
                    for mart_column, _entity_column in root.keys
                ]
            )
        )
        for index, root in enumerate(read.roots)
    )

    tail = ""

    if plan.where:
        tail += "\nWHERE " + " AND ".join(plan.where)

    if dimensions:
        tail += "\nGROUP BY " + ", ".join(dialect.render(expression) for expression in dimensions)

    if plan.order_by:
        tail += "\nORDER BY " + ", ".join(
            _ordering(field, direction, dialect) for field, direction in plan.order_by
        )

    if plan.limit is not None:
        # The planner's own clamped int, as in the composed statement.
        tail += f"\nLIMIT {plan.limit}"

    return (
        f"WITH {', '.join(defined)}\nSELECT\n  "
        + ",\n  ".join(dialect.render(item) for item in selected)
        + f"\nFROM {BRANCH}{joined}{tail}"
    )
