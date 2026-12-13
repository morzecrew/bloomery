"""Point-in-time requests over a chain of hops, executed (S-0100/D-3).

``order -> customer -> region``: the customer is ``scd: type2``, and the
region hop is reached through it, so the instant re-reads it too, whichever
way the region itself is versioned. Customer ``c1`` moved from ``smb`` in
region ``r1`` to ``enterprise`` in ``r2`` on 2024-06-01; ``c2`` has been in
``r1`` since 2023-05-02; ``o4`` has no customer at all and keeps its 7.00
under a NULL region at every instant.

With a ``type2`` region, ``r1`` was renamed ``north`` to ``nord`` on
2024-01-01, so the region's own version is read at the instant as well.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from decimal import Decimal

import duckdb
import pytest

from bloomery import MetricRequest, Target, build_project_ir, compile_project, load_catalog, load_project
from support.compiling import FIXTURES, extract_select
from support.planning import make_planner

pytestmark = pytest.mark.execution

ENTITY = """spec_version: 1
entities:
  customer:
    grain: one row per customer
    key: [customer_id]
    scd: type2
    fields:
      customer_id: {type: string, required: true}
      segment: {type: string}
      region_id: {type: string}
  region:
    grain: one row per region
    key: [region_id]
    scd: REGION_SCD
    fields:
      region_id: {type: string, required: true}
      region_name: {type: string}
  order:
    grain: one row per order
    key: [order_id]
    fields:
      order_id: {type: string, required: true}
      customer_id: {type: string}
      amount: {type: "decimal(12,4)"}
      order_date: {type: date}
relationships:
  - name: order_of_customer
    from: order
    to: customer
    via: {customer_id: customer_id}
    cardinality: many_to_one
  - name: customer_of_region
    from: customer
    to: region
    via: {region_id: region_id}
    cardinality: many_to_one
"""
MAP_ORDERS = """mapping_version: 1
source: shop__orders
target: order
key:
  order_id: {from: "$.id", transform: [to_string]}
fields:
  customer_id: {from: "$.customer_id", transform: [to_string]}
  amount: {from: "$.amount"}
  order_date: {from: "$.order_date", transform: [{parse_date: ISO8601}]}
"""
MAP_CUSTOMERS = """mapping_version: 1
source: crm__customers
target: customer
key:
  customer_id: {from: "$.id", transform: [to_string]}
fields:
  segment: {from: "$.segment"}
  region_id: {from: "$.region_id", transform: [to_string]}
"""
MAP_REGIONS = """mapping_version: 1
source: crm__regions
target: region
key:
  region_id: {from: "$.id", transform: [to_string]}
fields:
  region_name: {from: "$.name"}
"""
METRICS = """metrics_version: 1
metrics:
  revenue:
    grain: order
    additivity: additive
    agg: sum
    expr: "amount"
  order_count:
    grain: order
    additivity: additive
    agg: count
    expr: "order_id"
  max_amount:
    grain: order
    additivity: additive
    agg: max
    expr: "amount"
  aov:
    grain: order
    additivity: ratio
    ratio: {numerator: revenue, denominator: order_count}
"""
MARTS = """marts_version: 1
marts:
  orders:
    grain: order
    base: order
    flatten:
      - {via: order_of_customer, prefix: customer_, as_of: order_date}
      - {via: customer_of_region, prefix: region_REGION_ASOF}
      - {date: order_date, role: ordered}
    measures: [revenue, order_count, max_amount]
