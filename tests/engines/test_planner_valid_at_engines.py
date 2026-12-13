"""Engine tier: a point-in-time request answers on PostgreSQL 16 and Trino 483
as it does on DuckDB, bound and inline (S-0100 phase 2).

The DuckDB execution tier pins the numbers; this one pins that the version
lookup runs as written elsewhere. The instant is the one value the lookup adds
to a statement, and how an engine types it is the risk: inline it is a
`CAST(... AS TIMESTAMP(6))` literal, bound it is whatever the driver sends —
psycopg a `timestamp`, Trino's client a `TIMESTAMP '...'` literal. One instant
sits a microsecond before a version boundary. With a bare `TIMESTAMP` cast,
Trino rounded it to the millisecond, onto the boundary, and counted `c1` in the
version that starts there; this case is how that was found.

Two cases count nothing, plain and at an instant: the count is projected as
`COALESCE(..., 0)` on every path (S-0101), and each engine has to answer 0.

Opt-in (Docker required); excluded from ``just test``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from datetime import date, datetime
from decimal import Decimal

import duckdb
import psycopg
import pytest
import trino
from testcontainers.community.postgres import PostgresContainer
from testcontainers.community.trino import TrinoContainer

from bloomery import MetricRequest, Target
from bloomery.planner.request import Op, Predicate
from execution.test_as_of_join import FIXTURE, ORDERS, VERSIONS
from support.compiling import compile_fixture, extract_select
from support.planning import make_planner, variant_ir

PLANNER = make_planner(built_by=Target.SQLMESH)

#: The fixture with a count beside its sum, on the same mart columns.
IR = variant_ir(
    FIXTURE,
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

#: A segment no customer is in, at any instant.
NOBODY = (Predicate("customer_segment", Op.EQ, ("nobody",)),)

#: `(sql, params)` to rows; `None` runs the text with no parameters at all.
Run = Callable[[str, object], list[tuple[object, ...]]]

#: Each instant names a reading the DuckDB tier checks by hand: before any
#: version, inside the first, a microsecond before the boundary, on it.
INSTANTS: dict[str, date | datetime] = {
    "before-any-version": date(2022, 1, 1),
    "first-versions": date(2023, 3, 1),
    "a-microsecond-before": datetime(2024, 5, 31, 23, 59, 59, 999999),
    "on-the-boundary": date(2024, 6, 1),
}

CASES: dict[str, MetricRequest] = {
    **{
        f"by-segment-{name}": MetricRequest(
            metrics=("revenue",), dimensions=("customer_segment",), valid_at=instant
        )
        for name, instant in INSTANTS.items()
    },
    "filtered-on-the-boundary": MetricRequest(
        metrics=("revenue",),
        filters=(Predicate("customer_segment", Op.EQ, ("enterprise",)),),
        valid_at=date(2024, 6, 1),
    ),
    "empty-count": MetricRequest(metrics=("order_count",), filters=NOBODY),
    "empty-count-on-the-boundary": MetricRequest(
        metrics=("order_count",), filters=NOBODY, valid_at=date(2024, 6, 1)
    ),
}


def _mart(dialect: str) -> str:
    artifact = next(
        a for a in compile_fixture(FIXTURE, dialect=dialect) if a.path.endswith("mart_orders.sql")
    )
    return extract_select(artifact.content)


def _answer(rows: list[tuple[object, ...]]) -> dict[object, Decimal]:
    """Rows keyed by their group, the value compared as a number: engines
    return the sum's scale differently, which is not this module's claim.
    A group twice is a wrong answer the mapping would hide, so it fails here."""
    keyed = {row[0] if len(row) > 1 else None: Decimal(str(row[-1])) for row in rows}
    assert len(keyed) == len(rows), f"a group returned more than once: {rows}"
    return keyed


@pytest.fixture(scope="module")
def answers() -> dict[str, dict[object, Decimal]]:
    """DuckDB's inline answer per case."""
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
    connection.execute(f"CREATE TABLE gold.mart_orders AS {_mart('duckdb')}")
    found = {
        case: _answer(connection.execute(PLANNER.plan(IR, request, dialect="duckdb").sql).fetchall())
        for case, request in CASES.items()
    }
    connection.close()

    # The readings that make the cases worth running, checked once here so a
    # change to the seed rows cannot turn the differential into agreement
    # over nothing.
    assert found["by-segment-before-any-version"] == {None: Decimal("390")}
    assert found["by-segment-a-microsecond-before"] == {"smb": Decimal("390")}
    assert found["by-segment-on-the-boundary"] == {"enterprise": Decimal("350"), "smb": Decimal("40")}
    assert found["empty-count"] == found["empty-count-on-the-boundary"] == {None: Decimal(0)}
    return found


