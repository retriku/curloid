"""Interactive WebSocket sessions with optional websockets support."""

import asyncio
import base64
import io
import logging
import os
import stat
import sys
import threading
from collections.abc import AsyncIterator

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosedOK, WebSocketException

from .models import StorageError, TransportError, ValidationError
from .store import Store
from .ws_headers import automatic_headers, handshake
from .ws_message import render_message

_HELP = "/send NAME  send a saved message with {variables} | /headers  show automatic headers | /list  list names | /help  help | /quit  disconnect"


class _DirectConnect(connect):
    # typing.override is unavailable on Python 3.11.
    def process_redirect(self, exc: Exception) -> Exception:  # pyright: ignore[reportImplicitOverride]
        """Never forward the handshake or its credentials to a redirect target."""
        return exc


def _status(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


async def _chunks(fd: int) -> AsyncIterator[bytes]:
    """Read without blocking the event loop on an incomplete terminal or pipe line."""
    loop = asyncio.get_running_loop()
    ready = asyncio.Event()
    while True:
        ready.clear()
        try:
            loop.add_reader(fd, ready.set)
        except (NotImplementedError, PermissionError):
            async for chunk in _thread_input(fd):
                yield chunk
            return
        try:
            _ = await ready.wait()
        finally:
            _ = loop.remove_reader(fd)
        chunk = os.read(fd, 8192)
        if not chunk:
            return
        yield chunk


async def _thread_input(fd: int) -> AsyncIterator[bytes]:
    """Fallback for event loops without add_reader, including Windows Proactor."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes | OSError] = asyncio.Queue()
    stopped = threading.Event()

    def read() -> None:
        while not stopped.is_set():
            try:
                chunk: bytes | OSError = os.read(fd, 8192)
            except OSError as error:
                chunk = error
            if stopped.is_set():
                return
            try:
                _ = loop.call_soon_threadsafe(queue.put_nowait, chunk)
            except RuntimeError:  # The session ended while the read was pending.
                return
            if isinstance(chunk, OSError) or not chunk:
                return

    # A blocked console read must never hold up interpreter shutdown.
    threading.Thread(target=read, daemon=True).start()
    try:
        while chunk := await queue.get():
            if isinstance(chunk, OSError):
                raise chunk
            yield chunk
    finally:
        stopped.set()


async def _lines() -> AsyncIterator[str]:
    try:
        fd = sys.stdin.fileno()
    except io.UnsupportedOperation:
        fd = -1
    if fd < 0 or stat.S_ISREG(os.fstat(fd).st_mode):
        for line in sys.stdin:
            yield line.removesuffix("\n").removesuffix("\r")
            await asyncio.sleep(0)
        return

    buffer = bytearray()
    async for chunk in _chunks(fd):
        buffer.extend(chunk)
        while (end := buffer.find(b"\n")) != -1:
            line = buffer[:end].removesuffix(b"\r")
            del buffer[:end + 1]
            yield line.decode(sys.stdin.encoding)
    if buffer:
        yield buffer.decode(sys.stdin.encoding)


async def _send(ws: ClientConnection, store: Store, extra: dict[str, str], messages: list[str],
                env: str | None, overrides: list[str]) -> None:
    async for line in _lines():
        if line == "/quit":
            return
        if line == "/headers":
            if ws.request is not None:
                for name, value in automatic_headers(ws.request.headers.raw_items(), extra):
                    _status(f"{name}: {value}")
            _status("Negotiated subprotocol: " + (ws.subprotocol or "none"))
            continue
        if line == "/help":
            _status(_HELP)
            continue
        try:
            if line == "/list":
                names = messages or store.message_names()
                _status("\n".join(names) if names else "No saved messages")
                continue
            if line == "/send" or line.startswith("/send "):
                name = line[5:].strip()
                if not name:
                    _status("Usage: /send NAME")
                    continue
                line = render_message(store.load_message(name), store, env, overrides)
        except ValidationError as error:
            _status(str(error))
            continue
        except StorageError:
            _status("Unknown message or unavailable storage. Check /list.")
            continue
        await ws.send(line)


async def _receive(ws: ClientConnection) -> None:
    async for message in ws:
        if isinstance(message, str):
            print(message, flush=True)
        else:
            print("base64:" + base64.b64encode(message).decode("ascii"), flush=True)


async def _session(url: str, headers: dict[str, str], timeout: float, store: Store, messages: list[str],
                   env: str | None, overrides: list[str]) -> None:
    # Disable protocol logging to avoid exposing handshake headers or frame contents.
    logger = logging.Logger("curloid.ws")
    logger.disabled = True
    extra, offered = handshake(headers)
    async with _DirectConnect(
        url, additional_headers=extra, subprotocols=offered, proxy=None, open_timeout=timeout,
        close_timeout=timeout, logger=logger,
    ) as ws:
        _status("WebSocket connected. Type /help for commands.")
        sender = asyncio.create_task(_send(ws, store, extra, messages, env, overrides))
        receiver = asyncio.create_task(_receive(ws))
        try:
            done, _ = await asyncio.wait((sender, receiver), return_when=asyncio.FIRST_COMPLETED)
            if sender in done:
                await sender
                await ws.close()
            await receiver
        finally:
            _ = sender.cancel()
            _ = receiver.cancel()
            _ = await asyncio.gather(sender, receiver, return_exceptions=True)


def run_session(url: str, headers: dict[str, str], timeout: float, store: Store,
                messages: list[str] | None = None, *, env: str | None = None,
                overrides: list[str] | None = None) -> None:
    """Connect directly with the library's verified TLS defaults for wss."""
    try:
        asyncio.run(_session(url, headers, timeout, store, messages or [], env, overrides or []))
    except (KeyboardInterrupt, ConnectionClosedOK):
        pass
    except (OSError, ValueError, WebSocketException, EOFError, OverflowError):
        raise TransportError("WebSocket connection failed") from None
    _status("WebSocket closed")
