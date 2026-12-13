"""`_zeroed`: the splice that makes a projected count answer 0 (S-0101/D-3).

It edits text rather than re-rendering it, so every character outside the
wrapped items is asserted unchanged, over hand-written statements in the shapes
the three planner paths produce and the ones a splice is easiest to get wrong
on. The last test plans real requests, so MetricFlow's own text — its CTEs, its
comments, its count lowering — reaches the splice as well.
"""

from __future__ import annotations

import dataclasses
import datetime

import pytest
import sqlglot
from sqlglot import exp
from support.planning import fixture_ir, make_planner, variant_ir

from bloomery import MetricRequest, OrderSpec, Target
from bloomery.errors import PlannerError
from bloomery.planner.metricflow_planner import _zeroed

#: The shape of MetricFlow's ungrouped count, as the plain path returns it.
UNGROUPED = (
    "-- Write to DataTable\n"
    "SELECT\n"
    "  SUM(CASE WHEN order_id IS NOT NULL THEN 1 ELSE 0 END) AS order_count\n"
    "FROM gold.mart_orders orders_src_10000"
)

#: The shape of MetricFlow's grouped form: leading commas, a subquery, and an
#: ORDER BY on the count.
GROUPED = (
    "SELECT\n"
    "  order__ordered_day__month\n"
    "  , SUM(__revenue) AS revenue\n"
    "  , SUM(__order_count) AS order_count\n"
    "FROM (\n"
    "  SELECT order_id AS __order_count, amount AS __revenue, d AS order__ordered_day__month\n"
    "  FROM gold.mart_orders\n"
    ") subq_3\n"
    "GROUP BY\n"
    "  order__ordered_day__month\n"
    "ORDER BY order_count DESC\n"
    "LIMIT 3"
)


def test_an_ungrouped_count_is_wrapped_and_nothing_else_moves() -> None:
    assert _zeroed(UNGROUPED, dialect="duckdb", aliases=("order_count",)) == UNGROUPED.replace(
        "SUM(CASE WHEN order_id IS NOT NULL THEN 1 ELSE 0 END) AS order_count",
        "COALESCE(SUM(CASE WHEN order_id IS NOT NULL THEN 1 ELSE 0 END), 0) AS order_count",
    )


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "trino"])
def test_only_the_count_is_wrapped_in_a_grouped_statement(dialect: str) -> None:
    """The subquery's own `AS __order_count` is at depth 1 and is left alone,
    and `ORDER BY order_count` still names the wrapped column's alias."""
    assert _zeroed(GROUPED, dialect=dialect, aliases=("order_count",)) == GROUPED.replace(
        "  , SUM(__order_count) AS order_count\n",
        "  , COALESCE(SUM(__order_count), 0) AS order_count\n",
    )


def test_the_outer_select_after_a_cte_is_the_one_wrapped() -> None:
    sql = "WITH branch_0 AS (\nSELECT COUNT(*) AS n FROM t\n)\nSELECT\n  branch_0.n AS n\nFROM branch_0"
    assert _zeroed(sql, dialect="duckdb", aliases=("n",)) == sql.replace(
        "  branch_0.n AS n", "  COALESCE(branch_0.n, 0) AS n"
    )


def test_a_bare_column_gains_its_own_name_as_alias() -> None:
    sql = "SELECT subq.order_count, subq.revenue FROM subq"
    assert _zeroed(sql, dialect="duckdb", aliases=("order_count",)) == (
        "SELECT COALESCE(subq.order_count, 0) AS order_count, subq.revenue FROM subq"
    )


def test_a_quoted_alias_keeps_its_quotes() -> None:
    sql = 'SELECT SUM(x) AS "order" FROM t'
    assert _zeroed(sql, dialect="postgres", aliases=("order",)) == (
        'SELECT COALESCE(SUM(x), 0) AS "order" FROM t'
    )


def test_a_comma_or_from_inside_a_string_is_not_read_as_sql() -> None:
    sql = "SELECT SUM(CASE WHEN a = 'x, FROM y' THEN 1 ELSE 0 END) AS n, b FROM t"
    assert _zeroed(sql, dialect="duckdb", aliases=("n",)) == (
        "SELECT COALESCE(SUM(CASE WHEN a = 'x, FROM y' THEN 1 ELSE 0 END), 0) AS n, b FROM t"
    )


def test_distinct_stays_outside_the_wrap() -> None:
    sql = "SELECT DISTINCT COUNT(x) AS n FROM t"
    assert _zeroed(sql, dialect="duckdb", aliases=("n",)) == (
        "SELECT DISTINCT COALESCE(COUNT(x), 0) AS n FROM t"
    )


