from __future__ import annotations

from datapilot_mcp.tools.naming import MAX_NAME_LENGTH, sanitize, select_tables, tool_name


def test_sanitize_handles_hostile_identifiers() -> None:
    assert sanitize("Sales Orders 2024") == "sales_orders_2024"
    assert sanitize("weird!!name??") == "weird_name"
    assert sanitize("public.my-table") == "public_my_table"
    assert sanitize("2024_data").startswith("t_")
    assert sanitize("   ") == "unnamed"


def test_names_are_deterministic() -> None:
    assert tool_name("query", "employees", set()) == tool_name("query", "employees", set())


def test_collisions_resolve_without_order_dependence() -> None:
    taken = {"query_employees"}
    first = tool_name("query", "employees", taken)
    assert first not in taken
    # Same input, same output, regardless of what else was registered first.
    assert first == tool_name("query", "employees", {"query_employees", "zzz"})


def test_names_stay_within_the_length_limit() -> None:
    name = tool_name("profile", "a" * 200, set())
    assert len(name) <= MAX_NAME_LENGTH


def test_selection_respects_limits_and_patterns() -> None:
    names = [f"t{i}" for i in range(10)] + ["sales_a", "sales_b", "temp_x"]
    chosen, omitted = select_tables(names, include=[], exclude=["temp_*"], limit=5)
    assert len(chosen) == 5
    assert "temp_x" not in chosen + omitted
    chosen, _ = select_tables(names, include=["sales_*"], exclude=[], limit=10)
    assert chosen == ["sales_a", "sales_b"]
