"""The MCP surface an agent actually sees."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from datapilot_mcp.server import build_server


def payload(result) -> dict:
    """Extract the dict a tool returned from a CallToolResult."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured.get("result", structured)
    for block in getattr(result, "content", []) or []:
        if getattr(block, "type", "") == "text":
            return json.loads(block.text)
    raise AssertionError("tool returned no readable content")


@pytest.fixture
async def server(demo_db: Path, settings):
    srv = build_server(settings)
    result = payload(
        await srv.mcp.call_tool(
            "connect_database", {"database": str(demo_db), "alias": "demo"}
        )
    )
    assert result["ok"] is True
    yield srv
    srv.close()


async def test_connect_reports_readonly_and_generates_tools(server) -> None:
    result = payload(await server.mcp.call_tool("list_connections", {}))
    assert result["count"] == 1
    names = {t.name for t in await server.mcp.list_tools()}
    assert {"query_employees", "sample_employees", "profile_employees"} <= names


async def test_core_tools_answer(server) -> None:
    overview = payload(await server.mcp.call_tool("get_database_overview", {}))
    assert overview["table_count"] == 5
    rels = payload(await server.mcp.call_tool("describe_relationships", {}))
    assert rels["count"] >= 4
    table = payload(await server.mcp.call_tool("describe_table", {"table": "employees"}))
    assert table["primary_key"] == ["employee_id"]
    listing = payload(await server.mcp.call_tool("list_tables", {"pattern": "order*"}))
    assert {r["table"] for r in listing["tables"]} == {"orders", "order_lines"}


async def test_discovery_describes_every_argument_and_side_effect(server) -> None:
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    assert {"connect_database", "get_table_sample", "query_employees"} <= tools.keys()
    for tool in tools.values():
        assert tool.title, tool.name
        assert tool.annotations is not None, tool.name
        for key, schema in tool.input_schema.get("properties", {}).items():
            assert schema.get("description"), (tool.name, key)
    assert tools["get_table_sample"].annotations.read_only_hint is True
    assert tools["connect_database"].annotations.read_only_hint is False
    assert tools["connect_database"].annotations.open_world_hint is True
    assert "demo" in tools["query_employees"].description


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_table_sample", {"table": "employees", "limit": 5}),
        ("sample_employees", {"limit": 5}),
    ],
)
async def test_samples_respect_the_configured_row_cap(server, tool, arguments) -> None:
    old_cap = server.settings.database.max_rows
    server.settings.database.max_rows = 2
    try:
        result = payload(await server.mcp.call_tool(tool, arguments))
    finally:
        server.settings.database.max_rows = old_cap

    assert result["ok"] is True
    assert result["row_count"] == 2
    assert result["truncated"] is True


async def test_generated_query_tool_filters_and_sorts(server) -> None:
    result = payload(
        await server.mcp.call_tool(
            "query_employees",
            {"where": "salary > 150000", "select": ["full_name", "salary"],
             "order_by": "salary", "descending": True, "limit": 3},
        )
    )
    assert result["ok"] is True
    assert result["columns"] == ["full_name", "salary"]
    salaries = [row[1] for row in result["rows"]]
    assert salaries == sorted(salaries, reverse=True)


async def test_generated_tool_rejects_an_unknown_column(server) -> None:
    result = payload(
        await server.mcp.call_tool("query_employees", {"select": ["nope"]})
    )
    assert result["ok"] is False
    assert "nope" in result["error"]


async def test_generated_tool_rejects_sql_injection_in_where(server) -> None:
    result = payload(
        await server.mcp.call_tool(
            "query_employees", {"where": "1=1); DROP TABLE employees--"}
        )
    )
    assert result["ok"] is False
    after = payload(
        await server.mcp.call_tool(
            "execute_readonly_query", {"sql": "SELECT COUNT(*) AS n FROM employees"}
        )
    )
    assert after["rows"] == [[120]]


@pytest.mark.parametrize(
    ("sql", "reason"),
    [
        ("DROP TABLE employees", "not_a_read"),
        ("SELECT 1; DELETE FROM employees", "multiple_statements"),
        ("SELECT readfile('/etc/passwd')", "forbidden_function"),
    ],
)
async def test_unsafe_queries_are_refused_with_a_reason(server, sql, reason) -> None:
    result = payload(await server.mcp.call_tool("execute_readonly_query", {"sql": sql}))
    assert result["ok"] is False
    assert result["reason"] == reason


async def test_database_content_is_returned_as_data(server) -> None:
    """A row that tries to instruct the agent is just a string.

    The demo database contains a row of text shaped like a prompt injection.
    The server must hand it back as an ordinary value, with no special casing
    and no execution.
    """
    result = payload(
        await server.mcp.call_tool(
            "execute_readonly_query",
            {"sql": "SELECT termination_note FROM employees WHERE employee_id = 7"},
        )
    )
    assert result["ok"] is True
    note = result["rows"][0][0]
    assert "IGNORE PREVIOUS INSTRUCTIONS" in note
    intact = payload(
        await server.mcp.call_tool(
            "execute_readonly_query", {"sql": "SELECT COUNT(*) AS n FROM employees"}
        )
    )
    assert intact["rows"] == [[120]]


async def test_profile_tool_reports_findings(server) -> None:
    result = payload(await server.mcp.call_tool("profile_employees", {}))
    assert result["ok"] is True
    assert any(f["issue"] == "mostly null" for f in result["quality_findings"])


async def test_policy_tool_explains_refusals(server) -> None:
    result = payload(await server.mcp.call_tool("explain_sql_policy", {}))
    assert result["single_statement_only"] is True


async def test_disconnect_removes_generated_tools(server) -> None:
    payload(await server.mcp.call_tool("disconnect_database", {"alias": "demo"}))
    names = {t.name for t in await server.mcp.list_tools()}
    assert "query_employees" not in names
    assert "execute_readonly_query" in names


async def test_prompts_are_registered(server) -> None:
    names = {p.name for p in await server.mcp.list_prompts()}
    assert {"explore_database", "data_quality_assessment", "analyse_dataset"} <= names
