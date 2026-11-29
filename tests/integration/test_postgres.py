"""Live integration tests for the disposable PostgreSQL fixture."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from datapilot_mcp.database.connections import ConnectionSpec
from datapilot_mcp.database.manager import DatabaseManager
from datapilot_mcp.database.query_engine import execute_readonly_query
from datapilot_mcp.errors import QueryExecutionError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from datapilot_mcp.config import Settings


@pytest.fixture
def postgres(settings: Settings) -> Iterator[DatabaseManager]:
    port = os.environ.get("DATAPILOT_TEST_POSTGRES_PORT")
    if port is None:
        pytest.skip("requires the disposable PostgreSQL fixture")
    manager = DatabaseManager(settings)
    try:
        manager.connect(
            ConnectionSpec(
                alias="live",
                backend="postgresql",
                host="127.0.0.1",
                port=int(port),
                database="datapilot_ci",
                username="datapilot_ci_reader",
                password_env="DATAPILOT_TEST_POSTGRES_PASSWORD",
            )
        )
        yield manager
    finally:
        manager.dispose_all()


def test_discovers_schema_and_reads_with_bound_parameters(postgres: DatabaseManager) -> None:
    schema = postgres.schema("live")
    table = schema.get("datapilot_ci_items")
    assert table is not None
    assert [column.name for column in table.columns] == ["id", "label"]
    result = execute_readonly_query(
        postgres.engine("live"),
        "SELECT id FROM public.datapilot_ci_items WHERE label = :label",
        parameters={"label": "O'Brien"},
    )
    assert result.rows == [[2]]


def test_reader_has_no_write_grants_and_starts_read_only(postgres: DatabaseManager) -> None:
    with postgres.engine("live").connect() as conn:
        assert conn.exec_driver_sql("SHOW transaction_read_only").scalar_one() == "on"
        grants = conn.exec_driver_sql(
            "SELECT has_table_privilege('public.datapilot_ci_items', 'SELECT'), "
            "has_table_privilege('public.datapilot_ci_items', 'INSERT, UPDATE, DELETE, TRUNCATE')"
        ).one()
    assert tuple(grants) == (True, False)


def test_statement_timeout_cancels_a_query_and_connection_stays_usable(
    postgres: DatabaseManager,
) -> None:
    engine = postgres.engine("live")
    with pytest.raises(QueryExecutionError) as error:
        execute_readonly_query(
            engine, "SELECT COUNT(*) FROM generate_series(1, 1000000)", timeout_seconds=0.001
        )
    assert "statement timeout" in str(error.value)
    assert execute_readonly_query(engine, "SELECT 1").rows == [[1]]
