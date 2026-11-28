"""Credentials must not reach logs, errors or tool output."""

from __future__ import annotations

from datapilot_mcp.database.connections import ConnectionSpec
from datapilot_mcp.logging_config import REDACTED, redact_processor, scrub_text

SECRET = "sup3r-s3cret-pw"


def test_spec_never_carries_the_password(monkeypatch) -> None:
    monkeypatch.setenv("PGPW", SECRET)
    spec = ConnectionSpec(
        alias="pg", backend="postgresql", database="d", host="localhost",
        username="u", password_env="PGPW",
    )
    assert SECRET not in repr(spec)
    assert SECRET not in repr(spec.safe_repr())
    assert spec.safe_repr()["password_source"] == "env:PGPW"


def test_url_password_is_scrubbed() -> None:
    scrubbed = scrub_text(f"postgresql://user:{SECRET}@host:5432/db")
    assert SECRET not in scrubbed
    assert "user" in scrubbed and "host" in scrubbed


def test_keyword_password_is_scrubbed() -> None:
    assert SECRET not in scrub_text(f"host=h password={SECRET} dbname=d")


def test_sensitive_keys_are_replaced() -> None:
    event = redact_processor(
        None, "info",
        {"password": SECRET, "api_key": "k", "nested": {"db_password": SECRET}, "ok": 1},
    )
    assert event["password"] == REDACTED
    assert event["api_key"] == REDACTED
    assert event["nested"]["db_password"] == REDACTED
    assert event["ok"] == 1


def test_dsn_in_a_message_is_scrubbed() -> None:
    event = redact_processor(
        None, "info", {"event": f"connecting to postgresql://u:{SECRET}@h/db"}
    )
    assert SECRET not in event["event"]
