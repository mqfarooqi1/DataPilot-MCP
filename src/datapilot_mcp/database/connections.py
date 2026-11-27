"""Opening databases read-only.

This is the layer that actually holds. SQL validation can have a gap and the
query engine's limits are about resource use, but a connection opened against
a read-only file handle or a read-only transaction cannot write whatever
reaches it. Everything else in this package is defence in depth behind it.

Credentials arrive from the environment and are handed straight to the driver.
They are never stored on a connection object, never returned by a tool and
never logged: :class:`ConnectionSpec` deliberately has no password field, and
its :meth:`ConnectionSpec.safe_repr` is what gets reported.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool, QueuePool

from ..errors import ConfigError, ConnectionFailedError
from ..logging_config import get_logger

log = get_logger(__name__)

Backend = Literal["sqlite", "postgresql"]

#: Hosts treated as local. Anything else needs allow_remote_connections.
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "", None})


@dataclass(frozen=True)
class ConnectionSpec:
    """How to reach one database, with no secret in it.

    For PostgreSQL the password is not held here. ``password_env`` names an
    environment variable, which is read at connect time and immediately handed
    to the driver.
    """

    alias: str
    backend: Backend
    database: str
    host: str | None = None
    port: int | None = None
    username: str | None = None
    password_env: str | None = None
    sslmode: str | None = None
    readonly: bool = True

    def safe_repr(self) -> dict[str, Any]:
        """A description safe to log or return to an agent."""
        out: dict[str, Any] = {
            "alias": self.alias,
            "backend": self.backend,
            "readonly": self.readonly,
        }
        if self.backend == "sqlite":
            out["database"] = self.database
        else:
            out["host"] = self.host
            out["port"] = self.port
            out["database"] = self.database
            out["username"] = self.username
            out["password_source"] = (
                f"env:{self.password_env}" if self.password_env else "none"
            )
            out["sslmode"] = self.sslmode
        return out


def _resolve_password(spec: ConnectionSpec) -> str | None:
    if spec.password_env is None:
        return None
    value = os.environ.get(spec.password_env)
    if value is None:
        raise ConfigError(
            f"connection {spec.alias!r} expects its password in environment "
            f"variable {spec.password_env}, which is not set."
        )
    return value


#: Pragmas a read-only connection may issue: the introspection set SQLAlchemy
#: needs, and nothing else.
#:
#: An allowlist rather than a blocklist, because the authorizer cannot tell a
#: pragma read from a pragma write. SQLite reports `PRAGMA table_info(t)` with
#: arg2 set to `t`, exactly as it reports `PRAGMA query_only = OFF` with arg2
#: set to `OFF`, so "has an argument" does not mean "is a write". None of the
#: pragmas below can be assigned to, so permitting them by name is safe, and
#: anything not listed is refused.
_ALLOWED_PRAGMAS = frozenset(
    {
        "table_info",
        "table_xinfo",
        "table_list",
        "foreign_key_list",
        "index_list",
        "index_info",
        "index_xinfo",
        "database_list",
        "collation_list",
        "function_list",
        "freelist_count",
        "page_count",
        "page_size",
        "encoding",
        # SQLAlchemy's SQLite dialect reads this on every connect to detect the
        # isolation level. Without it, no connection can be opened at all.
        "read_uncommitted",
    }
)


def _readonly_authorizer(action: int, arg1: str | None, arg2: str | None, _db: str | None,
                         _trigger: str | None) -> int:
    """SQLite authorizer callback for a read-only connection.

    `mode=ro` already refuses writes to the main database, and that is the
    control this server relies on. It does not, however, stop ATTACH: a
    read-only connection can attach a second database and create tables in it,
    which writes a new file to disk anywhere the process can write. That was
    verified, not assumed. This callback closes it at the source, so the
    guarantee holds even for SQL that never passed through the validator.
    """
    if action in (sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH):
        return sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_PRAGMA and (arg1 or "").lower() not in _ALLOWED_PRAGMAS:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


def _sqlite_engine(spec: ConnectionSpec, pool_size: int, max_overflow: int) -> Engine:
    """Open SQLite, read-only where asked.

    A read-only connection uses SQLite's own URI ``mode=ro``, which makes the
    file handle itself read-only, and additionally sets ``PRAGMA query_only``.
    The pragma alone would not be enough, since a query could in principle turn
    it off again; the file mode is the real control.
    """
    in_memory = spec.database in {":memory:", ""}
    if in_memory:
        if spec.readonly:
            # A fresh in-memory database is empty, so a read-only handle to one
            # is useless rather than safe. Say so instead of returning something
            # that will fail confusingly on first use.
            raise ConfigError(
                f"connection {spec.alias!r} asks for a read-only in-memory "
                "SQLite database, which would always be empty. Use a file, or "
                "set readonly=false for a scratch database."
            )
        return create_engine("sqlite://", poolclass=NullPool, future=True)

    path = Path(spec.database).expanduser()
    if not path.is_file():
        raise ConnectionFailedError(
            f"connection {spec.alias!r}: no SQLite database at {path}"
        )
    resolved = path.resolve()

    if spec.readonly:
        uri = f"file:{resolved.as_posix()}?mode=ro"

        def _creator() -> sqlite3.Connection:
            conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
            # Order matters. These pragmas are writes, which the authorizer
            # refuses, so they are applied before it is installed and cannot be
            # changed afterwards.
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            conn.set_authorizer(_readonly_authorizer)
            return conn

        engine = create_engine(
            "sqlite://",
            creator=_creator,
            poolclass=QueuePool,
            pool_size=pool_size,
            max_overflow=max_overflow,
            pool_pre_ping=True,
            future=True,
        )

        return engine


    return create_engine(
        f"sqlite:///{resolved.as_posix()}", poolclass=NullPool, future=True
    )


def _postgres_engine(spec: ConnectionSpec, pool_size: int, max_overflow: int) -> Engine:
    """Open PostgreSQL, read-only where asked.

    Read-only is set as a server-side session default
    (``default_transaction_read_only``) so that every transaction on the
    connection starts read-only, including ones this code does not open
    itself. The right production answer is additionally a role with no write
    grants; this setting is what the client can guarantee on its own.
    """
    password = _resolve_password(spec)
    options: list[str] = []
    if spec.readonly:
        options.append("-c default_transaction_read_only=on")
    connect_args: dict[str, Any] = {}
    if options:
        connect_args["options"] = " ".join(options)
    if spec.sslmode:
        connect_args["sslmode"] = spec.sslmode

    url = _build_url(spec, password)
    return create_engine(
        url,
        connect_args=connect_args,
        poolclass=QueuePool,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_pre_ping=True,
        future=True,
    )


def _build_url(spec: ConnectionSpec, password: str | None) -> Any:
    """Build a SQLAlchemy URL object.

    A URL object keeps the password out of ``str(url)``: SQLAlchemy renders it
    as ``***`` unless explicitly asked otherwise. That matters because engine
    URLs end up in exception messages.
    """
    from sqlalchemy import URL

    return URL.create(
        drivername="postgresql+psycopg",
        username=spec.username,
        password=password,
        host=spec.host or "localhost",
        port=spec.port or 5432,
        database=spec.database,
    )


def check_host_allowed(spec: ConnectionSpec, allow_remote: bool) -> None:
    """Refuse a non-local host unless remote connections were enabled."""
    if spec.backend == "sqlite" or allow_remote:
        return
    if (spec.host or "localhost").lower() not in _LOCAL_HOSTS:
        raise ConfigError(
            f"connection {spec.alias!r} points at host {spec.host!r}, but "
            "security.allow_remote_connections is false. Set it to true only "
            "if you intend this server to reach a remote database."
        )


def create_engine_for(
    spec: ConnectionSpec,
    *,
    allow_remote: bool = False,
    pool_size: int = 5,
    max_overflow: int = 5,
) -> Engine:
    """Create an engine for ``spec``, enforcing read-only and host policy."""
    check_host_allowed(spec, allow_remote)
    if spec.backend == "sqlite":
        engine = _sqlite_engine(spec, pool_size, max_overflow)
    elif spec.backend == "postgresql":
        engine = _postgres_engine(spec, pool_size, max_overflow)
    else:  # pragma: no cover - guarded by typing and config validation
        raise ConfigError(f"unsupported backend {spec.backend!r}")
    log.info("engine_created", **spec.safe_repr())
    return engine


def verify_connection(engine: Engine, spec: ConnectionSpec) -> dict[str, Any]:
    """Connect once and confirm the database is reachable and read-only.

    The read-only claim is tested rather than assumed: the probe attempts a
    write against a name that does not exist and expects to be refused. A
    database that accepts it is reported as writable even if configured
    otherwise, because the configuration was wrong.
    """
    info: dict[str, Any] = dict(spec.safe_repr())
    try:
        with engine.connect() as conn:
            if spec.backend == "sqlite":
                info["server_version"] = conn.exec_driver_sql(
                    "select sqlite_version()"
                ).scalar_one()
            else:
                info["server_version"] = conn.exec_driver_sql("show server_version").scalar_one()
            info["readonly_enforced"] = _probe_readonly(conn)
    except SQLAlchemyError as exc:
        # str(exc) can embed the URL; SQLAlchemy masks the password in it, but
        # the class name alone is what an agent needs.
        raise ConnectionFailedError(
            f"could not connect to {spec.alias!r} ({type(exc).__name__}). "
            "Check the host, database name and credentials."
        ) from exc
    return info


def _probe_readonly(conn: Any) -> bool:
    """True if the connection refuses a write."""
    probe = "create table __datapilot_write_probe__ (x int)"
    try:
        conn.execute(text(probe))
    except SQLAlchemyError:
        conn.rollback()
        return True
    # The write was accepted. Undo it and report the connection as writable.
    try:
        conn.execute(text("drop table __datapilot_write_probe__"))
        conn.commit()
    except SQLAlchemyError:  # pragma: no cover - best effort cleanup
        conn.rollback()
    return False
