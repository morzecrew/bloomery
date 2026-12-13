"""Point-in-time planner requests, executed (S-0100/D-3, S-0100/D-4).

The warehouse is the as-of join's own: customer ``c1`` was ``smb`` until
2024-06-01 and ``enterprise`` from then, ``c2`` has been ``smb`` since
2023-05-02, and three orders total 390.00. The mart files each order under the
segment current when it was placed, so read without an instant ``smb`` holds
140.00 and ``enterprise`` 250.00.

``valid_at`` asks a different question of the same rows: the segment every
customer held at one instant. At 2024-06-01 ``c1`` has just become
``enterprise``, so both of its orders move there; at 2023-03-01 ``c2`` had no
version yet, and its order keeps its revenue under a NULL segment rather than
leaving the answer. The total never changes, which is the property the version
lookup exists to keep: it regroups revenue, it never multiplies or drops it.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from decimal import Decimal

import duckdb
import pytest

from bloomery import MetricRequest
from bloomery.planner.policy import RowPolicy
from bloomery.planner.request import Op, Predicate
from bloomery.compile import Target
from execution.test_as_of_join import FIXTURE, ORDERS, VERSIONS
from support.compiling import compile_fixture, extract_select
from support.planning import fixture_ir, make_planner

pytestmark = pytest.mark.execution


@pytest.fixture(scope="module")
def warehouse() -> Iterator[duckdb.DuckDBPyConnection]:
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


def _revenue_by_segment(
    warehouse: duckdb.DuckDBPyConnection,
    valid_at: datetime.date | None,
    *,
    paramstyle: str | None = None,
) -> dict[str | None, Decimal]:
    plan = make_planner(built_by=Target.SQLMESH).plan(
        fixture_ir(FIXTURE),
        MetricRequest(metrics=("revenue",), dimensions=("customer_segment",), valid_at=valid_at),
        dialect="duckdb",
        paramstyle=paramstyle,
    )
    rows = warehouse.execute(plan.sql, [value for _name, value in plan.params]).fetchall()
    return {segment: revenue for segment, revenue in rows}


def test_without_an_instant_each_order_keeps_the_segment_it_was_placed_under(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    assert _revenue_by_segment(warehouse, None) == {
        "smb": Decimal("140.00"),
        "enterprise": Decimal("250.00"),
    }


def test_at_an_instant_every_order_reads_the_segment_valid_then(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    """2024-06-01 is the boundary itself, and the newer version wins it: the
    interval is half-open, so ``c1``'s ``smb`` version ends there."""

    assert _revenue_by_segment(warehouse, datetime.date(2024, 6, 1)) == {
        "enterprise": Decimal("350.00"),
        "smb": Decimal("40.00"),
    }


def test_a_key_with_no_version_yet_keeps_its_revenue_under_null(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    assert _revenue_by_segment(warehouse, datetime.date(2023, 3, 1)) == {
        "smb": Decimal("350.00"),
        None: Decimal("40.00"),
    }


def test_before_any_version_every_order_reads_null(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    """``c1``'s first version closes after 2022-01-01 but opens after it too.
    Read with the open end unparenthesized, ``valid_to IS NULL OR at <
    valid_to`` escapes the ``valid_from`` bound and files ``o1`` and ``o2``
    under ``smb``; the two later instants cannot tell the shapes apart."""

    assert _revenue_by_segment(warehouse, datetime.date(2022, 1, 1)) == {None: Decimal("390.00")}


@pytest.mark.parametrize("instant", [datetime.date(2023, 3, 1), datetime.date(2024, 6, 1)])
def test_the_total_never_depends_on_the_instant(
    warehouse: duckdb.DuckDBPyConnection, instant: datetime.date
) -> None:
    assert sum(_revenue_by_segment(warehouse, instant).values()) == Decimal("390.00")


def test_a_bound_instant_answers_as_the_literal_does(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    assert _revenue_by_segment(
        warehouse, datetime.date(2024, 6, 1), paramstyle="qmark"
    ) == _revenue_by_segment(warehouse, datetime.date(2024, 6, 1))


def test_a_filter_on_the_segment_reads_it_at_the_instant(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    """At 2024-06-01 both of ``c1``'s orders are ``enterprise``, including the
    one the mart files under ``smb``; filtered from the mart, it would be 250."""

    plan = make_planner(built_by=Target.SQLMESH).plan(
        fixture_ir(FIXTURE),
        MetricRequest(
            metrics=("revenue",),
            filters=(Predicate("customer_segment", Op.EQ, ("enterprise",)),),
            valid_at=datetime.date(2024, 6, 1),
        ),
        dialect="duckdb",
    )

    assert warehouse.execute(plan.sql).fetchall() == [(Decimal("350.00"),)]


def test_without_the_validity_predicate_the_same_lookup_doubles_c1(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    """The sabotage the half-open interval exists for: the same statement with
    the versions unrestricted meets each ``c1`` branch row twice."""

    plan = make_planner(built_by=Target.SQLMESH).plan(
        fixture_ir(FIXTURE),
        MetricRequest(
            metrics=("revenue",),
            dimensions=("customer_segment",),
            valid_at=datetime.date(2024, 6, 1),
        ),
        dialect="duckdb",
    )
    head, _where, tail = plan.sql.partition("WHERE")
    unrestricted = head + tail[tail.index("\n)") :]

    def total(sql: str) -> Decimal:
        return sum((revenue for _segment, revenue in warehouse.execute(sql).fetchall()), Decimal())

    assert total(plan.sql) == Decimal("390.00")
    assert total(unrestricted) == Decimal("740.00")


def test_the_row_policy_restricts_at_the_marts_reading_not_the_instant(
    warehouse: duckdb.DuckDBPyConnection,
) -> None:
    """S-0100/D-13. The policy admits the orders the mart files under
    ``smb``: ``o1`` (placed while ``c1`` was ``smb``) and ``o3``. Regrouped at
    2024-06-01, ``o1``'s customer is ``enterprise``. A policy read at the
    instant would have admitted ``c2`` alone and answered 40.00 in total."""

    plan = make_planner(built_by=Target.SQLMESH).plan(
        fixture_ir(FIXTURE),
        MetricRequest(
            metrics=("revenue",),
            dimensions=("customer_segment",),
            valid_at=datetime.date(2024, 6, 1),
        ),
        dialect="duckdb",
        policy=RowPolicy("customer_segment", Op.EQ, "smb"),
    )

    assert dict(warehouse.execute(plan.sql).fetchall()) == {
        "enterprise": Decimal("100.00"),
        "smb": Decimal("40.00"),
    }
