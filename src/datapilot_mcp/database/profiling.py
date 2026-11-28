"""Column and table profiling computed in the database.

Every statistic here is produced by an aggregate query, not by fetching rows
into Python. That is the difference between profiling a table of fifty rows and
profiling one of fifty million: the work happens where the data already is, and
memory use does not grow with the table.

Identifiers are quoted with the dialect's own preparer. They cannot be bound
parameters, so they are interpolated, but they come from the catalogue rather
than from a caller.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from ..logging_config import get_logger
from .schema_registry import TableInfo

log = get_logger(__name__)

#: Type names that support numeric aggregates, matched case-insensitively as
#: substrings because dialects spell them differently (INT4, BIGINT, NUMERIC).
_NUMERIC_HINTS = ("int", "numeric", "decimal", "real", "double", "float", "money")
_TEMPORAL_HINTS = ("date", "time", "timestamp")


def _is_numeric(type_name: str) -> bool:
    lowered = type_name.lower()
    return any(h in lowered for h in _NUMERIC_HINTS) and "interval" not in lowered


def _is_temporal(type_name: str) -> bool:
    return any(h in type_name.lower() for h in _TEMPORAL_HINTS)


@dataclass
class ColumnProfile:
    """Statistics for one column."""

    name: str
    type: str
    kind: str  # numeric | temporal | categorical
    null_count: int = 0
    null_fraction: float = 0.0
    distinct_count: int | None = None
    minimum: Any = None
    maximum: Any = None
    mean: float | None = None
    stddev: float | None = None
    top_values: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "column": self.name,
            "type": self.type,
            "kind": self.kind,
            "null_count": self.null_count,
            "null_fraction": round(self.null_fraction, 4),
            "distinct_count": self.distinct_count,
        }
        if self.minimum is not None or self.maximum is not None:
            out["minimum"] = self.minimum
            out["maximum"] = self.maximum
        if self.mean is not None:
            out["mean"] = self.mean
            out["stddev"] = self.stddev
        if self.top_values:
            out["most_common"] = self.top_values
        if self.notes:
            out["notes"] = self.notes
        return out


def _scalar_row(engine: Engine, sql: str, params: dict[str, Any] | None = None) -> Any:
    with engine.connect() as conn:
        return conn.execute(text(sql), params or {}).one_or_none()


def profile_column(
    engine: Engine,
    table: TableInfo,
    column_name: str,
    column_type: str,
    *,
    row_count: int | None,
    top_k: int = 5,
    distinct_limit: int = 50_000,
) -> ColumnProfile:
    """Profile one column with a small number of aggregate queries."""
    quoter = engine.dialect.identifier_preparer
    tbl = quoter.quote(table.name)
    if table.schema:
        tbl = f"{quoter.quote(table.schema)}.{tbl}"
    col = quoter.quote(column_name)

    kind = "numeric" if _is_numeric(column_type) else (
        "temporal" if _is_temporal(column_type) else "categorical"
    )
    profile = ColumnProfile(name=column_name, type=column_type, kind=kind)

    # One pass for the universal statistics.
    try:
        base = _scalar_row(
            engine,
            f"select count(*) as n, count({col}) as non_null, "  # noqa: S608
            f"count(distinct {col}) as distinct_n from {tbl}",
        )
    except SQLAlchemyError as exc:
        profile.notes.append(f"statistics unavailable ({type(exc).__name__})")
        return profile

    total = int(base.n or 0)
    non_null = int(base.non_null or 0)
    profile.null_count = total - non_null
    profile.null_fraction = (profile.null_count / total) if total else 0.0
    profile.distinct_count = int(base.distinct_n or 0)

    if profile.distinct_count == total and total > 0:
        profile.notes.append("values are unique across every row: a key candidate")
    if non_null == 0 and total > 0:
        profile.notes.append("every value is null")
        return profile

    if kind == "numeric":
        try:
            stats = _scalar_row(
                engine,
                f"select min({col}) as lo, max({col}) as hi, avg({col}) as mu from {tbl}",  # noqa: S608
            )
            profile.minimum = _plain(stats.lo)
            profile.maximum = _plain(stats.hi)
            profile.mean = _as_float(stats.mu)
            profile.stddev = _stddev(engine, tbl, col)
        except SQLAlchemyError as exc:
            profile.notes.append(f"numeric statistics unavailable ({type(exc).__name__})")
    elif kind == "temporal":
        try:
            stats = _scalar_row(
                engine, f"select min({col}) as lo, max({col}) as hi from {tbl}"  # noqa: S608
            )
            profile.minimum = _plain(stats.lo)
            profile.maximum = _plain(stats.hi)
        except SQLAlchemyError as exc:
            profile.notes.append(f"range unavailable ({type(exc).__name__})")

    # Frequencies only make sense when the column repeats itself. A column with
    # one distinct value per row has no "most common" value worth reporting.
    if profile.distinct_count and profile.distinct_count <= distinct_limit and (
        profile.distinct_count < max(total, 1)
    ):
        try:
            with engine.connect() as conn:
                rows = conn.execute(
                    text(
                        f"select {col} as value, count(*) as n from {tbl} "  # noqa: S608
                        f"where {col} is not null group by {col} "
                        f"order by n desc limit {int(top_k)}"
                    )
                ).fetchall()
            profile.top_values = [
                {
                    "value": _plain(r.value),
                    "count": int(r.n),
                    "fraction": round(int(r.n) / total, 4) if total else 0.0,
                }
                for r in rows
            ]
        except SQLAlchemyError as exc:
            profile.notes.append(f"frequencies unavailable ({type(exc).__name__})")

    return profile


def _stddev(engine: Engine, tbl: str, col: str) -> float | None:
    """Standard deviation, computed from moments where the dialect lacks it.

    SQLite ships no stddev aggregate, so it is derived from
    ``avg(x*x) - avg(x)^2``. That form loses precision on large values, which
    is acceptable for a profile but would not be for inference.
    """
    for sql in (
        f"select stddev_samp({col}) as s from {tbl}",  # noqa: S608
        f"select (avg(1.0*{col}*{col}) - avg(1.0*{col})*avg(1.0*{col})) as s from {tbl}",  # noqa: S608
    ):
        try:
            row = _scalar_row(engine, sql)
        except SQLAlchemyError:
            continue
        value = _as_float(row.s if row else None)
        if value is None:
            return None
        if sql.startswith("select stddev"):
            return value
        return round(value**0.5, 6) if value >= 0 else None
    return None


def _as_float(value: Any) -> float | None:
    try:
        return round(float(value), 6) if value is not None else None
    except (TypeError, ValueError):
        return None


def _plain(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f"<{len(bytes(value))} bytes>"
    return str(value)


def profile_table(
    engine: Engine,
    table: TableInfo,
    *,
    columns: list[str] | None = None,
    top_k: int = 5,
) -> dict[str, Any]:
    """Profile a table column by column, and report what looks wrong.

    Args:
        engine: Read-only engine.
        table: Discovered table metadata.
        columns: Restrict to these columns. Profiling a very wide table runs a
            handful of queries per column, so narrowing is often worthwhile.
        top_k: How many frequent values to report per column.
    """
    selected = [
        c for c in table.columns if columns is None or c.name in set(columns)
    ]
    if columns:
        unknown = sorted(set(columns) - {c.name for c in table.columns})
        if unknown:
            raise ValueError(
                f"{table.qualified_name} has no column(s): {', '.join(unknown)}. "
                f"Available: {', '.join(table.column_names())}"
            )

    profiles = [
        profile_column(
            engine,
            table,
            c.name,
            c.type,
            row_count=table.approx_row_count,
            top_k=top_k,
        )
        for c in selected
    ]
    return {
        "table": table.qualified_name,
        "row_count": table.approx_row_count,
        "row_count_source": table.row_count_source,
        "column_count": len(table.columns),
        "profiled_columns": len(profiles),
        "columns": [p.to_dict() for p in profiles],
        "quality_findings": detect_quality_issues(table, profiles),
    }


def detect_quality_issues(
    table: TableInfo, profiles: list[ColumnProfile]
) -> list[dict[str, Any]]:
    """Flag the problems a profile makes visible.

    Each finding names the evidence behind it so that an agent can repeat the
    check rather than taking the verdict on trust.
    """
    findings: list[dict[str, Any]] = []

    for p in profiles:
        if p.null_fraction >= 0.5:
            findings.append(
                {
                    "severity": "warning" if p.null_fraction < 0.95 else "high",
                    "column": p.name,
                    "issue": "mostly null",
                    "evidence": f"{p.null_count} of the rows are null "
                    f"({p.null_fraction:.1%})",
                }
            )
        if p.distinct_count == 1 and p.null_count == 0:
            findings.append(
                {
                    "severity": "info",
                    "column": p.name,
                    "issue": "constant",
                    "evidence": "every row holds the same value, so the column "
                    "carries no information",
                }
            )
        if p.kind == "numeric" and p.minimum is not None and p.maximum is not None:
            try:
                if float(p.minimum) == float(p.maximum):
                    findings.append(
                        {
                            "severity": "info",
                            "column": p.name,
                            "issue": "no variation",
                            "evidence": f"minimum and maximum are both {p.minimum}",
                        }
                    )
            except (TypeError, ValueError):
                pass

    if not table.primary_key:
        findings.append(
            {
                "severity": "warning",
                "column": None,
                "issue": "no primary key",
                "evidence": "the table declares no primary key, so rows cannot be "
                "addressed uniquely and duplicates cannot be prevented",
            }
        )

    nullable_fks = [
        fk for fk in table.foreign_keys
        for col in fk.columns
        if any(c.name == col and c.nullable for c in table.columns)
    ]
    if nullable_fks:
        findings.append(
            {
                "severity": "info",
                "column": None,
                "issue": "nullable foreign key",
                "evidence": "rows may reference nothing: "
                + ", ".join(sorted({c for fk in nullable_fks for c in fk.columns})),
            }
        )
    return findings
