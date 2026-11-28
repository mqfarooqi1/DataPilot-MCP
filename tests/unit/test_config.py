from __future__ import annotations

from pathlib import Path

import pytest

from datapilot_mcp.config import ENV_PREFIX, Settings, load_settings
from datapilot_mcp.errors import ConfigError


def test_defaults_are_safe() -> None:
    s = Settings()
    assert s.database.readonly is True
    assert s.security.allow_remote_connections is False
    assert s.database.max_rows > 0


def test_toml_overrides_only_what_it_sets(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[database]\nmax_rows = 42\n', encoding="utf-8")
    s = load_settings(cfg)
    assert s.database.max_rows == 42
    assert s.database.readonly is True  # untouched key keeps its default


def test_env_overrides_toml(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text('[database]\nmax_rows = 42\n', encoding="utf-8")
    s = load_settings(cfg, environ={f"{ENV_PREFIX}MAX_ROWS": "7"})
    assert s.database.max_rows == 7


def test_explicit_overrides_win(tmp_path: Path) -> None:
    s = load_settings(
        None,
        overrides={"database": {"max_rows": 5}},
        environ={f"{ENV_PREFIX}MAX_ROWS": "7"},
    )
    assert s.database.max_rows == 5


def test_missing_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_settings(tmp_path / "nope.toml")


def test_bad_toml_is_an_error(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("[database\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_settings(cfg)


def test_bad_boolean_env_is_an_error() -> None:
    with pytest.raises(ConfigError):
        load_settings(None, environ={f"{ENV_PREFIX}READONLY": "perhaps"})


def test_turning_off_readonly_needs_an_explicit_acknowledgement() -> None:
    # Writable mode must be awkward to reach, not a one-liner.
    with pytest.raises(ConfigError):
        load_settings(None, overrides={"database": {"readonly": False}})
