"""Schema discovery and the cached registry built from it.

Introspection goes through SQLAlchemy's ``Inspector``, which speaks each
backend's catalogue for us. Results are cached because an agent asks about the
schema constantly and a catalogue query is not free, and refreshable because a
cache that cannot be invalidated is a bug waiting for a migration.

Row counts are deliberately approximate. ``SELECT count(*)`` on a large table
is a table scan, and an agent asking "how big is this" does not want to pay
for an exact answer. The source of each estimate is reported alongside it so
nobody mistakes a statistics estimate for a fact.
"""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import Engine, inspect, text
from sqlalchemy.exc import SQLAlchemyError

from ..logging_config import get_logger

log = get_logger(__name__)


@dataclass(frozen=True)
class ColumnInfo:
    name: str
    type: str
    nullable: bool
    primary_key: bool = False
    default: str | None = None
    comment: str | None = None
    autoincrement: bool = False


@dataclass(frozen=True)
class ForeignKeyInfo:
    columns: tuple[str, ...]
    referred_table: str
    referred_columns: tuple[str, ...]
    referred_schema: str | None = None
    name: str | None = None


@dataclass(frozen=True)
class IndexInfo:
    name: str
    columns: tuple[str, ...]
    unique: bool


@dataclass(frozen=True)
class TableInfo:
    """Everything discovered about one table or view."""

    name: str
    schema: str | None
    kind: str  # "table" or "view"
    columns: tuple[ColumnInfo, ...]
    primary_key: tuple[str, ...] = field(default_factory=tuple)
    foreign_keys: tuple[ForeignKeyInfo, ...] = field(default_factory=tuple)
    indexes: tuple[IndexInfo, ...] = field(default_factory=tuple)
    unique_constraints: tuple[tuple[str, ...], ...] = field(default_factory=tuple)
    comment: str | None = None
    approx_row_count: int | None = None
    row_count_source: str = "unknown"

    @property
    def qualified_name(self) -> str:
        return f"{self.schema}.{self.name}" if self.schema else self.name

    def column_names(self) -> tuple[str, ...]:
        return tuple(c.name for c in self.columns)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def summary_line(self) -> str:
        """One-line description used inside generated tool descriptions."""
        cols = ", ".join(f"{c.name} ({c.type})" for c in self.columns)
        size = (
            f"~{self.approx_row_count:,} rows"
            if self.approx_row_count is not None
            else "row count unknown"
        )
        return f"{self.qualified_name} [{self.kind}, {size}]: {cols}"


@dataclass
class DatabaseSchema:
    """The whole discovered schema for one connection."""

    alias: str
    backend: str
    tables: dict[str, TableInfo] = field(default_factory=dict)
    discovered_at: float = 0.0
    discovery_seconds: float = 0.0
    truncated: bool = False

    def table_names(self) -> list[str]:
        return sorted(self.tables)

    def get(self, name: str) -> TableInfo | None:
        if name in self.tables:
            return self.tables[name]
        lowered = name.lower()
        for key, value in self.tables.items():
            if key.lower() == lowered:
                return value
        return None

    def relationships(self) -> list[dict[str, Any]]:
        """Foreign keys flattened into edges, for a relationship overview."""
        edges: list[dict[str, Any]] = []
        for table in self.tables.values():
            for fk in table.foreign_keys:
                edges.append(
                    {
                        "from_table": table.qualified_name,
                        "from_columns": list(fk.columns),
                        "to_table": fk.referred_table,
                        "to_columns": list(fk.referred_columns),
                        "constraint": fk.name,
                    }
                )
        return edges

    def overview(self) -> dict[str, Any]:
        total_rows = sum(
            t.approx_row_count or 0 for t in self.tables.values()
        )
        return {
            "alias": self.alias,
            "backend": self.backend,
            "table_count": sum(1 for t in self.tables.values() if t.kind == "table"),
            "view_count": sum(1 for t in self.tables.values() if t.kind == "view"),
            "column_count": sum(len(t.columns) for t in self.tables.values()),
            "relationship_count": len(self.relationships()),
            "approx_total_rows": total_rows,
            "largest_tables": [
                {"table": t.qualified_name, "approx_rows": t.approx_row_count}
                for t in sorted(
                    self.tables.values(),
                    key=lambda t: t.approx_row_count or -1,
                    reverse=True,
                )[:10]
            ],
            "discovery_seconds": round(self.discovery_seconds, 3),
            "truncated": self.truncated,
        }


def _approx_row_count(engine: Engine, table: str, schema: str | None) -> tuple[int | None, str]:
    """Estimate a table's size without scanning it where possible."""
    backend = engine.dialect.name
    try:
        with engine.connect() as conn:
            if backend == "postgresql":
                target = f"{schema}.{table}" if schema else table
                value = conn.execute(
                    text("select reltuples::bigint from pg_class where oid = to_regclass(:t)"),
                    {"t": target},
                ).scalar()
                if value is not None and value >= 0:
                    return int(value), "pg_class.reltuples (estimate)"
                return None, "unavailable"
            # SQLite keeps no row statistics, so an exact count is the only
            # option. It is a scan, which is why it is bounded by the caller.
            # A table name cannot be a bound parameter, so it is interpolated.
            # It is passed through the dialect's own identifier quoter first,
            # and the name itself came from the catalogue rather than from a
            # caller, so it is not attacker-controlled.
            quoted = engine.dialect.identifier_preparer.quote(table)
            value = conn.execute(text(f"select count(*) from {quoted}")).scalar()  # noqa: S608
            return (int(value) if value is not None else None), "count(*) (exact)"
    except SQLAlchemyError as exc:
        log.debug("row_count_failed", table=table, error=type(exc).__name__)
        return None, "unavailable"


