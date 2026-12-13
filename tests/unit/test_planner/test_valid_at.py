"""Point-in-time requests at plan time (S-0100): what ``valid_at`` changes,
what it refuses, and that a request without it is untouched.

The values are proved by ``tests/execution/test_planner_valid_at.py`` on
DuckDB; this module pins the planner's decisions, which need no warehouse.
"""

from __future__ import annotations

import datetime

import pytest

from bloomery import MetricRequest
from bloomery.compile import Target
from bloomery.errors import InvalidRequest, UnreachableAtGrain
from bloomery.naming import DefaultNaming
from bloomery.planner import coverage, instant
from bloomery.planner.request import AnyOf, Op, Predicate
from bloomery.semantic import ReadVersions
from support.planning import fixture_ir, make_planner, variant_ir

FIXTURE = "scd2_as_of"
AT = datetime.date(2024, 6, 1)

_METRICS = (
    '    expr: "amount"\n',
    """    expr: "amount"
  order_count:
    grain: order
    additivity: additive
    agg: count
    expr: "order_id"
  aov:
    grain: order
    additivity: ratio
    ratio: {numerator: revenue, denominator: order_count}
  buyers:
    grain: order
    additivity: distinct_count
    agg: count_distinct
    expr: "customer_id"
  enterprise_revenue:
    grain: order
    additivity: additive
    agg: sum
    expr: "amount"
    filter:
      - {dimension: customer_segment, op: eq, values: [enterprise]}
""",
)
_MEASURES = ("measures: [revenue]", "measures: [revenue, order_count, buyers, enterprise_revenue]")


def _plan(
    request: MetricRequest,
    *,
    ir: object = None,
    built_by: Target | None = Target.SQLMESH,
    paramstyle: str | None = None,
):  # type: ignore[no-untyped-def]
    return make_planner(built_by=built_by).plan(
        ir if ir is not None else fixture_ir(FIXTURE),  # type: ignore[arg-type]
        request,
        dialect="duckdb",
        paramstyle=paramstyle,
    )


def _by_segment(**fields: object) -> MetricRequest:
    return MetricRequest(  # type: ignore[arg-type]
        **{"metrics": ("revenue",), "dimensions": ("customer_segment",), **fields}
    )


# ....................... #


def test_a_request_without_valid_at_is_planned_as_before() -> None:
    """S-0100/D-2, read from the outside: the field's default changes nothing
    the plan reports."""

    before = _plan(_by_segment(), built_by=None)
    after = _plan(_by_segment(valid_at=None))

    assert (after.sql, after.fingerprint, after.warnings, after.semantic) == (
        before.sql,
        before.fingerprint,
        before.warnings,
        before.semantic,
    )
    assert after.explanation.valid_at is None


def test_an_instant_reading_no_historical_dimension_is_ignored_and_said_so() -> None:
    plain = _plan(MetricRequest(metrics=("revenue",), dimensions=("customer_id",)))
    at = _plan(MetricRequest(metrics=("revenue",), dimensions=("customer_id",), valid_at=AT))

    assert (at.sql, at.params, at.fingerprint) == (plain.sql, plain.params, plain.fingerprint)
    assert at.warnings == (
        "valid_at 2024-06-01T00:00:00 reads no scd: type2 dimension in this request; ignored",
    )


def test_the_instant_reads_versions_from_the_relation_the_target_built() -> None:
    sqlmesh = _plan(_by_segment(valid_at=AT)).sql
    dbt = _plan(_by_segment(valid_at=AT), built_by=Target.DBT).sql

    assert "FROM silver.customer AS customer_" in sqlmesh
    assert "FROM silver.customer_snapshot AS customer_" in dbt


def test_an_instant_needs_to_know_which_target_built_the_warehouse() -> None:
    with pytest.raises(InvalidRequest, match="built_by"):
        _plan(_by_segment(valid_at=AT), built_by=None)


def test_a_target_that_builds_no_silver_layer_is_refused_as_built_by() -> None:
    with pytest.raises(InvalidRequest, match="builds no silver layer"):
        make_planner(built_by=Target.CUBE)


def test_the_plan_states_the_version_lookup_with_its_proof() -> None:
    plan = _plan(_by_segment(valid_at=AT))
    reads = [node for node in plan.semantic.nodes if isinstance(node, ReadVersions)]

    assert [(node.entity, node.keys, node.attributes) for node in reads] == [
        ("customer", ("customer_id",), ("customer_segment",))
    ]
    assert reads[0].proof is not None
    assert reads[0].proof.rule == "R022"
    assert reads[0].proof.closed
    assert plan.explanation.valid_at == datetime.datetime(2024, 6, 1)
    assert plan.explanation.render().endswith("  valid at: 2024-06-01T00:00:00")


def test_a_bound_instant_shares_a_shape_and_not_a_fingerprint() -> None:
    """S-0100/D-11: under a paramstyle the instant is a parameter."""

    june = _plan(_by_segment(valid_at=AT), paramstyle="qmark")
    march = _plan(_by_segment(valid_at=datetime.date(2023, 3, 1)), paramstyle="qmark")

    assert june.shape == march.shape
    assert june.fingerprint != march.fingerprint
    assert datetime.datetime(2024, 6, 1) in [value for _name, value in june.params]


