"""Loopback GUI bridge. Only the server sees resolved handshake headers."""

import base64
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .models import TransportError, ValidationError
from .store import Store
from .ws_headers import automatic_headers, handshake
from .ws_message import render_message


class _Socket(Protocol):
    def send(self, message: str) -> None: ...
    def recv(self, timeout: float) -> str | bytes: ...
    def close(self) -> None: ...


@dataclass
class _Session:
    socket: _Socket
    database: Path
    env: str | None
    overrides: list[str] = field(repr=False)
    touched: float = field(default_factory=time.monotonic)
    reading: threading.Lock = field(default_factory=threading.Lock)


class Sessions:
    def __init__(self) -> None:
        self._active: dict[str, _Session] = {}
        self._lock: threading.Lock = threading.Lock()
        self._timer: threading.Timer | None = None

    def _schedule(self) -> None:
        if self._active and self._timer is None:
            self._timer = threading.Timer(30, self._expire)
            self._timer.daemon = True
            self._timer.start()

    def _expire(self) -> None:
        with self._lock:
            self._timer = None
            cutoff = time.monotonic() - 120
            stale = [key for key, item in self._active.items() if item.touched < cutoff]
            items = [self._active.pop(key) for key in stale]
            self._schedule()
        for item in items:
            item.socket.close()

    def open(self, url: str, headers: dict[str, str], timeout: float, database: Path, *,
             env: str | None, overrides: list[str]) -> dict[str, object]:
        try:
            from websockets.sync.client import connect
            from websockets.exceptions import WebSocketException
        except ImportError:
            raise TransportError("Run uv sync --locked and restart with uv run curloid gui to use WebSockets.") from None
        logger = logging.Logger("curloid.gui_ws")
        logger.disabled = True
        extra, offered = handshake(headers)
        try:
            socket = connect(url, additional_headers=extra, subprotocols=offered, proxy=None, open_timeout=timeout,
                             close_timeout=min(timeout, 2), logger=logger)
        except (OSError, ValueError, WebSocketException, EOFError, OverflowError):
            raise TransportError("WebSocket connection failed") from None
        key = secrets.token_urlsafe(24)
        with self._lock:
            self._active[key] = _Session(socket, database, env, overrides.copy())
            self._schedule()
        sent = socket.request.headers.raw_items() if socket.request is not None else ()
        return {"session": key, "automaticHeaders": automatic_headers(sent, extra),
                "subprotocol": socket.subprotocol}

    def dispatch(self, data: dict[str, object], store: Store) -> dict[str, object]:
        key, action = data.get("session"), data.get("action")
        if not isinstance(key, str):
            raise ValidationError("Missing WebSocket session")
        with self._lock:
            item = self._active.get(key)
            if item is None or item.database != store.path:
                return {"closed": True}
            item.touched = time.monotonic()
            if action == "ws_close":
                del self._active[key]
        if action == "ws_close":
            item.socket.close()
            return {"closed": True}

        from websockets.exceptions import ConnectionClosed, ConnectionClosedOK

        frames: list[str] = []
        try:
            if action == "ws_send":
                text = data.get("text")
                if not isinstance(text, str):
                    raise ValidationError("Expected text to send")
                template = data.get("template", False)
                if not isinstance(template, bool):
                    raise ValidationError("Expected a boolean template flag")
                if template:
                    text = render_message(text, store, item.env, item.overrides)
                item.socket.send(text)
                return {"sent": True}
            if action != "ws_poll":
                raise ValidationError("Unknown WebSocket action")
            with item.reading:
                # The library's bounded queue provides backpressure between polls.
                while len(frames) < 16:
                    try:
                        frame = item.socket.recv(timeout=0 if frames else 1)
                    except TimeoutError:
                        break
                    if isinstance(frame, bytes):
                        frame = "base64:" + base64.b64encode(frame).decode("ascii")
                    frames.append(frame)
            return {"messages": frames}
        except (ConnectionClosed, OSError, UnicodeError) as error:
            with self._lock:
                _ = self._active.pop(key, None)
            item.socket.close()
            return {"messages": frames, "closed": True, "failed": not isinstance(error, ConnectionClosedOK)}

    def active_for(self, database: Path) -> bool:
        with self._lock:
            return any(item.database == database for item in self._active.values())

    def close_all(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            items = list(self._active.values())
            self._active.clear()
        for item in items:
            item.socket.close()


sessions = Sessions()
