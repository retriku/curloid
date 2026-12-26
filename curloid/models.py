"""Types shared across the CLI and its services."""

from dataclasses import dataclass

BODY_METHODS = ("POST", "PUT", "PATCH", "DELETE")


@dataclass(frozen=True)
class PostBody:
    """A non-GET HTTP method, optionally carrying a text or JSON template."""

    template: str | None = None
    is_json: bool = False
    method: str = "POST"


@dataclass(frozen=True)
class Response:
    status: int
    body_bytes: bytes
    headers: tuple[tuple[str, str], ...] = ()
    compressed_size: int | None = None


class CurloidError(Exception):
    """An expected failure the CLI can report to the user."""


class ValidationError(CurloidError):
    """Invalid URL template or variable input."""


class TransportError(CurloidError):
    """The HTTP request failed before a complete response arrived."""


class StorageError(CurloidError):
    """A saved request could not be read or changed."""