def test_a_ratio_is_recomputed_from_operands_rolled_up_across_keys() -> None:
    sql = _plan(
        _by_segment(metrics=("aov",), valid_at=AT), ir=variant_ir(FIXTURE, metrics=_METRICS, marts=_MEASURES)
    ).sql

    assert "SUM(branch.revenue) / NULLIF(SUM(branch.order_count), 0) AS aov" in sql


@pytest.mark.parametrize(
    ("request_", "match"),
    [
        (
            _by_segment(metrics=("buyers",), valid_at=AT),
            r"metric 'buyers' is distinct_count, so it is not re-summed",
        ),
        (
            _by_segment(metrics=("enterprise_revenue",), valid_at=AT),
            r"metric 'enterprise_revenue' reads 'customer_segment'",
        ),
        (
            MetricRequest(
                metrics=("revenue",),
                filters=(
                    AnyOf(
                        (
                            Predicate("customer_segment", Op.EQ, ("smb",)),
                            Predicate("customer_id", Op.EQ, ("c1",)),
                        )
                    ),
                ),
                valid_at=AT,
            ),
            r"an any_of filter mixes \['customer_segment'\], read at valid_at",
        ),
    ],
    ids=["distinct-count", "metric-filter", "mixed-any-of"],
)
def test_what_an_instant_cannot_answer_is_refused(request_: MetricRequest, match: str) -> None:
    with pytest.raises(UnreachableAtGrain, match=match):
        _plan(request_, ir=variant_ir(FIXTURE, metrics=_METRICS, marts=_MEASURES))


def test_a_date_role_on_a_historical_hop_is_refused() -> None:
    ir = variant_ir(
        FIXTURE,
        mapping_customers=(
            "transform: [{parse_ts: ISO8601}]}",
            "transform: [{parse_ts: ISO8601}, {to_utc: UTC}]}",
        ),
        marts=(
            "      - {date: order_date, role: ordered}\n",
            "      - {date: order_date, role: ordered}\n"
            "      - {date: customer_signed_up_at, role: signed}\n",
        ),
    )

    with pytest.raises(UnreachableAtGrain, match="buckets a date read through an scd: type2 hop"):
        _plan(
            MetricRequest(
                metrics=("revenue",),
                dimensions=("signed_month", "customer_segment"),
                valid_at=AT,
            ),
            ir=ir,
        )


def test_a_request_served_by_two_marts_is_refused() -> None:
    """Asked of the decision rather than of ``plan``: the plain composed plan
    over two marts flattening one historical entity fails inside MetricFlow
    before the instant is considered, so its refusal is only reachable here."""
    ir = variant_ir(
        FIXTURE,
        metrics=_METRICS,
        marts=(
            "    measures: [revenue]\n",
            "    measures: [revenue]\n"
            "  orders_counted:\n"
            "    grain: order\n"
            "    base: order\n"
            "    flatten:\n"
            "      - {via: order_of_customer, prefix: customer_, as_of: order_date}\n"
            "      - {date: order_date, role: placed}\n"
            "    measures: [order_count]\n",
        ),
    )

    request = _by_segment(metrics=("revenue", "order_count"))
    branches = coverage.resolve_branches(ir, request, naming=DefaultNaming())

    assert len(branches) == 2
    with pytest.raises(UnreachableAtGrain, match="is answered from one mart"):
        instant.admitted(ir, request, branches, at="2024-06-01T00:00:00")


def test_a_mart_over_a_historical_base_is_refused() -> None:
    ir = variant_ir(
        FIXTURE,
        mapping_customers=(
            "transform: [{parse_ts: ISO8601}]}",
            "transform: [{parse_ts: ISO8601}, {to_utc: UTC}]}",
        ),
        metrics=(
            _METRICS[0],
            _METRICS[0]
            + "  customer_rows:\n"
            "    grain: customer\n"
            "    additivity: additive\n"
            "    agg: count\n"
            '    expr: "customer_id"\n',
        ),
        marts=(
            "    measures: [revenue]\n",
            "    measures: [revenue]\n"
            "  customers:\n"
            "    grain: customer\n"
            "    base: customer\n"
            "    reading: current\n"
            "    flatten:\n"
            "      - {date: signed_up_at, role: signed}\n"
            "    measures: [customer_rows]\n",
        ),
    )

    with pytest.raises(UnreachableAtGrain, match="its base entity 'customer' is scd: type2"):
        _plan(
            MetricRequest(metrics=("customer_rows",), dimensions=("segment",), valid_at=AT), ir=ir
        )


