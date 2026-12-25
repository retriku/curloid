"""Verify browser request actions against a real loopback HTTP endpoint."""

import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import final
from unittest.mock import patch

from curloid.gui_api import dispatch
from curloid.models import ValidationError
from curloid.store import Store
from tests._typing import override


class GuiMethodTests(unittest.TestCase):
    def test_preview_save_send_and_remove(self) -> None:
        calls: list[tuple[str, str, str, str | None, bytes]] = []

        @final
        class Endpoint(BaseHTTPRequestHandler):
            def record(self) -> None:
                payload = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                calls.append((self.command, self.path, self.headers["X-Test"],
                              self.headers.get("Content-Type"), payload))
                self.send_response(200)
                self.send_header("X-Method", self.command)
                self.end_headers()
                _ = self.wfile.write(b'{"id":42}')

            do_PUT = do_PATCH = do_DELETE = record

            @override
            def log_message(self, format: str, *args: object) -> None:
                pass

        with patch("socket.getfqdn", return_value="localhost"):
            endpoint = self.enterContext(HTTPServer(("127.0.0.1", 0), Endpoint))
        thread = threading.Thread(target=endpoint.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(endpoint.shutdown)

        store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "gui.sqlite3")
        base = f"http://127.0.0.1:{endpoint.server_port}"
        store.create_env("dev")
        store.set_var("item", "a/b", "dev")
        for method in ("PUT", "PATCH", "DELETE"):
            for kind, body, content_type, payload in (
                ("none", "", None, b""),
                ("text", "Hello {item}", "text/plain; charset=utf-8", b"Hello a/b"),
                ("json", '{"name":"{item}"}', "application/json", b'{"name":"a/b"}'),
            ):
                with self.subTest(method=method, kind=kind):
                    fields: dict[str, object] = {
                        "method": method, "url": base + "/{item}", "name": "saved",
                        "headers": ["X-Test: {item}"], "bodyType": kind, "body": body,
                        "captureHeaders": ["verb=X-Method"], "captureJson": ["answer=$.id"],
                    }
                    _ = dispatch({"action": "save", **fields}, store)
                    self.assertEqual(dispatch({"action": "state"}, store)["methods"], {"saved": method})
                    loaded = dispatch({"action": "load", "name": "saved"}, store)
                    self.assertEqual(loaded, fields)
                    preview = dispatch({"action": "preview", "env": "dev", **loaded}, store)
                    self.assertEqual(preview, {"url": base + "/a%2Fb"})
                    self.assertEqual(calls, [])
                    result = dispatch({"action": "send", "env": "dev", **loaded}, store)
                    self.assertEqual(result["status"], 200)
                    self.assertEqual(store.variables("dev")["verb"], method)
                    self.assertEqual(store.variables("dev")["answer"], "42")
                    self.assertEqual(store.names(), ["saved"])
                    _ = dispatch({"action": "delete", "name": "saved"}, store)
                    self.assertEqual(store.names(), [])
                    self.assertEqual(calls, [(method, "/a%2Fb", "a/b", content_type, payload)])
                    calls.clear()

    def test_reject_invalid_methods_and_bodies(self) -> None:
        store = Store(Path(self.enterContext(tempfile.TemporaryDirectory())) / "gui.sqlite3")
        for method, kind in (("GET", "text"), ("WS", "json"), ("TRACE", "none"),
                             ("PATCH", "json"), ("PUT", "xml"), ("DELETE", "json")):
            with self.subTest(method=method, kind=kind), self.assertRaises(ValidationError):
                _ = dispatch({"action": "save", "name": "bad", "url": "https://example.org",
                              "method": method, "bodyType": kind, "body": "{"}, store)
        self.assertEqual(store.names(), [])