def test_several_counts_are_each_wrapped() -> None:
    sql = "SELECT a.k AS k, a.c1 AS c1, b.c2 AS c2 FROM a CROSS JOIN b"
    assert _zeroed(sql, dialect="trino", aliases=("c1", "c2")) == (
        "SELECT a.k AS k, COALESCE(a.c1, 0) AS c1, COALESCE(b.c2, 0) AS c2 FROM a CROSS JOIN b"
    )


def test_no_counts_returns_the_statement_untouched() -> None:
    assert _zeroed(GROUPED, dialect="duckdb", aliases=()) is GROUPED


def test_an_alias_the_outer_select_does_not_project_raises() -> None:
    """Only the subquery projects `__order_count`: the columns and the
    statement disagree, and answering NULL silently is what this prevents."""
    with pytest.raises(PlannerError, match="projects no column '__order_count'"):
        _zeroed(GROUPED, dialect="duckdb", aliases=("__order_count",))



def test_a_statement_with_no_outer_from_raises_rather_than_skip_its_last_item() -> None:
    """No path renders a SELECT without FROM; if one ever does, its last item
    never closes, and the count in it raises instead of answering NULL."""
    with pytest.raises(PlannerError, match="projects no column 'n'"):
        _zeroed("SELECT 1 AS k, COUNT(*) AS n", dialect="duckdb", aliases=("n",))

# ....................... #
# Real statements, from each path.

_SCD2_COUNT = variant_ir(
    "scd2_as_of",
    metrics=(
        '    expr: "amount"\n',
        '    expr: "amount"\n'
        "  order_count:\n"
        "    grain: order\n"
        "    additivity: additive\n"
        "    agg: count\n"
        '    expr: "order_id"\n',
    ),
    marts=("measures: [revenue]", "measures: [revenue, order_count]"),
)

_CUMULATIVE_COUNT = variant_ir(
    "period_over_period",
    metrics=(
        "  # The other cumulative form",
        "  sale_count_mtd:\n"
        "    grain: sale\n"
        "    additivity: additive\n"
        "    agg: count\n"
        '    expr: "sale_id"\n'
        "    cumulative: {grain_to_date: month}\n"
        "\n"
        "  # The other cumulative form",
    ),
    marts=("measures: [", "measures: [sale_count_mtd, "),
)

#: A ratio carrying `agg: count`: it emits no measure, so its NULL must stay
#: NULL. The shape guardrail refuses this declaration since S-0053/D-13 (#449),
#: so the IR is edited past it rather than built from a spec; the planner's
#: exclusion stays as defense for an IR assembled some other way.
_RATIO_WITH_AGG = dataclasses.replace(
    _AOV := fixture_ir("non_additive_aov"),
    metrics=tuple(
        dataclasses.replace(metric, agg="count") if metric.name == "average_order_value" else metric
        for metric in _AOV.metrics
    ),
)

REAL = {
    "grouped-ordered-limited": (
        fixture_ir("non_additive_aov"),
        MetricRequest(
            metrics=("revenue", "order_count"),
            dimensions=("ordered_month",),
            order_by=(OrderSpec("order_count", "desc"),),
            limit=3,
        ),
        {"order_count"},
    ),
    "beside-a-ratio": (
        fixture_ir("non_additive_aov"),
        MetricRequest(metrics=("average_order_value", "order_count"), dimensions=("store",)),
        {"order_count"},
    ),
    "ratio-declaring-a-count-agg": (
        _RATIO_WITH_AGG,
        MetricRequest(metrics=("average_order_value", "order_count")),
        {"order_count"},
    ),
    "composed": (
        fixture_ir("cross_mart_branches"),
        MetricRequest(metrics=("customer_count", "shipping_count"), dimensions=("tier",)),
        {"customer_count", "shipping_count"},
    ),
    "at-an-instant": (
        _SCD2_COUNT,
        MetricRequest(
            metrics=("order_count", "revenue"),
            dimensions=("customer_segment",),
            valid_at=datetime.date(2024, 6, 1),
        ),
        {"order_count"},
    ),
    "cumulative": (
        _CUMULATIVE_COUNT,
        MetricRequest(metrics=("sale_count_mtd", "revenue"), dimensions=("sold_month",)),
        {"sale_count_mtd"},
    ),
}


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "trino"])
@pytest.mark.parametrize("case", list(REAL))
def test_a_planned_statement_wraps_exactly_its_projected_counts(case: str, dialect: str) -> None:
    ir, request, counts = REAL[case]
    plan = make_planner(built_by=Target.SQLMESH).plan(ir, request, dialect=dialect)
    outermost = sqlglot.parse_one(plan.sql, read=dialect)
    assert isinstance(outermost, exp.Select)

    wrapped = {
        item.alias_or_name
        for item in outermost.expressions
        if isinstance(item.this, exp.Coalesce)
        and item.this.expressions == [exp.Literal.number(0)]
    }
    assert wrapped == counts