@pytest.mark.parametrize(
    ("given", "stored"),
    [
        (datetime.date(2024, 6, 1), datetime.datetime(2024, 6, 1)),
        (datetime.datetime(2024, 6, 1, 9, 30), datetime.datetime(2024, 6, 1, 9, 30)),
        (
            datetime.datetime(2024, 6, 1, 2, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=2))),
            datetime.datetime(2024, 6, 1, 0, 0),
        ),
    ],
    ids=["date-is-midnight", "naive-is-utc", "zoned-is-its-utc-wall-clock"],
)
def test_valid_at_is_stored_as_a_naive_utc_wall_clock(
    given: datetime.date, stored: datetime.datetime
) -> None:
    assert MetricRequest(metrics=("revenue",), valid_at=given).valid_at == stored


@pytest.mark.parametrize("given", ["2024-06-01", True, 20240601])
def test_valid_at_that_is_not_a_date_is_refused(given: object) -> None:
    with pytest.raises(InvalidRequest, match="bloomery reads no clock"):
        MetricRequest(metrics=("revenue",), valid_at=given)  # type: ignore[arg-type]


_SIGNED = dict(
    mapping_customers=(
        "transform: [{parse_ts: ISO8601}]}",
        "transform: [{parse_ts: ISO8601}, {to_utc: UTC}]}",
    ),
    marts=(
        "      - {date: order_date, role: ordered}\n",
        "      - {date: order_date, role: ordered}\n"
        "      - {date: customer_signed_up_at, role: signed}\n",
    ),
)


@pytest.mark.parametrize("dimensions", [("customer_segment",), ()], ids=["grouped", "ungrouped"])
def test_a_filter_on_a_date_bucketed_through_the_hop_is_refused_not_ignored(
    dimensions: tuple[str, ...],
) -> None:
    """A bucket of the hop's date is read through the hop, so filtering on it
    reads history: the request is refused, never answered at the mart's
    reading nor waved through as reading no type2 dimension."""

    with pytest.raises(UnreachableAtGrain, match="'signed_month' buckets a date"):
        _plan(
            MetricRequest(
                metrics=("revenue",),
                dimensions=dimensions,
                filters=(Predicate("signed_month", Op.GTE, (datetime.date(2023, 1, 1),)),),
                valid_at=AT,
            ),
            ir=variant_ir(FIXTURE, **_SIGNED),
        )


@pytest.mark.parametrize(
    "request_",
    [
        MetricRequest(
            metrics=("buyers",),
            filters=(
                AnyOf(
                    (
                        Predicate("customer_segment", Op.EQ, ("smb",)),
                        Predicate("customer_id", Op.EQ, ("c1",)),
                    )
                ),
            ),
            valid_at=AT,
        ),
        _by_segment(metrics=("buyers", "enterprise_revenue"), valid_at=AT),
    ],
    ids=["before-mixed-any-of", "before-metric-filter"],
)
def test_the_metric_refusal_wins_as_the_spec_orders_them(request_: MetricRequest) -> None:
    """S-0100 §5.4: the refusals are checked in the listed order and the
    first wins; a metric the rollup cannot carry is second, after the type."""

    with pytest.raises(UnreachableAtGrain, match="metric 'buyers' is distinct_count"):
        _plan(request_, ir=variant_ir(FIXTURE, metrics=_METRICS, marts=_MEASURES))


def test_a_metric_sharing_a_dimensions_name_reads_neither_for_the_other() -> None:
    """The dimension keeps the plain plan's entity-qualified alias, so a
    metric named like it projects beside it rather than over it."""

    ir = variant_ir(
        FIXTURE,
        metrics=(
            '    expr: "amount"\n',
            '    expr: "amount"\n'
            "  amount:\n"
            "    grain: order\n"
            "    additivity: additive\n"
            "    agg: count\n"
            '    expr: "order_id"\n',
        ),
        marts=("measures: [revenue]", "measures: [revenue, amount]"),
    )
    plain = _plan(MetricRequest(metrics=("amount",), dimensions=("amount", "customer_segment")), ir=ir)
    plan = _plan(
        MetricRequest(metrics=("amount",), dimensions=("amount", "customer_segment"), valid_at=AT),
        ir=ir,
    )

    assert plan.columns == plain.columns
    assert len({column.sql_alias for column in plan.columns}) == 3
    assert "branch.order__amount AS order__amount" in plan.sql
    # The metric is a count, so it answers 0 over no rows (S-0101/D-1); the
    # dimension of the same name is not one, and stays as it was.
    assert "COALESCE(SUM(branch.amount), 0) AS amount" in plan.sql


@pytest.mark.parametrize(
    "edge",
    [
        datetime.datetime(1, 1, 1, tzinfo=datetime.timezone(datetime.timedelta(hours=1))),
        datetime.datetime(9999, 12, 31, 23, tzinfo=datetime.timezone(datetime.timedelta(hours=-2))),
    ],
    ids=["before-year-one", "after-year-9999"],
)
def test_an_instant_outside_the_utc_range_is_refused_not_raised(edge: datetime.datetime) -> None:
    with pytest.raises(InvalidRequest, match="outside the range a datetime holds"):
        MetricRequest(metrics=("revenue",), valid_at=edge)
