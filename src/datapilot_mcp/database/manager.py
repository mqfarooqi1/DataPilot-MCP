"""The registry of live connections and their discovered schemas."""

from __future__ import annotations

import threading
from typing import Any

from sqlalchemy import Engine

from ..config import Settings
from ..errors import ConnectionNotFoundError, SchemaNotDiscoveredError
from ..logging_config import get_logger
from .connections import ConnectionSpec, create_engine_for, verify_connection
from .schema_registry import DatabaseSchema, discover_schema

log = get_logger(__name__)


class DatabaseManager:
    """Owns engines and schemas, keyed by connection alias.

    Guarded by a lock because MCP tool calls can arrive concurrently and
    connecting, refreshing and closing all mutate the same dictionaries.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engines: dict[str, Engine] = {}
        self._specs: dict[str, ConnectionSpec] = {}
        self._schemas: dict[str, DatabaseSchema] = {}
        self._lock = threading.RLock()

    @property
    def settings(self) -> Settings:
        return self._settings

    def aliases(self) -> list[str]:
        with self._lock:
            return sorted(self._engines)

    def connect(self, spec: ConnectionSpec, *, discover: bool = True) -> dict[str, Any]:
        """Open ``spec``, verify it, and optionally discover its schema."""
        db = self._settings.database
        engine = create_engine_for(
            spec,
            allow_remote=self._settings.security.allow_remote_connections,
            pool_size=db.pool_size,
            max_overflow=db.pool_max_overflow,
        )
        info = verify_connection(engine, spec)

        with self._lock:
            old = self._engines.get(spec.alias)
            self._engines[spec.alias] = engine
            self._specs[spec.alias] = spec
            self._schemas.pop(spec.alias, None)
        if old is not None:
            old.dispose()

        if discover:
            info["schema"] = self.refresh_schema(spec.alias)["overview"]
        return info

    def disconnect(self, alias: str) -> None:
        with self._lock:
            engine = self._engines.pop(alias, None)
            self._specs.pop(alias, None)
            self._schemas.pop(alias, None)
        if engine is None:
            raise ConnectionNotFoundError(_unknown(alias, []))
        engine.dispose()
        log.info("connection_closed", alias=alias)

    def engine(self, alias: str) -> Engine:
        with self._lock:
            engine = self._engines.get(alias)
            known = sorted(self._engines)
        if engine is None:
            raise ConnectionNotFoundError(_unknown(alias, known))
        return engine

    def spec(self, alias: str) -> ConnectionSpec:
        with self._lock:
            spec = self._specs.get(alias)
            known = sorted(self._specs)
        if spec is None:
            raise ConnectionNotFoundError(_unknown(alias, known))
        return spec

    def schema(self, alias: str) -> DatabaseSchema:
        with self._lock:
            schema = self._schemas.get(alias)
        if schema is None:
            if alias not in self.aliases():
                raise ConnectionNotFoundError(_unknown(alias, self.aliases()))
            raise SchemaNotDiscoveredError(
                f"the schema of {alias!r} has not been discovered yet; call "
                "refresh_schema first."
            )
        return schema

    def refresh_schema(self, alias: str, *, schemas: list[str] | None = None) -> dict[str, Any]:
        """Re-run discovery and replace the cached schema."""
        engine = self.engine(alias)
        discovered = discover_schema(
            engine,
            alias,
            schemas=schemas,
            include_row_counts=True,
        )
        with self._lock:
            self._schemas[alias] = discovered
        return {"alias": alias, "overview": discovered.overview()}

    def default_alias(self) -> str:
        """The alias to use when a tool call omits one.

        With exactly one connection this is unambiguous. With several, the
        caller must say which, because guessing would silently query the wrong
        database.
        """
        known = self.aliases()
        if not known:
            raise ConnectionNotFoundError(
                "no database is connected. Call connect_database first."
            )
        if len(known) > 1:
            raise ConnectionNotFoundError(
                f"several databases are connected ({', '.join(known)}); pass "
                "the connection alias explicitly."
            )
        return known[0]

    def resolve(self, alias: str | None) -> str:
        return alias if alias else self.default_alias()

    def dispose_all(self) -> None:
        with self._lock:
            engines = list(self._engines.values())
            self._engines.clear()
            self._specs.clear()
            self._schemas.clear()
        for engine in engines:
            engine.dispose()


def _unknown(alias: str, known: list[str]) -> str:
    if known:
        return f"no connection named {alias!r}. Connected: {', '.join(known)}."
    return f"no connection named {alias!r}, and none are connected."
