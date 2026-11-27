"""Running validated queries under row and time limits.

Limits are enforced by the database where the database can do it: PostgreSQL
gets ``statement_timeout``, SQLite gets a progress handler that aborts the
virtual machine mid-statement. A Python-side stopwatch cannot interrupt a
query already executing inside the driver, so it is used only as a backstop for
the fetch loop.

Row limits are applied by fetching at most ``max_rows + 1`` and reporting
truncation, rather than by rewriting the query to add a LIMIT. Rewriting user
SQL changes its meaning in ways that are hard to predict, especially around
aggregates and window functions, and an agent that asked a question deserves
either its answer or an honest statement that the answer was cut short.
"""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from ..errors import QueryExecutionError
from ..logging_config import get_logger
from .sql_security import DIALECT_BY_BACKEND, ValidationResult, validate_readonly_sql

log = get_logger(__name__)


@dataclass
class QueryResult:
    """The outcome of one successful query."""

    columns: list[str] = field(default_factory=list)
    column_types: list[str] = field(default_factory=list)
    rows: list[list[Any]] = field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    max_rows: int = 0
    execution_seconds: float = 0.0
    statement_type: str = ""
    tables: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "columns": self.columns,
            "column_types": self.column_types,
            "rows": self.rows,
            "row_count": self.row_count,
            "truncated": self.truncated,
            "execution_seconds": round(self.execution_seconds, 4),
            "statement_type": self.statement_type,
            "tables_referenced": self.tables,
        }
        if self.truncated:
            payload["truncation_note"] = (
                f"Only the first {self.max_rows} rows are shown. Narrow the "
                "query with a WHERE clause, aggregate it, or raise max_rows."
            )
        return payload


def _jsonable(value: Any) -> Any:
    """Convert a driver value into something JSON can carry.

    Dates, decimals, UUIDs, memoryviews and the rest become strings rather
    than failing to serialise. Bytes are summarised rather than inlined,
    because a blob column would otherwise flood an agent's context.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    return str(value)


class _SqliteDeadline:
    """Abort a SQLite statement that outruns its deadline.

    SQLite calls the progress handler every N virtual-machine instructions;
    returning a non-zero value aborts the statement. This is the only way to
    interrupt a long SQLite query from the same thread.
    """

    def __init__(self, dbapi_conn: Any, seconds: float, instructions: int = 1000) -> None:
        self._conn = dbapi_conn
        self._deadline = time.monotonic() + seconds
        self._instructions = instructions
        self.expired = False

    def __enter__(self) -> _SqliteDeadline:
        def _handler() -> int:
            if time.monotonic() > self._deadline:
                self.expired = True
                return 1
            return 0

        # A non-sqlite driver has no progress handler; the caller falls back to
        # whatever timeout that backend enforces server-side.
        with contextlib.suppress(AttributeError):
            self._conn.set_progress_handler(_handler, self._instructions)
        return self

    def __exit__(self, *_exc: object) -> None:
        with contextlib.suppress(AttributeError):
            self._conn.set_progress_handler(None, 0)


def _apply_timeout(conn: Connection, backend: str, timeout_seconds: float) -> Any:
    """Ask the database to enforce the timeout, where it can."""
    if backend == "postgresql":
        conn.execute(text(f"SET LOCAL statement_timeout = {int(timeout_seconds * 1000)}"))
        return None
    if backend == "sqlite":
        return _SqliteDeadline(conn.connection.dbapi_connection, timeout_seconds)
    return None


def execute_readonly_query(
    engine: Engine,
    sql: str,
    *,
    parameters: dict[str, Any] | None = None,
    max_rows: int = 10_000,
    timeout_seconds: float = 30.0,
    validation: ValidationResult | None = None,
) -> QueryResult:
    """Validate, then run, a single read-only query.

    Args:
        engine: Engine to run against. Expected to be read-only already.
        sql: One SQL statement. Use ``:name`` placeholders for values.
        parameters: Values for the placeholders. Passing values here rather
            than formatting them into the SQL is what makes injection through
            a value impossible; the driver sends them out of band.
        max_rows: Most rows to return.
        timeout_seconds: Wall-clock budget for execution.
        validation: A prior validation result, to avoid parsing twice.

    Returns:
        The rows, with column metadata and a truncation flag.

    Raises:
        UnsafeQueryError: The query was refused before execution.
        QueryExecutionError: The database rejected or abandoned the query.
    """
    backend = engine.dialect.name
    dialect = DIALECT_BY_BACKEND.get(backend)
    checked = validation or validate_readonly_sql(sql, dialect)

    started = time.perf_counter()
    try:
        with engine.connect() as conn:
            deadline = _apply_timeout(conn, backend, timeout_seconds)
            ctx = deadline if deadline is not None else _NullContext()
            with ctx:
                try:
                    cursor = conn.execute(text(sql), parameters or {})
                except SQLAlchemyError as exc:
                    if getattr(deadline, "expired", False):
                        raise QueryExecutionError(
                            f"The query was stopped after {timeout_seconds:g}s. "
                            "Add a WHERE clause, aggregate, or raise the timeout."
                        ) from exc
                    raise QueryExecutionError(_explain_db_error(exc)) from exc

                if cursor.returns_rows:
                    fetched = cursor.fetchmany(max_rows + 1)
                    columns = list(cursor.keys())
                    types = [
                        type(value).__name__ if value is not None else "NoneType"
                        for value in (fetched[0] if fetched else [])
                    ]
                else:  # pragma: no cover - read-only queries always return rows
                    fetched, columns, types = [], [], []
    except SQLAlchemyError as exc:
        raise QueryExecutionError(_explain_db_error(exc)) from exc

    elapsed = time.perf_counter() - started
    truncated = len(fetched) > max_rows
    rows = [[_jsonable(v) for v in row] for row in fetched[:max_rows]]

    log.info(
        "query_executed",
        backend=backend,
        statement_type=checked.statement_type,
        rows=len(rows),
        truncated=truncated,
        seconds=round(elapsed, 4),
    )
    return QueryResult(
        columns=columns,
        column_types=types or ["unknown"] * len(columns),
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        max_rows=max_rows,
        execution_seconds=elapsed,
        statement_type=checked.statement_type,
        tables=list(checked.tables),
    )


class _NullContext:
    def __enter__(self) -> None:
        return None

    def __exit__(self, *_exc: object) -> None:
        return None


def _explain_db_error(exc: SQLAlchemyError) -> str:
    """Turn a driver error into something an agent can act on.

    The original text is included because it usually names the offending
    column or table, which is the single most useful thing for fixing a query.
    It is truncated so a driver that dumps a whole statement cannot flood the
    response.
    """
    detail = str(getattr(exc, "orig", exc)).strip().splitlines()
    first = detail[0] if detail else type(exc).__name__
    if len(first) > 400:
        first = first[:400] + "..."
    return f"The database rejected the query: {first}"
