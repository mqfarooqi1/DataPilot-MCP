"""Deterministic, collision-resistant names for generated tools.

MCP tool names are an interface. They must be stable across restarts, or an
agent that learned ``query_sales_2024`` yesterday finds it missing today; they
must be unique, or one table silently shadows another; and they must survive
table names that were never meant to be identifiers.
"""

from __future__ import annotations

import hashlib
import re

#: Conservative across MCP clients: lower-case letters, digits, underscores.
_ILLEGAL = re.compile(r"[^a-z0-9_]+")
_RUNS = re.compile(r"_{2,}")

MAX_NAME_LENGTH = 60


def sanitize(raw: str) -> str:
    """Reduce an arbitrary identifier to a safe tool-name fragment."""
    lowered = raw.strip().lower().replace(".", "_").replace("-", "_").replace(" ", "_")
    cleaned = _RUNS.sub("_", _ILLEGAL.sub("_", lowered)).strip("_")
    if not cleaned:
        return "unnamed"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned


def tool_name(prefix: str, table: str, taken: set[str]) -> str:
    """Build ``prefix_table``, truncated and de-duplicated.

    A collision is resolved with a short hash of the original table name rather
    than a counter, so the same table always gets the same name no matter what
    order discovery happened to return.
    """
    base = f"{sanitize(prefix)}_{sanitize(table)}"
    if len(base) > MAX_NAME_LENGTH:
        digest = hashlib.sha256(table.encode()).hexdigest()[:6]
        base = f"{base[: MAX_NAME_LENGTH - 7]}_{digest}"
    if base not in taken:
        return base
    digest = hashlib.sha256(table.encode()).hexdigest()[:6]
    candidate = f"{base[: MAX_NAME_LENGTH - 7]}_{digest}"
    suffix = 2
    while candidate in taken:
        candidate = f"{base[: MAX_NAME_LENGTH - 9]}_{digest}_{suffix}"
        suffix += 1
    return candidate


def select_tables(
    names: list[str],
    *,
    include: list[str],
    exclude: list[str],
    limit: int,
) -> tuple[list[str], list[str]]:
    """Choose which tables get their own tools.

    Returns the chosen names and the ones left out. Generating a tool per table
    stops helping somewhere around a few dozen: past that the client's tool
    list becomes the problem rather than the solution, so the rest stay
    reachable through the generic tools.
    """
    chosen = [n for n in names if not _matches(n, exclude)]
    if include:
        chosen = [n for n in chosen if _matches(n, include)]
    chosen.sort()
    return chosen[:limit], chosen[limit:]


def _matches(name: str, patterns: list[str]) -> bool:
    from fnmatch import fnmatch

    lowered = name.lower()
    return any(fnmatch(lowered, p.lower()) for p in patterns)
