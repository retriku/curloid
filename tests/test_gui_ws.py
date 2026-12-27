"""Loopback integration tests for the browser API and WebSocket bridge."""

from __future__ import annotations

import tempfile
import threading
import unittest
from collections.abc import Callable
from functools import cached_property
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, cast
from unittest.mock import patch

from curloid.gui_api import dispatch
from curloid.gui_ws import Sessions
from curloid.models import Response as HTTPResponse
from curloid.models import TransportError, ValidationError
from curloid.store import Store

if TYPE_CHECKING:
    from websockets.http11 import Request, Response
    from websockets.sync.server import ServerConnection

try:
    from websockets.sync.server import serve
except ImportError:
    serve = None


@unittest.skipIf(serve is None, "Run uv sync --locked for GUI WebSocket tests")
class GuiWebSocketTest(unittest.TestCase):
    @cached_property
    def store(self) -> Store:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        return Store(Path(directory) / "requests.sqlite3")

    def start(self, handler: Callable[[ServerConnection], None],
              process_request: Callable[[ServerConnection, Request], Response | None] | None = None,
              protocol: str | None = None) -> str:
        assert serve is not None
        from websockets.typing import Subprotocol
        server = self.enterContext(serve(
            handler, "127.0.0.1", 0, close_timeout=2, process_request=process_request,
            subprotocols=[Subprotocol(protocol)] if protocol else None,
        ))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        sessions = Sessions()
        _ = self.enterContext(patch("curloid.gui_ws.sessions", sessions))
        self.addCleanup(sessions.close_all)
        return f"ws://127.0.0.1:{server.socket.getsockname()[1]}"

    def api(self, action: str, **data: object) -> dict[str, object]:
        return dispatch({"action": action, **data}, self.store)

    def test_saved_connection_with_project_messages(self) -> None:
        received: list[str | bytes] = []

        def echo(ws: ServerConnection) -> None:
            assert ws.request is not None
            self.assertEqual(ws.request.headers["Authorization"], "Bearer synthetic")
            for text in ws:
                received.append(text)
                ws.send(text)

        base = self.start(echo)
        self.store.create_env("dev")
        self.store.set_vars({"base": base, "token": "synthetic"}, "dev")
        self.store.save_message("one", "hello")
        self.store.save_message("two", "world")
        fields: dict[str, object] = dict(method="WS", name="graph", url="{base}/graphql",
                                         headers=["Authorization: Bearer {token}"], messages=["two", "one"])
        _ = self.api("save", **fields, vars=["token=temporary"], env="dev")
        self.assertEqual(self.api("state")["methods"], {"graph": "WS"})
        loaded = self.api("load", name="graph")
        self.assertEqual(loaded, fields)
        opened = self.api("ws_open", **loaded, env="dev", timeout=2)
        self.assertEqual(received, [])
        _ = self.api("ws_send", session=opened["session"], text=self.store.load_message("two"))
        self.assertEqual(self.api("ws_poll", session=opened["session"])["messages"], ["world"])
        _ = self.api("ws_close", session=opened["session"])
        _ = self.api("delete", name="graph")
        self.assertEqual(self.store.message_names(), ["one", "two"])

    def test_predefined_message_uses_fresh_http_capture_and_session_overrides(self) -> None:
        received: list[str | bytes] = []

        def acknowledge(ws: ServerConnection) -> None:
            for message in ws:
                received.append(message)
                ws.send("ack")

        template = '{"type":"connection_init","payload":{"auth":"Bearer {token}","id":"{id}"}}'
        _ = self.api("message_save", name="init", text=template)
        _ = self.api("env_create", name="dev")
        _ = self.api("var_set", key="id", value="default", env="dev")
        opened = self.api("ws_open", method="WS", url=self.start(acknowledge),
                          env="dev", vars=["id=temporary"], timeout=2)
        draft = self.api("message_load", name="init")
        with self.assertRaisesRegex(ValidationError, "token"):
            _ = self.api("ws_send", **opened, **draft, template=True)
        # A second tab captures a token while this connection remains open.
        with patch("curloid.gui_api.get", return_value=HTTPResponse(200, b'{"value":"test\\"token"}')):
            result = self.api("send", url="https://example.org/login", env="dev", captureJson=["token=$.value"])
        self.assertNotIn("capture_error", result)
        self.assertEqual(self.api("ws_send", **opened, **draft, template=True), {"sent": True})
        self.assertEqual(self.api("ws_poll", **opened)["messages"], ["ack"])
        self.assertEqual(received, [
            '{"type":"connection_init","payload":{"auth":"Bearer test\\"token","id":"temporary"}}'
        ])
        self.assertEqual(self.api("message_load", name="init"), {"text": template})
        # The same text typed manually must not expose a stored variable.
        _ = self.api("ws_send", **opened, text=template)
        self.assertEqual(self.api("ws_poll", **opened)["messages"], ["ack"])
        self.assertEqual(received[-1], template)
        _ = self.api("ws_close", **opened)

    def test_authenticated_welcome_binary_echo_and_close(self) -> None:
        handshakes: list[str] = []
        closed = threading.Event()

        def authenticate(ws: ServerConnection, request: Request) -> Response | None:
            if request.headers.get("Authorization") != "Bearer test-secret":
                return ws.respond(HTTPStatus.UNAUTHORIZED, "Missing credentials")
            handshakes.append(request.path)

        def echo(ws: ServerConnection) -> None:
            ws.send("welcome")
            ws.send(b"\x00\xff")
            for message in ws:
                ws.send(message)
            closed.set()

        base = self.start(echo, authenticate)
        self.store.create_env("dev")
        self.store.set_var("token", "test-secret", "dev")
        opened = self.api(
            "ws_open", method="WS", url=base + "/room/{id}", env="dev", timeout=2,
            headers=["Authorization: Bearer {token}"], vars=["id=a/b"],
        )
        self.assertIsNone(opened["subprotocol"])
        self.assertNotIn("Authorization", str(opened))
        self.assertNotIn("test-secret", str(opened))
        self.assertEqual(handshakes, ["/room/a%2Fb"])
        other = Store(self.store.path.with_name("another.sqlite3"))
        for action in ("ws_poll", "ws_send", "ws_close"):
            denied = dispatch({"action": action, "text": "wrong database", **opened}, other)
            self.assertEqual(denied, {"closed": True})
        messages: list[str] = []
        for _ in range(3):
            batch = self.api("ws_poll", **opened)["messages"]
            assert isinstance(batch, list)
            messages.extend(cast(list[str], batch))
            if len(messages) >= 2:
                break
        self.assertEqual(messages, ["welcome", "base64:AP8="])
        text = '  {"message":"雪"}  '
        self.assertEqual(self.api("ws_send", text=text, **opened), {"sent": True})
        self.assertEqual(self.api("ws_poll", **opened)["messages"], [text])
        self.assertTrue(self.api("ws_close", **opened)["closed"])
        self.assertTrue(closed.wait(2))
        self.assertEqual(self.api("ws_poll", **opened), {"closed": True})

    def test_protocol_negotiation_and_generated_headers(self) -> None:
        received: dict[str, str] = {}

        def inspect_request(_ws: ServerConnection, request: Request) -> Response | None:
            received.update(request.headers.raw_items())
            self.assertEqual(request.headers.get_all("Sec-WebSocket-Protocol"), ["chat, graphql-transport-ws"])

        base = self.start(lambda ws: ws.close(), inspect_request, protocol="graphql-transport-ws")
        opened = self.api("ws_open", method="WS", url=base, timeout=2,
                          headers=["sec-websocket-protocol: chat, {proto}", "User-Agent: test-secret"],
                          vars=["proto=graphql-transport-ws"])
        self.assertEqual(opened["subprotocol"], "graphql-transport-ws")
        shown = dict(cast(list[tuple[str, str]], opened["automaticHeaders"]))
        for name in ("Host", "Upgrade", "Connection", "Sec-WebSocket-Key", "Sec-WebSocket-Version"):
            self.assertEqual(shown[name], received[name])
        self.assertNotIn("test-secret", str(opened))
        _ = self.api("ws_close", session=opened["session"])

    def test_remote_close_preserves_final_frame_without_reason(self) -> None:
        def finish(ws: ServerConnection) -> None:
            ws.send("last")
            ws.close(reason="test-secret")

        opened = self.api("ws_open", method="WS", url=self.start(finish), timeout=2)
        messages: list[str] = []
        result: dict[str, object] = {}
        for _ in range(3):
            result = self.api("ws_poll", **opened)
            self.assertNotIn("test-secret", str(result))
            batch = result.get("messages", [])
            assert isinstance(batch, list)
            messages.extend(cast(list[str], batch))
            if result.get("closed"):
                break
        self.assertTrue(result.get("closed"))
        self.assertFalse(result.get("failed"))
        self.assertEqual(messages, ["last"])

    def test_refuse_redirect_without_resending_credentials(self) -> None:
        attempts: list[str] = []

        def redirect(ws: ServerConnection, request: Request) -> Response | None:
            attempts.append(request.path)
            response = ws.respond(HTTPStatus.FOUND, "test-secret")
            response.headers["Location"] = "/redirected"
            return response

        base = self.start(lambda ws: None, redirect)
        with self.assertRaises(TransportError) as error:
            _ = self.api("ws_open", method="WS", url=base + "/start?token=test-secret",
                     headers=["Authorization: Bearer test-secret"], timeout=2)
        self.assertEqual(attempts, ["/start?token=test-secret"])
        self.assertNotIn("test-secret", str(error.exception))
