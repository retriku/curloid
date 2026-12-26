"""WebSocket handshake options and a restricted view of generated request headers."""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from .headers import HTTP_TOKEN
from .models import ValidationError

if TYPE_CHECKING:
    from websockets.typing import Subprotocol

_PROTOCOL = "sec-websocket-protocol"
_AUTOMATIC = {
    "host", "connection", "upgrade", "sec-websocket-key", "sec-websocket-version",
    "sec-websocket-extensions", "user-agent",
}


def protocols(headers: dict[str, str], *, template: bool = False) -> list[str]:
    """Validate resolved offers even during an offline preview."""
    offered: list[str] = []
    for name, value in headers.items():
        key = name.lower()
        if key == _PROTOCOL:
            offered = [part.strip(" ") for part in value.split(",")]
            if template and any("{" in p for p in offered):
                # Variable values may expand to multiple offers. Check duplicates after resolution.
                offered = [p for p in offered if "{" not in p]
            if len(set(offered)) != len(offered) or not all(HTTP_TOKEN.fullmatch(p) for p in offered):
                raise ValidationError("Expected distinct comma-separated Sec-WebSocket-Protocol tokens")
        elif key in ("connection", "upgrade") or key.startswith("sec-websocket-"):
            raise ValidationError("WebSocket handshake headers are managed automatically")
    return offered


def validate_ws_headers(headers: dict[str, str]) -> None:
    """Check managed fields and token syntax without reading local variables."""
    _ = protocols(headers, template=True)


def handshake(headers: dict[str, str]) -> tuple[dict[str, str], list["Subprotocol"] | None]:
    from websockets.typing import Subprotocol

    extra = {name: value for name, value in headers.items() if name.lower() != _PROTOCOL}
    return extra, [Subprotocol(value) for value in protocols(headers)] or None


def automatic_headers(sent: Iterable[tuple[str, str]], custom: dict[str, str]) -> list[tuple[str, str]]:
    allowed = _AUTOMATIC.difference(name.lower() for name in custom)
    return [(name, value) for name, value in sent if name.lower() in allowed]
