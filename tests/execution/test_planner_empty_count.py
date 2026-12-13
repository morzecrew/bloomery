"""An empty count answers 0 on every planner path (S-0101).

A count of nothing is 0: SQL's own ``COUNT`` says so, and a consumer that adds the
value into a total or compares it with 0 needs it. MetricFlow lowers a ``count``
to ``SUM(CASE WHEN ... THEN 1 ELSE 0 END)``, whose answer over no rows is NULL,
so before S-0101 an empty ``count`` answered NULL while an empty
``count_distinct`` answered 0. The planner now wraps every projected count in
``COALESCE(..., 0)`` on the single-mart, ``valid_at`` and composed paths (D-1,
D-3), and leaves every other aggregation, and every count read as an input
rather than projected, as SQL answers it (D-2).
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator

import duckdb
import pytest
from execution.test_as_of_join import FIXTURE, ORDERS, VERSIONS
from support.compiling import compile_fixture, extract_select
from support.execution import materialize, warehouse
from support.planning import bind_warehouse, fixture_ir, make_planner, variant_ir

from bloomery import MetricRequest, Op, OrderSpec, Predicate
from bloomery.compile import Target
from bloomery.errors import UnreachableAtGrain

pytestmark = pytest.mark.execution

PLANNER = make_planner(built_by=Target.SQLMESH)

#: `scd2_as_of` with one metric per aggregation beside its `sum`, all on the
#: one mart, so the plain and `valid_at` paths answer the same request.
COUNTED = variant_ir(
    FIXTURE,
    metrics=(
        '    expr: "amount"\n',
        '    expr: "amount"\n'
        "  order_count:\n"
        "    grain: order\n"
        "    additivity: additive\n"
        "    agg: count\n"
        '    expr: "order_id"\n'
        "  buyer_count:\n"
        "    grain: order\n"
        "    additivity: distinct_count\n"
        "    agg: count_distinct\n"
        '    expr: "customer_id"\n'
        "  biggest_order:\n"
        "    grain: order\n"
        "    additivity: additive\n"
        "    agg: max\n"
        '    expr: "amount"\n',
    ),
    marts=("measures: [revenue]", "measures: [revenue, order_count, buyer_count, biggest_order]"),
)

#: A segment no customer is in, at any instant.
NOBODY = (Predicate("customer_segment", Op.EQ, ("nobody",)),)


@pytest.fixture(scope="module")
def orders() -> Iterator[duckdb.DuckDBPyConnection]:
    conn = duckdb.connect()
    conn.execute("CREATE SCHEMA silver")
    conn.execute("CREATE SCHEMA gold")
    conn.execute(
        "CREATE TABLE silver.customer (customer_id VARCHAR, segment VARCHAR, "
        "signed_up_at TIMESTAMP, valid_from TIMESTAMP, valid_to TIMESTAMP)"
    )
    conn.executemany("INSERT INTO silver.customer VALUES (?, ?, ?, ?, ?)", VERSIONS)
    conn.execute(
        'CREATE TABLE silver."order" (order_id VARCHAR, customer_id VARCHAR, '
        "amount DECIMAL(12, 4), order_date DATE)"
    )
    conn.executemany('INSERT INTO silver."order" VALUES (?, ?, ?, ?)', ORDERS)
    artifact = next(
        a for a in compile_fixture(FIXTURE, dialect="duckdb") if a.path.endswith("mart_orders.sql")
    )
    conn.execute(f"CREATE TABLE gold.mart_orders AS {extract_select(artifact.content)}")
    yield conn
    conn.close()


def _answer(
    conn: duckdb.DuckDBPyConnection, request: MetricRequest
) -> list[tuple[object, ...]]:
    plan = PLANNER.plan(COUNTED, request, dialect="duckdb")
    return conn.execute(plan.sql, [value for _name, value in plan.params]).fetchall()


# ....................... #


def test_an_empty_count_and_distinct_count_answer_zero_and_the_rest_null(
    orders: duckdb.DuckDBPyConnection,
) -> None:
    request = MetricRequest(
        metrics=("order_count", "buyer_count", "revenue", "biggest_order"), filters=NOBODY
    )
    assert _answer(orders, request) == [(0, 0, None, None)]


def test_the_counts_are_unchanged_where_rows_match(orders: duckdb.DuckDBPyConnection) -> None:
    request = MetricRequest(metrics=("order_count", "buyer_count"))
    assert _answer(orders, request) == [(3, 2)]


@pytest.mark.parametrize("valid_at", [datetime.date(2024, 6, 1), datetime.date(2022, 1, 1)])
def test_an_empty_count_answers_zero_at_an_instant(
    orders: duckdb.DuckDBPyConnection, valid_at: datetime.date
) -> None:
    """At 2022-01-01 no version exists yet, so every order reads a NULL
    segment and the filter matches nothing for a second reason."""
    request = MetricRequest(
        metrics=("order_count", "revenue", "biggest_order"), filters=NOBODY, valid_at=valid_at
    )
    assert _answer(orders, request) == [(0, None, None)]


def test_a_distinct_count_at_an_instant_is_refused_not_zeroed(
    orders: duckdb.DuckDBPyConnection,
) -> None:
    """S-0100/D-6 refuses it before any SQL exists, so there is no count to zero."""
    request = MetricRequest(
        metrics=("buyer_count",), filters=NOBODY, valid_at=datetime.date(2024, 6, 1)
    )
    with pytest.raises(UnreachableAtGrain, match="distinct_count"):
        _answer(orders, request)


def test_a_group_no_row_reaches_stays_absent(orders: duckdb.DuckDBPyConnection) -> None:
    """Row 2: the planner adds no group, so with no other metric reaching
    one, no `0` row appears."""
    request = MetricRequest(
        metrics=("order_count",), dimensions=("customer_segment",), filters=NOBODY
    )
    assert _answer(orders, request) == []


# ....................... #
# The composed path: a group one branch has and the other does not.


@pytest.fixture(scope="module")
def branches() -> Iterator[duckdb.DuckDBPyConnection]:
    """`gold` has a customer with an order; `silver` has a customer with none,
    so after the composed statement's left join the orders branch has no row
    for `silver`."""
    conn = warehouse()
    conn.execute("CREATE TABLE bronze.cmb__customers (id VARCHAR, tier VARCHAR, signed_up VARCHAR)")
    conn.executemany(
        "INSERT INTO bronze.cmb__customers VALUES (?, ?, ?)",
        [("c1", "gold", "2024-01-01"), ("c2", "silver", "2024-01-02")],
    )
    conn.execute(
        "CREATE TABLE bronze.cmb__orders "
        "(id VARCHAR, customer_id VARCHAR, region VARCHAR, order_date VARCHAR)"
    )
    conn.execute("INSERT INTO bronze.cmb__orders VALUES ('o1', 'c1', 'eu', '2024-02-01')")
    conn.execute(
        "CREATE TABLE bronze.cmb__order_items "
        "(order_id VARCHAR, line_no VARCHAR, discount VARCHAR, item_date VARCHAR)"
    )
    materialize(conn, compile_fixture("cross_mart_branches"))
    yield conn
    conn.close()


def _composed(conn: duckdb.DuckDBPyConnection, request: MetricRequest) -> list[tuple[object, ...]]:
    plan = make_planner().plan(fixture_ir("cross_mart_branches"), request, dialect="duckdb")
    assert plan.marts == ("customers", "orders"), "not a composed plan"
    return conn.execute(plan.sql).fetchall()


def test_a_composed_count_a_branch_has_no_row_for_answers_zero(
    branches: duckdb.DuckDBPyConnection,
) -> None:
    request = MetricRequest(
        metrics=("customer_count", "shipping_count"),
        dimensions=("tier",),
        order_by=(OrderSpec("tier"),),
    )
    assert _composed(branches, request) == [("gold", 1, 1), ("silver", 1, 0)]


def test_an_empty_composed_count_answers_zero(branches: duckdb.DuckDBPyConnection) -> None:
    request = MetricRequest(
        metrics=("customer_count", "shipping_count"),
        filters=(Predicate("tier", Op.EQ, ("nobody",)),),
    )
    assert _composed(branches, request) == [(0, 0)]


# ....................... #
# Row 2 and row 4: a count read as an offset's input is not coalesced.


def test_an_offsets_missing_prior_period_stays_null() -> None:
    """The gap S-0050 refused to default, and the reason `fill_nulls_with`
    was not the mechanism: MetricFlow fills the prior input with 0 under it.

    The offset also reaches months after the last sale, so MetricFlow returns
    rows the count itself has nothing in. There the projected count is a
    count of nothing, 0, while the derived metric, whose input is not
    projected, stays NULL (row 2)."""
    ir = variant_ir(
        "period_over_period",
        metrics=(
            "  # The offset's other form",
            "  sale_count:\n"
            "    grain: sale\n"
            "    additivity: additive\n"
            "    agg: count\n"
            '    expr: "sale_id"\n'
            "  sale_count_yoy:\n"
            "    additivity: non_additive\n"
            "    derived:\n"
            '      expr: "current - prior"\n'
            "      inputs:\n"
            "        current: {metric: sale_count}\n"
            '        prior: {metric: sale_count, offset: {window: "1 year"}}\n'
            "\n"
            "  # The offset's other form",
        ),
        marts=("measures: [", "measures: [sale_count, "),
    )
    plan = make_planner().plan(
        ir,
        MetricRequest(
            metrics=("sale_count", "sale_count_yoy"),
            dimensions=("sold_month",),
            order_by=(OrderSpec("sold_month"),),
        ),
        dialect="duckdb",
    )
    conn = bind_warehouse()
    rows = conn.execute(plan.sql).fetchall()
    conn.close()
    first_month, count, yoy = rows[0]
    assert count > 0, first_month
    assert yoy is None
    assert None not in [count for _month, count, _yoy in rows]
    beyond = [row for row in rows if row[1] == 0]
    assert beyond, "no month the offset alone reaches: the case is not exercised"
    assert all(yoy is None for _month, _count, yoy in beyond)