def _rows(run: Run, dialect: str, case: str, paramstyle: str | None) -> dict[object, Decimal]:
    plan = PLANNER.plan(IR, CASES[case], dialect=dialect, paramstyle=paramstyle)
    if paramstyle is None:
        return _answer(run(plan.sql, None))
    assert plan.params
    params: Sequence[object] | dict[str, object] = (
        dict(plan.params) if paramstyle == "pyformat" else [value for _name, value in plan.params]
    )
    return _answer(run(plan.sql, params))


# ....................... #
# PostgreSQL


@pytest.fixture(scope="module")
def postgres() -> Iterator[Run]:
    with PostgresContainer("postgres:16-alpine", driver=None) as container:
        connection = psycopg.connect(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(container.port)),
            user=container.username,
            password=container.password,
            dbname=container.dbname,
            autocommit=True,
        )
        connection.execute("SET TIME ZONE 'UTC'")
        for schema in ("silver", "gold"):
            connection.execute(f"CREATE SCHEMA {schema}")
        connection.execute(
            "CREATE TABLE silver.customer (customer_id TEXT, segment TEXT, "
            "signed_up_at TIMESTAMP, valid_from TIMESTAMP, valid_to TIMESTAMP)"
        )
        connection.execute(
            'CREATE TABLE silver."order" (order_id TEXT, customer_id TEXT, '
            "amount NUMERIC(12, 4), order_date DATE)"
        )
        with connection.cursor() as cursor:
            cursor.executemany("INSERT INTO silver.customer VALUES (%s, %s, %s, %s, %s)", VERSIONS)
            cursor.executemany('INSERT INTO silver."order" VALUES (%s, %s, %s, %s)', ORDERS)
        connection.execute(f"CREATE TABLE gold.mart_orders AS {_mart('postgres')}")

        def run(sql: str, params: object) -> list[tuple[object, ...]]:
            return list(connection.execute(sql, params).fetchall())  # type: ignore[arg-type]

        yield run
        connection.close()


@pytest.mark.engine("postgres")
@pytest.mark.parametrize("paramstyle", [None, "pyformat"])
@pytest.mark.parametrize("case", list(CASES))
def test_postgres_answers_as_duckdb_does(
    postgres: Run, answers: dict[str, dict[object, Decimal]], case: str, paramstyle: str | None
) -> None:
    assert _rows(postgres, "postgres", case, paramstyle) == answers[case]


# ....................... #
# Trino


def _literal(value: object) -> str:
    """A seed value as a Trino literal: Trino coerces no text to a timestamp,
    a date or a decimal, so each is spelled as its type."""
    if value is None:
        return "NULL"
    if isinstance(value, Decimal):
        return f"DECIMAL '{value}'"
    return f"'{value}'"


@pytest.fixture(scope="module")
def trino_engine() -> Iterator[Run]:
    with TrinoContainer("trinodb/trino:483") as container:
        connection = trino.dbapi.connect(
            host=container.get_container_host_ip(),
            port=int(container.get_exposed_port(8080)),
            user="bloomery",
            catalog="memory",
            schema="default",
        )

        def run(sql: str, params: object) -> list[tuple[object, ...]]:
            cursor = connection.cursor()
            cursor.execute(sql, params)  # type: ignore[arg-type]
            return [tuple(row) for row in cursor.fetchall()]

        for schema in ("silver", "gold"):
            run(f"CREATE SCHEMA IF NOT EXISTS memory.{schema}", None)
        run(
            "CREATE TABLE memory.silver.customer (customer_id varchar, segment varchar, "
            "signed_up_at timestamp(6), valid_from timestamp(6), valid_to timestamp(6))",
            None,
        )
        run(
            'CREATE TABLE memory.silver."order" (order_id varchar, customer_id varchar, '
            "amount decimal(12, 4), order_date date)",
            None,
        )
        run(
            "INSERT INTO memory.silver.customer VALUES "
            + ", ".join(
                f"('{c}', '{s}', TIMESTAMP '{u} 00:00:00', TIMESTAMP '{f} 00:00:00', "
                + (f"TIMESTAMP '{t} 00:00:00')" if t else "NULL)")
                for c, s, u, f, t in VERSIONS
            ),
            None,
        )
        run(
            'INSERT INTO memory.silver."order" VALUES '
            + ", ".join(
                f"('{o}', '{c}', {_literal(a)}, DATE '{d}')" for o, c, a, d in ORDERS
            ),
            None,
        )
        run(f"CREATE TABLE memory.gold.mart_orders AS {_mart('trino')}", None)
        yield run
        connection.close()


@pytest.mark.engine("trino")
@pytest.mark.parametrize("paramstyle", [None, "qmark"])
@pytest.mark.parametrize("case", list(CASES))
def test_trino_answers_as_duckdb_does(
    trino_engine: Run,
    answers: dict[str, dict[object, Decimal]],
    case: str,
    paramstyle: str | None,
) -> None:
    assert _rows(trino_engine, "trino", case, paramstyle) == answers[case]
