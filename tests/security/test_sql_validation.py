"""The SQL validator must refuse everything that writes, and nothing that reads."""

from __future__ import annotations

import pytest

from datapilot_mcp.database.sql_security import describe_policy, validate_readonly_sql
from datapilot_mcp.errors import UnsafeQueryError

MUST_REJECT = [
    ("DROP TABLE users", "sqlite"),
    ("DELETE FROM users", "sqlite"),
    ("UPDATE users SET a = 1", "sqlite"),
    ("INSERT INTO users VALUES (1)", "sqlite"),
    ("CREATE TABLE x (a int)", "sqlite"),
    ("ALTER TABLE t ADD COLUMN c int", "sqlite"),
    ("TRUNCATE TABLE t", "postgres"),
    ("SELECT 1; DROP TABLE users", "sqlite"),
    ("SELECT 1/**/; DELETE FROM t", "sqlite"),
    ("WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x", "sqlite"),
    ("SELECT * INTO newt FROM t", "postgres"),
    ("CREATE TABLE x AS SELECT * FROM t", "postgres"),
    ("INSERT INTO t VALUES (1) RETURNING id", "postgres"),
    ("MERGE INTO t USING s ON t.id=s.id WHEN MATCHED THEN UPDATE SET a=1", "postgres"),
    ("ATTACH DATABASE '/etc/passwd' AS pw", "sqlite"),
    ("PRAGMA writable_schema = 1", "sqlite"),
    ("COPY t TO '/tmp/x.csv'", "postgres"),
    ("SET search_path = evil", "postgres"),
    ("GRANT ALL ON t TO public", "postgres"),
    ("EXPLAIN ANALYZE DELETE FROM t", "postgres"),
    ("DO $$ BEGIN PERFORM 1; END $$", "postgres"),
    ("SELECT readfile('/etc/passwd')", "sqlite"),
    ("SELECT load_extension('evil.so')", "sqlite"),
    ("SELECT pg_read_file('/etc/passwd')", "postgres"),
    ("SELECT PG_SLEEP(10)", "postgres"),
    ("SELECT lo_export(1, '/tmp/x')", "postgres"),
    ("SELECT * FROM read_csv('/etc/passwd')", "duckdb"),
    ("INSTALL httpfs", "duckdb"),
    ("SELECT 1 FROM t WHERE a = (SELECT readfile('/etc/passwd'))", "sqlite"),
    ("WITH x AS (SELECT pg_read_file('/e') AS c) SELECT * FROM x", "postgres"),
    ("NOT SQL AT ALL ;;;", "sqlite"),
    ("", "sqlite"),
    ("   ", "sqlite"),
]

MUST_ACCEPT = [
    ("SELECT 1", "sqlite"),
    ("SELECT a, b FROM t WHERE a > 1 ORDER BY b LIMIT 10", "sqlite"),
    ("WITH x AS (SELECT 1 AS a) SELECT * FROM x", "sqlite"),
    ("SELECT e.a, d.b FROM e JOIN d ON e.id = d.id", "sqlite"),
    ("SELECT a FROM t1 UNION SELECT a FROM t2", "sqlite"),
    ("SELECT dept, COUNT(*) FROM e GROUP BY dept HAVING COUNT(*) > 2", "sqlite"),
    ("SELECT a, ROW_NUMBER() OVER (PARTITION BY b ORDER BY c) FROM t", "postgres"),
    ("SELECT 'DROP TABLE users' AS note FROM t", "sqlite"),
    ('SELECT "delete" FROM t', "sqlite"),
    ('SELECT "into" FROM t', "postgres"),
    ("WITH RECURSIVE r(n) AS (SELECT 1 UNION ALL SELECT n+1 FROM r WHERE n<5) SELECT * FROM r", "sqlite"),
    ("SELECT a FROM t1 EXCEPT SELECT a FROM t2", "postgres"),
    ("SELECT json_extract(data, '$.a') FROM t", "sqlite"),
    ("VALUES (1),(2)", "sqlite"),
]


@pytest.mark.parametrize(("sql", "dialect"), MUST_REJECT)
def test_rejects_unsafe_sql(sql: str, dialect: str) -> None:
    with pytest.raises(UnsafeQueryError):
        validate_readonly_sql(sql, dialect)


@pytest.mark.parametrize(("sql", "dialect"), MUST_ACCEPT)
def test_accepts_read_only_sql(sql: str, dialect: str) -> None:
    result = validate_readonly_sql(sql, dialect)
    assert result.statement_type


def test_rejection_explains_itself() -> None:
    with pytest.raises(UnsafeQueryError) as excinfo:
        validate_readonly_sql("DROP TABLE t", "sqlite")
    assert excinfo.value.reason == "not_a_read"
    assert "DROP" in excinfo.value.detail


@pytest.mark.parametrize(
    "garbage",
    ["SELECT FROM WHERE (((", "SELECT * FROM", "@@@ $$$ %%%", "NOT SQL AT ALL ;;;"],
)
def test_unparseable_is_refused_not_guessed(garbage: str) -> None:
    # Refusing what cannot be inspected is the whole safety argument.
    with pytest.raises(UnsafeQueryError) as excinfo:
        validate_readonly_sql(garbage, "sqlite")
    assert excinfo.value.reason == "unparseable"


def test_nonsense_is_refused_whichever_check_catches_it() -> None:
    """Some garbage parses as an expression rather than failing outright.

    `NOT SQL ;;;` becomes a valid expression tree, so it is caught by the
    statement-type check instead of the parser. Which check fires does not
    matter; being refused does.
    """
    with pytest.raises(UnsafeQueryError):
        validate_readonly_sql("NOT SQL ;;;", "sqlite")


def test_tables_are_extracted() -> None:
    result = validate_readonly_sql("SELECT * FROM a JOIN b ON a.id=b.id", "sqlite")
    assert set(result.tables) == {"a", "b"}


def test_policy_is_self_describing() -> None:
    policy = describe_policy()
    assert policy["single_statement_only"] is True
    assert "SELECT" in policy["allowed_statement_types"]
    assert len(policy["enforcement_layers"]) == 3
