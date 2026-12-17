"""HTTP transport for resolved URLs."""

from .models import Response


def get(url: str, timeout: float = 10) -> Response:
    """Return status and body for an HTTP(S) GET with a timeout in seconds."""
    raise NotImplementedError
