from __future__ import annotations

import time

import pytest

from datapilot_mcp.database.query_engine import execute_readonly_query
from datapilot_mcp.errors import QueryExecutionError, UnsafeQueryError


def test_basic_select(engine) -> None:
    r = execute_readonly_query(engine, "SELECT full_name, salary FROM employees LIMIT 5")
    assert r.columns == ["full_name", "salary"]
    assert r.row_count == 5
    assert r.truncated is False


def test_truncation_is_reported(engine) -> None:
    r = execute_readonly_query(engine, "SELECT * FROM order_lines", max_rows=10)
    assert r.row_count == 10
    assert r.truncated is True
    assert "truncation_note" in r.to_dict()


def test_parameters_are_bound_not_interpolated(engine) -> None:
    evil = "Employee 001'; DROP TABLE employees; --"
    r = execute_readonly_query(
        engine,
        "SELECT COUNT(*) AS n FROM employees WHERE full_name = :name",
        parameters={"name": evil},
    )
    assert r.rows == [[0]]
    still = execute_readonly_query(engine, "SELECT COUNT(*) AS n FROM employees")
    assert still.rows == [[120]]


def test_unsafe_sql_never_executes(engine) -> None:
    with pytest.raises(UnsafeQueryError):
        execute_readonly_query(engine, "DROP TABLE employees")


def test_timeout_interrupts_a_running_query(engine) -> None:
    runaway = (
        "WITH RECURSIVE spin(n) AS ("
        "SELECT 1 UNION ALL SELECT n+1 FROM spin WHERE n < 80000000"
        ") SELECT COUNT(*) FROM spin"
    )
    started = time.perf_counter()
    with pytest.raises(QueryExecutionError):
        execute_readonly_query(engine, runaway, timeout_seconds=1.0)
    assert time.perf_counter() - started < 15


def test_database_errors_are_explained(engine) -> None:
    with pytest.raises(QueryExecutionError) as excinfo:
        execute_readonly_query(engine, "SELECT no_such_column FROM employees")
    assert "no_such_column" in str(excinfo.value)


def test_blobs_are_summarised_not_inlined(engine) -> None:
    r = execute_readonly_query(engine, "SELECT CAST('abc' AS BLOB) AS b")
    assert "bytes" in str(r.rows[0][0])
