"""Structured logging with credential redaction.

Redaction is a processor in the structlog chain rather than the caller's
responsibility, because the failure mode being defended against is precisely a
caller who forgets. Anything that looks like a password, token, key or DSN is
replaced before a record reaches a handler.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import MutableMapping
from typing import Any

import structlog

REDACTED = "***redacted***"

#: Keys whose values are replaced wholesale, matched case-insensitively on
#: substrings so that ``db_password`` and ``apiKey`` are both caught.
_SENSITIVE_KEY_PARTS = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "credential",
    "private_key",
    "authorization",
    "dsn",
    "connection_string",
)

#: A URL userinfo section, as in ``postgresql://user:pw@host/db``. Only the
#: password is replaced; the scheme, user and host stay useful for debugging.
_URL_CREDENTIALS = re.compile(r"(?P<scheme>[a-zA-Z0-9+.\-]+://)(?P<user>[^:/@\s]+):(?P<pw>[^@/\s]+)@")

#: ``password=...`` inside a libpq-style keyword/value connection string.
_KV_PASSWORD = re.compile(r"(?i)\b(password|pwd)\s*=\s*(?P<val>[^\s;]+)")


def scrub_text(value: str) -> str:
    """Remove credentials from a free-text string."""
    value = _URL_CREDENTIALS.sub(lambda m: f"{m['scheme']}{m['user']}:{REDACTED}@", value)
    return _KV_PASSWORD.sub(lambda m: f"{m.group(1)}={REDACTED}", value)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(part in lowered for part in _SENSITIVE_KEY_PARTS)


def _scrub_value(key: str, value: Any, depth: int = 0) -> Any:
    if depth > 6:
        return value
    if _is_sensitive_key(key):
        return REDACTED
    if isinstance(value, str):
        return scrub_text(value)
    if isinstance(value, MutableMapping):
        return {k: _scrub_value(str(k), v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        scrubbed = [_scrub_value(key, v, depth + 1) for v in value]
        return type(value)(scrubbed) if isinstance(value, tuple) else scrubbed
    return value


def redact_processor(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor that strips credentials from every field."""
    return {key: _scrub_value(str(key), value) for key, value in event_dict.items()}


def configure_logging(level: str = "INFO", fmt: str = "console") -> None:
    """Configure structlog and the standard library root logger.

    Logs go to stderr. On stdio transport, stdout carries the MCP protocol and
    anything written there would corrupt the stream.
    """
    renderer: Any = (
        structlog.processors.JSONRenderer()
        if fmt == "json"
        else structlog.dev.ConsoleRenderer(colors=False)
    )
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            redact_processor,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            renderer,
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping().get(level.upper(), logging.INFO)
        ),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stderr),
        cache_logger_on_first_use=True,
    )
    logging.basicConfig(stream=sys.stderr, level=level.upper(), format="%(message)s")


def get_logger(name: str) -> Any:
    """Return a bound structlog logger."""
    return structlog.get_logger(name)
