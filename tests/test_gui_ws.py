"""Loopback integration tests for the browser API and WebSocket bridge."""

import tempfile
import threading
import unittest
from http import HTTPStatus
from pathlib import Path
from unittest.mock import patch

from curloid.gui_api import dispatch
from curloid.gui_ws import Sessions
from curloid.models import TransportError
from curloid.store import Store

try:
    from websockets.sync.server import serve
except ImportError:
    serve = None


@unittest.skipIf(serve is None, "Install requirements-ws.txt for GUI WebSocket tests")
class GuiWebSocketTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Store(Path(directory) / "requests.sqlite3")
        self.sessions = Sessions()
        self.enterContext(patch("curloid.gui_ws.sessions", self.sessions))

    def start(self, handler, process_request=None):
        server = self.enterContext(serve(
            handler, "127.0.0.1", 0, close_timeout=2, process_request=process_request,
        ))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.sessions.close_all)
        return f"ws://127.0.0.1:{server.socket.getsockname()[1]}"

    def api(self, action, **data):
        return dispatch({"action": action, **data}, self.store)

    def test_authenticated_welcome_binary_echo_and_close(self):
        handshakes = []
        closed = threading.Event()

        def authenticate(ws, request):
            if request.headers.get("Authorization") != "Bearer test-secret":
                return ws.respond(HTTPStatus.UNAUTHORIZED, "Missing credentials")
            handshakes.append(request.path)

        def echo(ws):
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
        self.assertEqual(set(opened), {"session"})
        self.assertNotIn("test-secret", str(opened))
        self.assertEqual(handshakes, ["/room/a%2Fb"])
        other = Store(self.store.path.with_name("another.sqlite3"))
        for action in ("ws_poll", "ws_send", "ws_close"):
            denied = dispatch({"action": action, "text": "wrong database", **opened}, other)
            self.assertEqual(denied, {"closed": True})
        messages = []
        for _ in range(3):
            messages.extend(self.api("ws_poll", **opened)["messages"])
            if len(messages) >= 2:
                break
        self.assertEqual(messages, ["welcome", "base64:AP8="])
        text = '  {"message":"雪"}  '
        self.assertEqual(self.api("ws_send", text=text, **opened), {"sent": True})
        self.assertEqual(self.api("ws_poll", **opened)["messages"], [text])
        self.assertTrue(self.api("ws_close", **opened)["closed"])
        self.assertTrue(closed.wait(2))
        self.assertEqual(self.api("ws_poll", **opened), {"closed": True})

    def test_remote_close_preserves_final_frame_without_reason(self):
        def finish(ws):
            ws.send("last")
            ws.close(reason="test-secret")

        opened = self.api("ws_open", method="WS", url=self.start(finish), timeout=2)
        messages = []
        for _ in range(3):
            result = self.api("ws_poll", **opened)
            self.assertNotIn("test-secret", str(result))
            messages.extend(result.get("messages", []))
            if result.get("closed"):
                break
        self.assertTrue(result.get("closed"))
        self.assertFalse(result.get("failed"))
        self.assertEqual(messages, ["last"])

    def test_refuse_redirect_without_resending_credentials(self):
        attempts = []

        def redirect(ws, request):
            attempts.append(request.path)
            response = ws.respond(HTTPStatus.FOUND, "test-secret")
            response.headers["Location"] = "/redirected"
            return response

        base = self.start(lambda ws: None, redirect)
        with self.assertRaises(TransportError) as error:
            self.api("ws_open", method="WS", url=base + "/start?token=test-secret",
                     headers=["Authorization: Bearer test-secret"], timeout=2)
        self.assertEqual(attempts, ["/start?token=test-secret"])
        self.assertNotIn("test-secret", str(error.exception))
