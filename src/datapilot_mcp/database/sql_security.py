"""Static validation of SQL before it reaches a database.

This module parses SQL into an abstract syntax tree with sqlglot and inspects
the tree. It never pattern-matches the query text to decide whether it is safe,
because comments, string literals, unusual whitespace and dialect quirks all
defeat that approach: ``SELECT/**/1; DROP TABLE t`` and
``SELECT 'delete from t'`` both embarrass a regular expression, in opposite
directions.

This is the second of three layers, not the only one. The database connection
itself is opened read-only (see :mod:`datapilot_mcp.database.connections`),
which is the control that actually holds if this validator has a gap, and the
query engine applies row and time limits on top. A query that reaches a
database is one that all three layers allowed.

A query that cannot be parsed is rejected. Refusing to run what we cannot
inspect is the only safe default.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp

from ..errors import UnsafeQueryError

#: Dialect names understood by sqlglot, keyed by the SQLAlchemy backend name.
DIALECT_BY_BACKEND = {
    "sqlite": "sqlite",
    "postgresql": "postgres",
    "duckdb": "duckdb",
}

#: Node types that mutate data, schema, session state or the filesystem.
#: Resolved by name so that a sqlglot upgrade which drops or renames a class
#: cannot stop the module importing; `FORBIDDEN_NODES` records what resolved.
_FORBIDDEN_NODE_NAMES = (
    "Insert", "Update", "Delete", "Drop", "Create", "Alter", "TruncateTable",
    # SELECT ... INTO creates a table in PostgreSQL, and INTO OUTFILE writes a
    # file in MySQL. Both parse as a Select with an Into child, so the
    # statement-type check alone lets them through.
    "Into", "IntoType",
    "AlterTable", "AlterColumn", "Attach", "Detach", "Grant", "Revoke",
    "Set", "SetItem", "Pragma", "Command", "Transaction", "Commit", "Rollback",
    "Copy", "Merge", "Use", "Call", "Export", "Load", "Vacuum", "Analyze",
    "RenameTable", "AddConstraint", "DropPartition", "Refresh", "Cache",
    "Uncache", "Kill", "Put", "Get", "Fetch", "Lock", "Unlock",
)

FORBIDDEN_NODES: tuple[type[exp.Expression], ...] = tuple(
    node
    for node in (getattr(exp, name, None) for name in _FORBIDDEN_NODE_NAMES)
    if isinstance(node, type) and issubclass(node, exp.Expression)
)

#: Top-level statement types that only read.
_READ_NODE_NAMES = (
    "Select", "Union", "Except", "Intersect", "Subquery", "With", "Values", "Describe",
)

READ_NODES: tuple[type[exp.Expression], ...] = tuple(
    node
    for node in (getattr(exp, name, None) for name in _READ_NODE_NAMES)
    if isinstance(node, type) and issubclass(node, exp.Expression)
)

#: Functions that read or write the filesystem, execute code, reach another
#: host, or exist only to waste wall-clock time. Compared case-insensitively.
FORBIDDEN_FUNCTIONS: frozenset[str] = frozenset(
    {
        # SQLite
        "readfile", "writefile", "load_extension", "edit", "fts3_tokenizer",
        "zipfile", "sqlite_compileoption_used", "sqlite_dbpage",
        # PostgreSQL filesystem and large objects
        "pg_read_file", "pg_read_binary_file", "pg_ls_dir", "pg_stat_file",
        "lo_import", "lo_export", "lo_get", "lo_put",
        # PostgreSQL code execution and remote access
        "dblink", "dblink_exec", "dblink_connect", "pg_execute_server_program",
        "query_to_xml", "xpath",
        # Denial of service
        "pg_sleep", "pg_sleep_for", "pg_sleep_until", "sleep",
        # DuckDB filesystem and extension loading
        "read_csv", "read_csv_auto", "read_parquet", "read_json",
        "read_json_auto", "read_text", "read_blob", "glob", "install", "load",
        "parquet_scan", "csv_scan", "delta_scan", "iceberg_scan",
        # Credential and privilege probing
        "pg_read_all_settings", "current_setting", "set_config",
    }
)


@dataclass(frozen=True)
class ValidationResult:
    """What validation learned about an accepted query."""

    statement_type: str
    tables: tuple[str, ...] = field(default_factory=tuple)
    has_limit: bool = False
    dialect: str | None = None


def _unwrap(expression: exp.Expression) -> exp.Expression:
    """Strip CTE and parenthesis wrappers to find the governed statement."""
    current = expression
    seen = 0
    while seen < 32:
        seen += 1
        if isinstance(current, (exp.With, exp.Subquery)) and current.this is not None:
            current = current.this
        else:
            return current
    return current


def _function_name(node: exp.Expression) -> str | None:
    """The called function's name, for both known and unknown functions."""
    if isinstance(node, exp.Anonymous):
        name = node.name
        return str(name).lower() if name else None
    if isinstance(node, exp.Func):
        # sqlglot models known functions as dedicated classes; sql_names()[0]
        # is the canonical spelling, e.g. "READ_CSV" for ReadCSV.
        try:
            names = type(node).sql_names()
        except Exception:  # pragma: no cover - defensive, sqlglot internal
            return None
        return str(names[0]).lower() if names else None
    return None


