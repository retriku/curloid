"""HTTP transport for resolved URLs."""

import math
import ssl
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import quote, urlsplit

from .compression import accept_encoding, decode_body
from .headers import validate_resolved_headers
from .models import BODY_METHODS, Response, TransportError, ValidationError
from .templates import validate


def validate_timeout(timeout: float) -> None:
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValidationError("Timeout must be a positive, finite number of seconds")


def get(
    url: str, timeout: float = 10, *, headers: dict[str, str] | None = None
) -> Response:
    """Perform one GET with a per-operation timeout, without following redirects."""
    return _request("GET", url, None, timeout, headers)


def post(
    url: str, body: bytes, timeout: float = 10, *, headers: dict[str, str] | None = None
) -> Response:
    """Perform a single POST, including an explicitly empty body."""
    return send("POST", url, body, timeout, headers=headers)


def send(
    method: str, url: str, body: bytes, timeout: float = 10, *, headers: dict[str, str] | None = None
) -> Response:
    """Send one non-GET request, with no redirects or automatic retries."""
    if method not in BODY_METHODS:
        raise ValidationError("Unsupported HTTP method")
    return _request(method, url, body, timeout, headers)


def _request(
    method: str, url: str, body: bytes | None, timeout: float, headers: dict[str, str] | None
) -> Response:
    validate(url)
    if "{" in url:
        raise ValidationError("Resolve URL variables before sending")
    validate_timeout(timeout)
    fields = dict(headers or {})
    validate_resolved_headers(fields)
    if not any(name.lower() == "accept-encoding" for name in fields):
        fields["Accept-Encoding"] = accept_encoding()

    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        raise ValidationError("Expected an absolute HTTP or HTTPS URL with a host")
    if parts.scheme == "https":
        connection_type, default_port = HTTPSConnection, 443
    else:
        connection_type, default_port = HTTPConnection, 80
    # Without a port, http.client treats the final IPv6 component as one.
    port = default_port if parts.port is None else parts.port
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    # Encode literal Unicode without double-encoding resolved variables.
    target = quote(target, safe="/?:@!$&'()*+,;=%[]")
    try:
        with closing(connection_type(host, port, timeout=timeout)) as conn:
            if body is None:
                conn.request(method, target, headers=fields)
            else:
                conn.request(method, target, body=body, headers=fields)
            with conn.getresponse() as response:
                metadata = tuple(response.getheaders())
                return Response(response.status, decode_body(response.read(), metadata), metadata)
    except TimeoutError:
        raise TransportError("Request timed out") from None
    except ssl.SSLError:
        raise TransportError("TLS connection failed") from None
    except (HTTPException, OSError, UnicodeError):
        raise TransportError("HTTP connection failed") from None
    except OverflowError:
        raise ValidationError("Timeout exceeds the supported range") from None
