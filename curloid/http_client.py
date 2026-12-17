"""HTTP transport for resolved URLs."""

import math
import ssl
from contextlib import closing
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from urllib.parse import quote, urlsplit

from .models import Response, TransportError, ValidationError
from .templates import validate


def get(url: str, timeout: float = 10) -> Response:
    """Perform one GET with a per-operation timeout, without following redirects."""
    validate(url)
    if "{" in url:
        raise ValidationError("Resolve URL variables before sending")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValidationError("Timeout must be a positive, finite number of seconds")

    parts = urlsplit(url)
    connection_type = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    # Encode literal Unicode without double-encoding resolved variables.
    target = quote(target, safe="/?:@!$&'()*+,;=%[]")
    try:
        with closing(connection_type(parts.hostname, parts.port, timeout=timeout)) as conn:
            conn.request("GET", target)
            with conn.getresponse() as response:
                return Response(response.status, response.read())
    except TimeoutError:
        raise TransportError("Request timed out") from None
    except ssl.SSLError:
        raise TransportError("TLS connection failed") from None
    except (HTTPException, OSError, UnicodeError):
        raise TransportError("HTTP connection failed") from None
    except OverflowError:
        raise ValidationError("Timeout exceeds the supported range") from None