def discover_schema(
    engine: Engine,
    alias: str,
    *,
    schemas: list[str] | None = None,
    include_row_counts: bool = True,
    row_count_table_limit: int = 200,
    max_tables: int = 2000,
) -> DatabaseSchema:
    """Introspect ``engine`` and return a :class:`DatabaseSchema`.

    Args:
        engine: A connected engine.
        alias: Connection alias, carried through for reporting.
        schemas: Schemas to inspect. Defaults to the default schema only,
            because reflecting every schema on a large PostgreSQL instance is
            slow and usually not what was wanted.
        include_row_counts: Estimate table sizes.
        row_count_table_limit: Stop estimating after this many tables. On
            SQLite each estimate is a full scan, so an unbounded sweep over a
            wide database would be the slowest thing this server ever does.
        max_tables: Stop discovery after this many tables and set
            ``truncated``.
    """
    started = time.perf_counter()
    inspector = inspect(engine)
    backend = engine.dialect.name

    target_schemas: list[str | None] = list(schemas) if schemas else [None]

    schema_obj = DatabaseSchema(alias=alias, backend=backend)
    counted = 0

    for schema in target_schemas:
        try:
            table_names = inspector.get_table_names(schema=schema)
            view_names = inspector.get_view_names(schema=schema)
        except SQLAlchemyError as exc:
            log.warning("introspection_failed", schema=schema, error=type(exc).__name__)
            continue

        for kind, names in (("table", table_names), ("view", view_names)):
            for name in names:
                if len(schema_obj.tables) >= max_tables:
                    schema_obj.truncated = True
                    break
                info = _describe_one(
                    inspector,
                    engine,
                    name=name,
                    schema=schema,
                    kind=kind,
                    include_row_count=(
                        include_row_counts and counted < row_count_table_limit
                    ),
                )
                if info.approx_row_count is not None:
                    counted += 1
                schema_obj.tables[info.qualified_name] = info

    schema_obj.discovered_at = time.time()
    schema_obj.discovery_seconds = time.perf_counter() - started
    log.info(
        "schema_discovered",
        alias=alias,
        tables=len(schema_obj.tables),
        seconds=round(schema_obj.discovery_seconds, 3),
        truncated=schema_obj.truncated,
    )
    return schema_obj


def _describe_one(
    inspector: Any,
    engine: Engine,
    *,
    name: str,
    schema: str | None,
    kind: str,
    include_row_count: bool,
) -> TableInfo:
    """Describe a single table, tolerating partial introspection failures.

    A view whose definition no longer resolves, or a table the role cannot
    read, should not abort discovery of everything else.
    """

    def _safe(fn: Any, default: Any) -> Any:
        # NotImplementedError matters as much as SQLAlchemyError here: a
        # dialect raises it for catalogue features it does not have, and
        # SQLite raises it for table comments on every single table.
        try:
            return fn()
        except (SQLAlchemyError, NotImplementedError) as exc:
            log.debug("introspect_part_failed", table=name, error=type(exc).__name__)
            return default

    raw_columns = _safe(lambda: inspector.get_columns(name, schema=schema), [])
    pk = _safe(lambda: inspector.get_pk_constraint(name, schema=schema), {}) or {}
    pk_cols = tuple(pk.get("constrained_columns") or ())
    raw_fks = _safe(lambda: inspector.get_foreign_keys(name, schema=schema), []) or []
    raw_idx = _safe(lambda: inspector.get_indexes(name, schema=schema), []) or []
    raw_uq = _safe(lambda: inspector.get_unique_constraints(name, schema=schema), []) or []
    comment = (_safe(lambda: inspector.get_table_comment(name, schema=schema), {}) or {}).get(
        "text"
    )

    columns = tuple(
        ColumnInfo(
            name=str(col.get("name")),
            type=str(col.get("type")),
            nullable=bool(col.get("nullable", True)),
            primary_key=str(col.get("name")) in pk_cols,
            default=None if col.get("default") is None else str(col.get("default")),
            comment=col.get("comment"),
            autoincrement=bool(col.get("autoincrement") or False),
        )
        for col in raw_columns
    )

    row_count: int | None = None
    source = "not requested"
    if include_row_count and kind == "table":
        row_count, source = _approx_row_count(engine, name, schema)

    return TableInfo(
        name=name,
        schema=schema,
        kind=kind,
        columns=columns,
        primary_key=pk_cols,
        foreign_keys=tuple(
            ForeignKeyInfo(
                columns=tuple(fk.get("constrained_columns") or ()),
                referred_table=str(fk.get("referred_table")),
                referred_columns=tuple(fk.get("referred_columns") or ()),
                referred_schema=fk.get("referred_schema"),
                name=fk.get("name"),
            )
            for fk in raw_fks
        ),
        indexes=tuple(
            IndexInfo(
                name=str(ix.get("name")),
                columns=tuple(c for c in (ix.get("column_names") or ()) if c),
                unique=bool(ix.get("unique")),
            )
            for ix in raw_idx
        ),
        unique_constraints=tuple(
            tuple(uq.get("column_names") or ()) for uq in raw_uq
        ),
        comment=comment,
        approx_row_count=row_count,
        row_count_source=source,
    )
