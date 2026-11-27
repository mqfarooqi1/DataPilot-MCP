"""Configuration.

Precedence, lowest to highest: built-in defaults, then a TOML file, then
environment variables, then explicit arguments. Each layer only overrides the
keys it actually sets, so a TOML file that mentions one option leaves the rest
at their defaults.

Secrets are deliberately absent from this tree. A database password is read
from the environment at connection time and is never stored in a config object,
so it cannot be reached by a tool that dumps configuration.
"""

from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .errors import ConfigError

ENV_PREFIX = "DATAPILOT_"


class ServerConfig(BaseModel):
    """Identity and transport of the MCP server itself."""

    name: str = "datapilot-mcp"
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_format: Literal["console", "json"] = "console"


class DatabaseConfig(BaseModel):
    """Limits applied to every database connection and query."""

    readonly: bool = True
    max_rows: int = Field(default=10_000, gt=0)
    query_timeout_seconds: float = Field(default=30.0, gt=0)
    statement_cache_size: int = Field(default=0, ge=0)
    pool_size: int = Field(default=5, gt=0)
    pool_max_overflow: int = Field(default=5, ge=0)
    sample_rows: int = Field(default=10, gt=0)

    @field_validator("readonly")
    @classmethod
    def _warn_on_write_mode(cls, value: bool) -> bool:
        # Writable mode is deliberately awkward to switch on: it is a sharp
        # edge, not a convenience, and nothing in this server needs it.
        if not value and os.environ.get(f"{ENV_PREFIX}I_UNDERSTAND_WRITE_RISK") != "yes":
            raise ValueError(
                "database.readonly=false requires the environment variable "
                f"{ENV_PREFIX}I_UNDERSTAND_WRITE_RISK=yes to be set. This server "
                "is designed around read-only access and its SQL validation "
                "assumes it."
            )
        return value


class ToolExposureConfig(BaseModel):
    """How many generated tools to put in front of an agent.

    A database with a thousand tables would otherwise generate thousands of
    tools and overwhelm the client's tool list, so generation is bounded and
    the generic tools remain available for everything not covered.
    """

    generate_table_tools: bool = True
    max_generated_tables: int = Field(default=40, ge=0)
    include_tables: list[str] = Field(default_factory=list)
    exclude_tables: list[str] = Field(default_factory=list)


class SecurityConfig(BaseModel):
    """Filesystem and connection restrictions."""

    allow_filesystem_export: bool = True
    allowed_export_directory: Path = Path("./data/artifacts")
    allow_remote_connections: bool = False
    max_export_rows: int = Field(default=1_000_000, gt=0)
    max_export_bytes: int = Field(default=256 * 1024 * 1024, gt=0)
    audit_log_enabled: bool = True
    audit_log_path: Path = Path("./data/logs/audit.jsonl")


class AgentsConfig(BaseModel):
    """Multi-agent coordination store."""

    enabled: bool = True
    storage_path: Path = Path("./data/agents.sqlite3")
    workspace_root: Path = Path("./data/workspaces")
    memory_enabled: bool = True
    task_leases_enabled: bool = True
    lease_seconds: int = Field(default=900, gt=0)


class VisualizationConfig(BaseModel):
    """Chart rendering and artifact lifetime."""

    enabled: bool = True
    output_format: Literal["html", "png", "svg"] = "html"
    artifact_ttl_hours: int = Field(default=24, gt=0)
    max_points: int = Field(default=50_000, gt=0)


class Settings(BaseModel):
    """The whole configuration tree."""

    server: ServerConfig = Field(default_factory=ServerConfig)
    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    tools: ToolExposureConfig = Field(default_factory=ToolExposureConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    agents: AgentsConfig = Field(default_factory=AgentsConfig)
    visualization: VisualizationConfig = Field(default_factory=VisualizationConfig)

    def resolved_export_directory(self) -> Path:
        """The export directory as an absolute, resolved path."""
        return self.security.allowed_export_directory.expanduser().resolve()


_ENV_MAP: dict[str, tuple[str, str, type]] = {
    "TRANSPORT": ("server", "transport", str),
    "HOST": ("server", "host", str),
    "PORT": ("server", "port", int),
    "LOG_LEVEL": ("server", "log_level", str),
    "LOG_FORMAT": ("server", "log_format", str),
    "READONLY": ("database", "readonly", bool),
    "MAX_ROWS": ("database", "max_rows", int),
    "QUERY_TIMEOUT_SECONDS": ("database", "query_timeout_seconds", float),
    "GENERATE_TABLE_TOOLS": ("tools", "generate_table_tools", bool),
    "MAX_GENERATED_TABLES": ("tools", "max_generated_tables", int),
    "ALLOW_FILESYSTEM_EXPORT": ("security", "allow_filesystem_export", bool),
    "ALLOWED_EXPORT_DIRECTORY": ("security", "allowed_export_directory", str),
    "ALLOW_REMOTE_CONNECTIONS": ("security", "allow_remote_connections", bool),
    "AGENTS_STORAGE_PATH": ("agents", "storage_path", str),
    "WORKSPACE_ROOT": ("agents", "workspace_root", str),
}


def _coerce(raw: str, kind: type) -> Any:
    if kind is bool:
        lowered = raw.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
        raise ConfigError(f"expected a boolean, got {raw!r}")
    return kind(raw)


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def env_overrides(environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Read ``DATAPILOT_*`` variables into a partial settings mapping."""
    source = os.environ if environ is None else environ
    out: dict[str, Any] = {}
    for suffix, (section, key, kind) in _ENV_MAP.items():
        raw = source.get(f"{ENV_PREFIX}{suffix}")
        if raw is None:
            continue
        try:
            out.setdefault(section, {})[key] = _coerce(raw, kind)
        except (ValueError, ConfigError) as exc:
            raise ConfigError(f"{ENV_PREFIX}{suffix}: {exc}") from exc
    return out


def load_settings(
    config_file: Path | None = None,
    overrides: dict[str, Any] | None = None,
    environ: dict[str, str] | None = None,
) -> Settings:
    """Build settings from defaults, a TOML file, the environment and arguments."""
    data: dict[str, Any] = {}

    if config_file is not None:
        path = Path(config_file).expanduser()
        if not path.is_file():
            raise ConfigError(f"configuration file not found: {path}")
        try:
            with path.open("rb") as handle:
                data = _deep_merge(data, tomllib.load(handle))
        except tomllib.TOMLDecodeError as exc:
            raise ConfigError(f"{path} is not valid TOML: {exc}") from exc

    data = _deep_merge(data, env_overrides(environ))
    if overrides:
        data = _deep_merge(data, overrides)

    try:
        return Settings.model_validate(data)
    except Exception as exc:  # pydantic ValidationError and our own ValueErrors
        raise ConfigError(f"invalid configuration: {exc}") from exc
