"""Command line interface.

The CLI exists so that the server can be exercised without an MCP client in
the loop. When something is wrong, `datapilot-mcp doctor` and
`datapilot-mcp inspect` answer "is it me or is it the agent?" in one step,
which is the question that otherwise costs an hour.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from .config import load_settings
from .errors import DataPilotError
from .logging_config import configure_logging

app = typer.Typer(
    name="datapilot-mcp",
    help="Read-only SQL exploration and profiling for SQLite and PostgreSQL over MCP.",
    no_args_is_help=True,
    add_completion=False,
)
db_app = typer.Typer(help="Inspect databases without starting a server.")
app.add_typer(db_app, name="database")

ConfigOpt = Annotated[
    Path | None, typer.Option("--config", "-c", help="Path to a TOML config file.")
]


def _settings(config: Path | None):
    try:
        return load_settings(config)
    except DataPilotError as exc:
        typer.secho(f"configuration error: {exc}", fg="red", err=True)
        raise typer.Exit(2) from exc


@app.command()
def serve(
    config: ConfigOpt = None,
    transport: Annotated[
        str, typer.Option(help="stdio, sse or streamable-http.")
    ] = "stdio",
    database: Annotated[
        Path | None,
        typer.Option("--database", "-d", help="SQLite file to open on startup."),
    ] = None,
    alias: Annotated[str, typer.Option(help="Alias for --database.")] = "main",
) -> None:
    """Run the MCP server.

    With --database, the file is opened and its schema discovered before the
    first client request, so an agent sees the generated table tools
    immediately rather than having to call connect_database first.
    """
    settings = _settings(config)
    configure_logging(settings.server.log_level, settings.server.log_format)

    from .database.connections import ConnectionSpec
    from .server import build_server

    server = build_server(settings)
    if database is not None:
        try:
            server.manager.connect(
                ConnectionSpec(
                    alias=alias,
                    backend="sqlite",
                    database=str(database),
                    readonly=settings.database.readonly,
                )
            )
            server.regenerate_table_tools(alias)
        except DataPilotError as exc:
            typer.secho(f"could not open {database}: {exc}", fg="red", err=True)
            raise typer.Exit(1) from exc

    server.mcp.run(transport=transport)  # type: ignore[arg-type]


@app.command()
def doctor(config: ConfigOpt = None) -> None:
    """Check the installation and report what is and is not available."""
    settings = _settings(config)
    rows: list[tuple[str, str, str]] = []

    import importlib

    for module, purpose in (
        ("mcp", "MCP protocol"),
        ("sqlalchemy", "database access"),
        ("sqlglot", "SQL validation"),
        ("structlog", "logging"),
        ("psycopg", "PostgreSQL driver"),
        ("pandas", "dataframe analysis"),
        ("duckdb", "analytical queries"),
        ("plotly", "interactive charts"),
        ("matplotlib", "static charts"),
        ("pyarrow", "Parquet export"),
        ("openpyxl", "Excel export"),
    ):
        try:
            mod = importlib.import_module(module)
            version = getattr(mod, "__version__", "present")
            rows.append((module, f"ok {version}", purpose))
        except ImportError:
            required = module in {"mcp", "sqlalchemy", "sqlglot", "structlog"}
            rows.append(
                (module, "MISSING" if required else "not installed", purpose)
            )

    typer.echo(f"python           {sys.version.split()[0]}")
    typer.echo(f"read-only        {settings.database.readonly}")
    typer.echo(f"max rows         {settings.database.max_rows}")
    typer.echo(f"query timeout    {settings.database.query_timeout_seconds}s")
    typer.echo(f"export directory {settings.resolved_export_directory()}")
    typer.echo("")
    for name, status, purpose in rows:
        mark = "x" if status.startswith("MISSING") else ("-" if "not installed" in status else "+")
        typer.echo(f" {mark} {name:<14} {status:<16} {purpose}")

    missing = [r[0] for r in rows if r[1].startswith("MISSING")]
    if missing:
        typer.secho(
            f"\nrequired packages missing: {', '.join(missing)}", fg="red", err=True
        )
        raise typer.Exit(1)
    typer.secho("\nready", fg="green")


@db_app.command("test")
def database_test(
    database: Annotated[Path, typer.Argument(help="SQLite file to open.")],
    config: ConfigOpt = None,
) -> None:
    """Check the connection and report whether one test write was refused."""
    settings = _settings(config)
    configure_logging("WARNING", settings.server.log_format)
    from .database.connections import ConnectionSpec, create_engine_for, verify_connection

    spec = ConnectionSpec(alias="test", backend="sqlite", database=str(database))
    try:
        info = verify_connection(create_engine_for(spec), spec)
    except DataPilotError as exc:
        typer.secho(str(exc), fg="red", err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(info, indent=2, default=str))
    if not info.get("readonly_enforced"):
        typer.secho(
            "WARNING: this connection accepted a write. Do not expose it.",
            fg="red",
            err=True,
        )
        raise typer.Exit(1)


@db_app.command("inspect")
def database_inspect(
    database: Annotated[Path, typer.Argument(help="SQLite file to inspect.")],
    table: Annotated[str | None, typer.Option(help="Describe just this table.")] = None,
    config: ConfigOpt = None,
) -> None:
    """Print the discovered schema as JSON."""
    settings = _settings(config)
    configure_logging("WARNING", settings.server.log_format)
    from .database.connections import ConnectionSpec
    from .database.manager import DatabaseManager

    mgr = DatabaseManager(settings)
    try:
        mgr.connect(ConnectionSpec(alias="i", backend="sqlite", database=str(database)))
        schema = mgr.schema("i")
        if table:
            info = schema.get(table)
            if info is None:
                typer.secho(
                    f"no table {table!r}; found: {', '.join(schema.table_names())}",
                    fg="red",
                    err=True,
                )
                raise typer.Exit(1)
            typer.echo(json.dumps(info.to_dict(), indent=2, default=str))
        else:
            typer.echo(
                json.dumps(
                    {
                        "overview": schema.overview(),
                        "tables": schema.table_names(),
                        "relationships": schema.relationships(),
                    },
                    indent=2,
                    default=str,
                )
            )
    finally:
        mgr.dispose_all()


@app.command("tools")
def list_tools(
    database: Annotated[
        Path | None, typer.Option("--database", "-d", help="Open this SQLite file first.")
    ] = None,
    config: ConfigOpt = None,
) -> None:
    """List the MCP tools an agent would see, including generated ones."""
    settings = _settings(config)
    configure_logging("WARNING", settings.server.log_format)
    from .database.connections import ConnectionSpec
    from .server import build_server

    server = build_server(settings)
    try:
        if database is not None:
            server.manager.connect(
                ConnectionSpec(alias="main", backend="sqlite", database=str(database))
            )
            server.regenerate_table_tools("main")
        import asyncio

        tools = asyncio.run(server.mcp.list_tools())
        for tool in sorted(tools, key=lambda t: t.name):
            first_line = (tool.description or "").strip().splitlines()
            typer.echo(f"{tool.name:<34} {first_line[0] if first_line else ''}")
    finally:
        server.close()


if __name__ == "__main__":  # pragma: no cover
    app()