"""

CUSTOMERS = [
    ("c1", "smb", "r1", "2023-01-15", "2024-06-01"),
    ("c1", "enterprise", "r2", "2024-06-01", None),
    ("c2", "smb", "r1", "2023-05-02", None),
]
REGIONS = [("r1", "north"), ("r2", "south")]
VERSIONED_REGIONS = [
    ("r1", "north", "2020-01-01", "2024-01-01"),
    ("r1", "nord", "2024-01-01", None),
    ("r2", "south", "2020-01-01", None),
]
ORDERS = [
    ("o1", "c1", Decimal("100.00"), "2024-03-10"),
    ("o2", "c1", Decimal("250.00"), "2024-09-20"),
    ("o3", "c2", Decimal("40.00"), "2024-07-04"),
    ("o4", None, Decimal("7.00"), "2024-07-04"),
]


def _sources(*, versioned: bool) -> dict[str, str]:
    return {
        "entity_model": ENTITY.replace("REGION_SCD", "type2" if versioned else "type1"),
        "mapping_orders": MAP_ORDERS,
        "mapping_customers": MAP_CUSTOMERS,
        "mapping_regions": MAP_REGIONS,
        "metrics": METRICS,
        "marts": MARTS.replace("REGION_ASOF", ", as_of: order_date" if versioned else ""),
    }


def _project(*, versioned: bool):  # type: ignore[no-untyped-def]
    catalog = load_catalog((FIXTURES / "scd2_as_of" / "catalog.yaml").read_text(encoding="utf-8"))
    return load_project(_sources(versioned=versioned)), catalog


def _ir(*, versioned: bool):  # type: ignore[no-untyped-def]
    return build_project_ir(*_project(versioned=versioned))


def _warehouse(*, versioned: bool) -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect()
    conn.execute("CREATE SCHEMA silver")
    conn.execute("CREATE SCHEMA gold")
    conn.execute(
        "CREATE TABLE silver.customer (customer_id VARCHAR, segment VARCHAR, region_id VARCHAR, "
        "valid_from TIMESTAMP, valid_to TIMESTAMP)"
    )
    conn.executemany("INSERT INTO silver.customer VALUES (?, ?, ?, ?, ?)", CUSTOMERS)
    if versioned:
        conn.execute(
            "CREATE TABLE silver.region (region_id VARCHAR, region_name VARCHAR, "
            "valid_from TIMESTAMP, valid_to TIMESTAMP)"
        )
        conn.executemany("INSERT INTO silver.region VALUES (?, ?, ?, ?)", VERSIONED_REGIONS)
    else:
        conn.execute("CREATE TABLE silver.region (region_id VARCHAR, region_name VARCHAR)")
        conn.executemany("INSERT INTO silver.region VALUES (?, ?)", REGIONS)
    conn.execute(
        'CREATE TABLE silver."order" (order_id VARCHAR, customer_id VARCHAR, '
        "amount DECIMAL(12, 4), order_date DATE)"
    )
    conn.executemany('INSERT INTO silver."order" VALUES (?, ?, ?, ?)', ORDERS)
    project, catalog = _project(versioned=versioned)
    artifacts = compile_project(project, target=Target.SQLMESH, dialect="duckdb", catalog=catalog)
    mart = next(a for a in artifacts if a.path.endswith("mart_orders.sql"))
    conn.execute(f"CREATE TABLE gold.mart_orders AS {extract_select(mart.content)}")
    return conn


@pytest.fixture(scope="module", params=[False, True], ids=["type1-region", "type2-region"])
def chain(request: pytest.FixtureRequest) -> Iterator[tuple[bool, duckdb.DuckDBPyConnection]]:
    conn = _warehouse(versioned=request.param)
    yield request.param, conn
    conn.close()


def _by_region(
    chain: tuple[bool, duckdb.DuckDBPyConnection], valid_at: datetime.date | None
) -> dict[str | None, Decimal]:
    versioned, conn = chain
    plan = make_planner(built_by=Target.SQLMESH).plan(
        _ir(versioned=versioned),
        MetricRequest(metrics=("revenue",), dimensions=("region_region_name",), valid_at=valid_at),
        dialect="duckdb",
    )
    return dict(conn.execute(plan.sql).fetchall())


def test_a_hop_reached_through_a_historical_one_is_read_at_the_instant(
    chain: tuple[bool, duckdb.DuckDBPyConnection],
) -> None:
    """At 2024-06-01 ``c1`` is in ``r2``, so both its orders are ``south``;
    ``r1`` is ``nord`` by then where the region is versioned."""

    versioned, _conn = chain
    r1 = "nord" if versioned else "north"

    assert _by_region(chain, datetime.date(2024, 6, 1)) == {
        "south": Decimal("350.00"),
        r1: Decimal("40.00"),
        None: Decimal("7.00"),
    }


def test_an_earlier_instant_reads_both_hops_as_they_were(
    chain: tuple[bool, duckdb.DuckDBPyConnection],
) -> None:
    assert _by_region(chain, datetime.date(2023, 6, 1)) == {
        "north": Decimal("390.00"),
        None: Decimal("7.00"),
    }


def test_a_dbt_warehouse_reads_only_a_historical_entity_from_its_snapshot() -> None:
    """dbt snapshots a ``type2`` entity and builds a ``type1`` one as a plain
    model, so a later ``type1`` hop is read at its silver name."""

    sql = (
        make_planner(built_by=Target.DBT)
        .plan(
            _ir(versioned=False),
            MetricRequest(
                metrics=("revenue",),
                dimensions=("region_region_name",),
                valid_at=datetime.date(2024, 6, 1),
            ),
            dialect="duckdb",
        )
        .sql
    )

    assert "FROM silver.customer_snapshot AS customer_" in sql
    assert "LEFT JOIN silver.region AS region_" in sql


@pytest.mark.parametrize("versioned", [False, True], ids=["type1-region", "type2-region"])
def test_the_proof_names_every_hop_the_lookup_joins(versioned: bool) -> None:
    """The versions relation joins the region hop as well as the customer
    one, so R022's premises name both relationships, and the region's own
    version where it is ``type2``: the plan claims the lookup keeps the
    branch's rows only for joins its proof covers."""

    plan = make_planner(built_by=Target.SQLMESH).plan(
        _ir(versioned=versioned),
        MetricRequest(
            metrics=("revenue",),
            dimensions=("region_region_name",),
            valid_at=datetime.date(2024, 6, 1),
        ),
        dialect="duckdb",
    )

    assert plan.semantic is not None
    (read,) = [node for node in plan.semantic.nodes if type(node).__name__ == "ReadVersions"]
    assert read.proof is not None
    premises = {
        (premise.rule, dict(premise.conclusion.operands).get("name") or dict(premise.conclusion.operands)["entity"])
        for premise in read.proof.premises
    }
    assert ("R004", "customer") in premises
    assert any(name == "order_of_customer" for _rule, name in premises)
    assert any(name == "customer_of_region" for _rule, name in premises)
    assert (("R004", "region") in premises) is versioned
