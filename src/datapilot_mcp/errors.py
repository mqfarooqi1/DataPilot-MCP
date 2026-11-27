"""Exception types.

Every error that can reach an MCP client carries a message written for an
agent to act on: what was refused and what to do instead. Messages must never
contain credentials or raw connection strings.
"""

from __future__ import annotations


class DataPilotError(Exception):
    """Base class for every error raised by this package."""


class ConfigError(DataPilotError):
    """Configuration is missing or contradictory."""


class ConnectionNotFoundError(DataPilotError):
    """A tool referred to a connection alias that is not registered."""


class ConnectionFailedError(DataPilotError):
    """A database could not be reached. Never includes the DSN."""


class SchemaNotDiscoveredError(DataPilotError):
    """A schema-dependent operation ran before discovery."""


class UnsafeQueryError(DataPilotError):
    """A query was rejected before execution.

    Attributes:
        reason: Machine-readable reason code, e.g. ``"write_statement"``.
        detail: Human-readable explanation naming the offending construct.
    """

    def __init__(self, reason: str, detail: str) -> None:
        self.reason = reason
        self.detail = detail
        super().__init__(f"{detail} (reason: {reason})")


class QueryExecutionError(DataPilotError):
    """A query was accepted but failed or exceeded a limit during execution."""


class SandboxViolationError(DataPilotError):
    """An operation tried to read or write outside its permitted directory."""


class ConcurrencyConflictError(DataPilotError):
    """A versioned record changed underneath a writer.

    Attributes:
        expected: Version the caller believed it was updating.
        actual: Version currently stored.
    """

    def __init__(self, expected: int, actual: int) -> None:
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"version conflict: you based this update on version {expected}, "
            f"but the stored version is now {actual}. Re-read and reapply."
        )
