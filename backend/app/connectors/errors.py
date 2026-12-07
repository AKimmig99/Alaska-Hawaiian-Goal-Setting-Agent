"""Errors every connector raises. Messages carry the vendor's error code and our own words, never
the vendor's free text or anything from the payload (it may hold personal data)."""

from __future__ import annotations


class ConnectorConfigError(Exception):
    """A connector is set to live but its configuration is incomplete. Names the variables, never values."""


class ConnectorError(Exception):
    def __init__(self, connector: str, http_status: int | None, code: str, message: str) -> None:
        super().__init__(f"{connector}: {code} ({http_status}) {message}")
        self.connector = connector
        self.http_status = http_status
        self.code = code
        self.message = message


class RateLimited(ConnectorError):
    def __init__(self, connector: str, retry_after: float, code: str = "rate-limited") -> None:
        super().__init__(connector, 429, code, f"rate limited; retry after {retry_after:g}s")
        self.retry_after = retry_after


class Unavailable(ConnectorError):
    """The source can't be read right now (network, timeout, 5xx, missing grant). Not retried further."""


class SchemaError(ConnectorError):
    """The source's shape isn't what the mapping expects (e.g. a configured column title is missing)."""
