"""Read-only must be enforced by the connection, not only by the validator."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from datapilot_mcp.database.connections import (
    ConnectionSpec,
    create_engine_for,
    verify_connection,
)
from datapilot_mcp.errors import ConfigError, ConnectionFailedError

WRITES = [
    "INSERT INTO departments VALUES (99, 'x', 'y', 1)",
    "UPDATE employees SET salary = 0",
    "DELETE FROM employees",
    "DROP TABLE employees",
    "CREATE TABLE evil (x int)",
]


def test_verify_reports_readonly_enforced(engine, demo_db: Path) -> None:
    spec = ConnectionSpec(alias="t", backend="sqlite", database=str(demo_db))
    assert verify_connection(engine, spec)["readonly_enforced"] is True


@pytest.mark.parametrize("statement", WRITES)
def test_writes_are_refused(engine, statement: str) -> None:
    with engine.connect() as conn, pytest.raises(SQLAlchemyError):
        conn.execute(text(statement))
        conn.commit()


def test_attach_is_denied(engine, tmp_path: Path) -> None:
    """ATTACH let a read-only connection write a new file. It must not."""
    target = tmp_path / "escaped.db"
    with engine.connect() as conn, pytest.raises(SQLAlchemyError):
        conn.execute(text(f"ATTACH DATABASE '{target.as_posix()}' AS w"))
    assert not target.exists()


def test_pragma_tampering_is_denied(engine) -> None:
    with engine.connect() as conn, pytest.raises(SQLAlchemyError):
        conn.execute(text("PRAGMA query_only = OFF"))


def test_introspection_still_works_through_the_authorizer(engine) -> None:
    from sqlalchemy import inspect

    insp = inspect(engine)
    assert "employees" in insp.get_table_names()
    assert insp.get_columns("employees")
    assert insp.get_foreign_keys("employees")


def test_data_is_unchanged_after_write_attempts(engine, demo_db: Path) -> None:
    import sqlite3

    for statement in WRITES:
        with engine.connect() as conn:
            try:
                conn.execute(text(statement))
                conn.commit()
            except SQLAlchemyError:
                pass
    with sqlite3.connect(demo_db) as check:
        assert check.execute("SELECT COUNT(*) FROM employees").fetchone()[0] == 120


def test_remote_host_blocked_unless_enabled() -> None:
    spec = ConnectionSpec(
        alias="r", backend="postgresql", database="d",
        host="db.example.com", username="u",
    )
    with pytest.raises(ConfigError):
        create_engine_for(spec, allow_remote=False)


def test_missing_sqlite_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConnectionFailedError):
        create_engine_for(
            ConnectionSpec(alias="x", backend="sqlite", database=str(tmp_path / "no.db"))
        )


def test_readonly_in_memory_is_refused() -> None:
    with pytest.raises(ConfigError):
        create_engine_for(
            ConnectionSpec(alias="m", backend="sqlite", database=":memory:")
        )
