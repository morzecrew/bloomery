"""Point-in-time request properties (S-0100 phase 2), over instants Hypothesis
draws rather than the four the execution tier names.

- **Determinism** (S-0020): one request planned twice is one `QueryPlan`.
- **One instant, one request** (S-0100/D-1): an aware instant and its naive
  UTC wall clock plan identically, SQL and fingerprint included.
- **Conservation** (S-0100/D-3): the instant moves revenue between groups and
  never changes the total; a key with no version keeps its rows under NULL.
- **Bound is inline** (S-0100/D-11): the bound plan answers as the inline one.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import duckdb
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from bloomery import MetricRequest, Target
from execution.test_as_of_join import FIXTURE, ORDERS, VERSIONS
from support.compiling import compile_fixture, extract_select
from support.planning import fixture_ir, make_planner

pytestmark = pytest.mark.property

PLANNER = make_planner(built_by=Target.SQLMESH)
IR = fixture_ir(FIXTURE)
TOTAL = sum((amount for _order, _customer, amount, _date in ORDERS), Decimal(0))

#: Every version boundary in the seed rows, where a reading changes.
_BOUNDARIES = sorted(
    {datetime.fromisoformat(bound) for row in VERSIONS for bound in row[3:] if bound is not None}
)

#: Half the draws anywhere in the seed rows' years, half a microsecond either
#: side of a boundary or on it: a plain `st.datetimes` lands within a day of
#: one about once in a thousand draws, and the edge is where a reading moves.
_instants = st.one_of(
    st.datetimes(min_value=datetime(2021, 1, 1), max_value=datetime(2026, 1, 1)),
    st.builds(
        lambda bound, step: bound + timedelta(microseconds=step),
        st.sampled_from(_BOUNDARIES),
        st.sampled_from((-1, 0, 1)),
    ),
)
_offsets = st.integers(min_value=-14 * 60, max_value=14 * 60).map(
    lambda minutes: timezone(timedelta(minutes=minutes))
)


def _request(instant: datetime) -> MetricRequest:
    return MetricRequest(metrics=("revenue",), dimensions=("customer_segment",), valid_at=instant)


@pytest.fixture(scope="module")
def warehouse() -> Iterator[duckdb.DuckDBPyConnection]:
    connection = duckdb.connect()
    connection.execute("CREATE SCHEMA silver")
    connection.execute("CREATE SCHEMA gold")
    connection.execute(
        "CREATE TABLE silver.customer (customer_id VARCHAR, segment VARCHAR, "
        "signed_up_at TIMESTAMP, valid_from TIMESTAMP, valid_to TIMESTAMP)"
    )
    connection.executemany("INSERT INTO silver.customer VALUES (?, ?, ?, ?, ?)", VERSIONS)
    connection.execute(
        'CREATE TABLE silver."order" (order_id VARCHAR, customer_id VARCHAR, '
        "amount DECIMAL(12, 4), order_date DATE)"
    )
    connection.executemany('INSERT INTO silver."order" VALUES (?, ?, ?, ?)', ORDERS)
    artifact = next(
        a for a in compile_fixture(FIXTURE, dialect="duckdb") if a.path.endswith("mart_orders.sql")
    )
    connection.execute(f"CREATE TABLE gold.mart_orders AS {extract_select(artifact.content)}")
    yield connection
    connection.close()


@settings(max_examples=60, deadline=None)
@given(instant=_instants)
def test_one_request_plans_to_one_plan(instant: datetime) -> None:
    assert PLANNER.plan(IR, _request(instant), dialect="duckdb") == PLANNER.plan(
        IR, _request(instant), dialect="duckdb"
    )


@settings(max_examples=60, deadline=None)
@given(instant=_instants, offset=_offsets)
def test_an_aware_instant_plans_as_its_utc_wall_clock(instant: datetime, offset: timezone) -> None:
    aware = instant.replace(tzinfo=UTC).astimezone(offset)
    assert PLANNER.plan(IR, _request(aware), dialect="trino") == PLANNER.plan(
        IR, _request(instant), dialect="trino"
    )


@settings(max_examples=60, deadline=None)
@given(instant=_instants)
def test_the_total_is_the_same_at_every_instant(
    warehouse: duckdb.DuckDBPyConnection, instant: datetime
) -> None:
    rows = warehouse.execute(PLANNER.plan(IR, _request(instant), dialect="duckdb").sql).fetchall()

    assert sum((revenue for _segment, revenue in rows), Decimal(0)) == TOTAL
    assert {segment for segment, _revenue in rows} <= {"smb", "enterprise", None}


@settings(max_examples=40, deadline=None)
@given(instant=_instants)
def test_a_bound_instant_answers_as_the_literal_does(
    warehouse: duckdb.DuckDBPyConnection, instant: datetime
) -> None:
    inline = PLANNER.plan(IR, _request(instant), dialect="duckdb")
    bound = PLANNER.plan(IR, _request(instant), dialect="duckdb", paramstyle="qmark")

    assert sorted(warehouse.execute(inline.sql).fetchall(), key=repr) == sorted(
        warehouse.execute(bound.sql, [value for _name, value in bound.params]).fetchall(), key=repr
    )
