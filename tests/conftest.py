"""Shared fixtures.

The demo database is built once per test session and reused read-only, which
keeps the suite fast and means every test sees the same data.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))

from sample_database import build  # noqa: E402


@pytest.fixture(scope="session")
def demo_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build(tmp_path_factory.mktemp("db") / "demo.sqlite3")


@pytest.fixture(scope="session")
def settings():
    from datapilot_mcp.config import load_settings

    return load_settings()


@pytest.fixture
def engine(demo_db: Path):
    from datapilot_mcp.database.connections import ConnectionSpec, create_engine_for

    eng = create_engine_for(
        ConnectionSpec(alias="t", backend="sqlite", database=str(demo_db))
    )
    yield eng
    eng.dispose()


@pytest.fixture
def manager(demo_db: Path, settings):
    from datapilot_mcp.database.connections import ConnectionSpec
    from datapilot_mcp.database.manager import DatabaseManager

    mgr = DatabaseManager(settings)
    mgr.connect(ConnectionSpec(alias="demo", backend="sqlite", database=str(demo_db)))
    yield mgr
    mgr.dispose_all()