def validate_readonly_sql(sql: str, dialect: str | None = None) -> ValidationResult:
    """Parse ``sql`` and confirm it only reads.

    Args:
        sql: A single SQL statement.
        dialect: sqlglot dialect name, e.g. ``"postgres"``. Parsing with the
            right dialect matters: what one dialect treats as a function call
            another treats as a command.

    Returns:
        What was learned about the accepted statement.

    Raises:
        UnsafeQueryError: If the statement is unparseable, is not a single
            statement, mutates anything, or calls a forbidden function. The
            ``reason`` attribute carries a stable code and ``detail`` an
            explanation naming the construct that was refused.
    """
    if not sql or not sql.strip():
        raise UnsafeQueryError("empty", "The query is empty.")

    try:
        statements = sqlglot.parse(sql, read=dialect)
    except Exception as exc:
        raise UnsafeQueryError(
            "unparseable",
            "The query could not be parsed, so it cannot be checked and will "
            f"not be run. Parser reported: {exc}",
        ) from exc

    statements = [s for s in statements if s is not None]
    if not statements:
        raise UnsafeQueryError("empty", "The query contains no statement.")
    if len(statements) > 1:
        raise UnsafeQueryError(
            "multiple_statements",
            f"Only one statement may be submitted at a time; this contained "
            f"{len(statements)}. Send them as separate calls.",
        )

    statement = statements[0]
    governed = _unwrap(statement)

    if not isinstance(governed, READ_NODES):
        raise UnsafeQueryError(
            "not_a_read",
            f"Only read queries are allowed. This is a "
            f"{type(governed).__name__.upper()} statement.",
        )

    for node in statement.walk():
        if isinstance(node, FORBIDDEN_NODES):
            raise UnsafeQueryError(
                "write_statement",
                f"The query contains a {type(node).__name__.upper()} construct, "
                "which can modify data, schema or session state.",
            )
        name = _function_name(node)
        if name is not None and name in FORBIDDEN_FUNCTIONS:
            raise UnsafeQueryError(
                "forbidden_function",
                f"The function {name}() is not permitted: it can reach the "
                "filesystem, another host, or stall the server.",
            )

    tables = tuple(
        sorted(
            {
                table.name
                for table in statement.find_all(exp.Table)
                if isinstance(table.name, str) and table.name
            }
        )
    )
    return ValidationResult(
        statement_type=type(governed).__name__.upper(),
        tables=tables,
        has_limit=statement.find(exp.Limit) is not None,
        dialect=dialect,
    )


def describe_policy() -> dict[str, object]:
    """The policy as data, for a tool that explains why a query was refused."""
    return {
        "single_statement_only": True,
        "allowed_statement_types": sorted(n.__name__.upper() for n in READ_NODES),
        "forbidden_constructs": sorted(n.__name__.upper() for n in FORBIDDEN_NODES),
        "forbidden_functions": sorted(FORBIDDEN_FUNCTIONS),
        "unparseable_queries": "rejected",
        "enforcement_layers": [
            "read-only database connection or role",
            "AST validation (this module)",
            "row and time limits in the query engine",
        ],
    }
