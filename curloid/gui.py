"""Local, single-user HTTP service for the bundled browser interface."""

import json
import secrets
import sys
from tempfile import NamedTemporaryFile
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import ClassVar, cast

from .gui_api import Data, dispatch, launch_context
from .models import CurloidError, TransportError, ValidationError
from .store import Store

_WEB = Path(__file__).with_name("web")
_FILES = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/app.css": ("app.css", "text/css"),
}
_LIMIT = 8 * 1024 * 1024
_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


_THEMES = ("system", "light", "dark")


def _theme() -> str:
    try:
        with (Path.home() / ".curloid" / "theme").open(encoding="ascii") as source:
            value = source.read(16).strip()
    except (OSError, UnicodeError):
        return "system"
    return value if value in _THEMES else "system"


def _save_theme(value: object) -> Data:
    if not isinstance(value, str) or value not in _THEMES:
        raise ValidationError("Choose System, Light or Dark")
    directory = Path.home() / ".curloid"
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=directory, delete=False) as target:
            temp = Path(target.name)
            _ = target.write(value.encode("ascii"))
        try:
            _ = temp.replace(directory / "theme")
        finally:
            temp.unlink(missing_ok=True)
    except OSError:
        raise ValidationError("Could not save the color theme") from None
    return {"theme": value}


# typing.override is unavailable on Python 3.11.
class LocalServer(ThreadingHTTPServer):
    def __init__(self, store: Store, port: int = 0, *, project: str | None = None):
        self.store: Store = store
        self.project: str | None = project
        if project is not None:
            _ = launch_context(store, project)
        self.token: str = secrets.token_urlsafe(32)
        super().__init__(("127.0.0.1", port), Handler)
        self.host: str = f"127.0.0.1:{self.server_port}"
        self.origin: str = "http://" + self.host

    def server_bind(self) -> None:  # pyright: ignore[reportImplicitOverride]
        # Avoid a reverse DNS lookup for a known loopback address.
        TCPServer.server_bind(self)
        self.server_name: str = "127.0.0.1"
        self.server_port: int = self.socket.getsockname()[1]

    def handle_error(self, request: object, client_address: object) -> None:  # pyright: ignore[reportImplicitOverride]
        # Do not log request content, credentials, or protocol tracebacks.
        pass


class Handler(BaseHTTPRequestHandler):
    timeout: ClassVar[float | None] = 15

    @property
    def local(self) -> LocalServer:
        return cast(LocalServer, self.server)

    def log_message(self, format: str, *args: object) -> None:  # pyright: ignore[reportImplicitOverride]
        pass

    def _reply(self, status: int, payload: bytes, mime: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        _ = self.wfile.write(payload)

    def _json(self, status: int, data: Data) -> None:
        self._reply(status, json.dumps(data).encode(), "application/json")

    def _allowed(self, *, api: bool) -> bool:
        if self.headers.get_all("Host") != [self.local.host]:
            return False
        origins = self.headers.get_all("Origin")
        if (api or origins) and origins != [self.local.origin]:
            return False
        if not api:
            return True
        tokens = self.headers.get_all("X-Curloid-Token", [])
        return (len(tokens) == 1 and tokens[0].isascii()
                and secrets.compare_digest(tokens[0], self.local.token))

    def do_GET(self) -> None:
        if not self._allowed(api=False):
            return self._json(403, {"error": "Forbidden"})
        if self.path not in _FILES:
            return self._json(404, {"error": "Unknown resource"})
        filename, mime = _FILES[self.path]
        try:
            payload = (_WEB / filename).read_bytes()
        except OSError:
            return self._json(500, {"error": "Interface resource unavailable"})
        if filename == "index.html":
            # Apply the saved scheme before first paint, even on a new GUI port.
            payload = payload.replace(b'data-theme="system"', f'data-theme="{_theme()}"'.encode(), 1)
        self._reply(200, payload, mime)

    def do_POST(self) -> None:
        if not self._allowed(api=True):
            return self._json(403, {"error": "Forbidden"})
        if self.path != "/api":
            return self._json(404, {"error": "Unknown resource"})
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            return self._json(415, {"error": "Expected JSON"})
        lengths = self.headers.get_all("Content-Length", [])
        if ("Transfer-Encoding" in self.headers or len(lengths) != 1
                or len(lengths[0]) > 10 or not lengths[0].isascii() or not lengths[0].isdigit()):
            return self._json(400, {"error": "Invalid request length"})
        size = int(lengths[0])
        if size > _LIMIT:
            return self._json(413, {"error": "Request too large"})
        try:
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError
            data = cast(object, json.loads(raw.decode("utf-8")))
            if not isinstance(data, dict):
                raise ValueError
            fields = cast(Data, data)
            if fields.get("action") == "theme":
                result = _save_theme(fields.get("value"))
            else:
                result = dispatch(fields, self.local.store, project=self.local.project)
        except CurloidError as error:
            return self._json(400, {"error": str(error)})
        except (ValueError, RecursionError, OverflowError):
            return self._json(400, {"error": "Invalid request data"})
        except Exception:
            return self._json(500, {"error": "Request failed"})
        self._json(200, result)


def launch(store: Store, port: int = 0, *, open_browser: bool = True, project: str | None = None) -> None:
    if not 0 <= port <= 65535:
        raise ValidationError("Expected a port from 0 to 65535")
    try:
        server = LocalServer(store, port, project=project)
    except OSError:
        raise TransportError("Unable to start the local GUI server") from None
    with server:
        url = server.origin + "/#" + server.token
        print(url, flush=True)
        if open_browser:
            _ = webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            if "curloid.gui_ws" in sys.modules:
                from .gui_ws import sessions
                sessions.close_all()
