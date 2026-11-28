from __future__ import annotations

from datapilot_mcp.database.profiling import profile_table


def test_discovery_finds_tables_views_and_relationships(manager) -> None:
    schema = manager.schema("demo")
    names = schema.table_names()
    assert "employees" in names
    assert "v_department_headcount" in names
    assert schema.overview()["table_count"] == 5
    assert schema.overview()["view_count"] == 1
    edges = schema.relationships()
    assert any(e["to_table"] == "departments" for e in edges)
    # The self-referencing manager_id key is a relationship like any other.
    assert any(
        e["from_table"] == "employees" and e["to_table"] == "employees" for e in edges
    )


def test_columns_carry_types_keys_and_nullability(manager) -> None:
    emp = manager.schema("demo").get("employees")
    assert emp is not None
    assert emp.primary_key == ("employee_id",)
    by_name = {c.name: c for c in emp.columns}
    assert by_name["full_name"].nullable is False
    assert by_name["salary"].nullable is True
    assert emp.indexes


def test_row_counts_declare_their_source(manager) -> None:
    emp = manager.schema("demo").get("employees")
    assert emp.approx_row_count == 120
    assert "exact" in emp.row_count_source


def test_profile_reports_mostly_null_columns(manager) -> None:
    emp = manager.schema("demo").get("employees")
    result = profile_table(manager.engine("demo"), emp)
    note = next(c for c in result["columns"] if c["column"] == "termination_note")
    assert note["null_fraction"] > 0.9
    assert any(f["issue"] == "mostly null" for f in result["quality_findings"])


def test_profile_flags_a_missing_primary_key(manager) -> None:
    lines = manager.schema("demo").get("order_lines")
    result = profile_table(manager.engine("demo"), lines)
    assert any(f["issue"] == "no primary key" for f in result["quality_findings"])


def test_profile_computes_numeric_statistics(manager) -> None:
    emp = manager.schema("demo").get("employees")
    result = profile_table(manager.engine("demo"), emp, columns=["salary"])
    salary = result["columns"][0]
    assert salary["kind"] == "numeric"
    assert salary["minimum"] < salary["mean"] < salary["maximum"]
    assert salary["stddev"] > 0


def test_unique_column_is_identified_as_a_key_candidate(manager) -> None:
    products = manager.schema("demo").get("products")
    result = profile_table(manager.engine("demo"), products, columns=["sku"])
    assert any("key candidate" in n for n in result["columns"][0].get("notes", []))


def test_profiling_an_unknown_column_is_an_error(manager) -> None:
    import pytest

    emp = manager.schema("demo").get("employees")
    with pytest.raises(ValueError, match="no column"):
        profile_table(manager.engine("demo"), emp, columns=["nope"])
