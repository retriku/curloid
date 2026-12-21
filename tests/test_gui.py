"""Loopback HTTP boundary and browser/CLI interoperability."""

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing, redirect_stderr
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from curloid.gui import LocalServer
from curloid.models import Response
from curloid.store import Store


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.calls.append((self.path, self.headers["X-Test"], data))
        self.send_response(422 if self.path.startswith("/bad") else 201)
        self.send_header("X-Id", "a")
        self.send_header("X-Id", "b")
        self.end_headers()
        self.wfile.write(b'{"id":42}')

    def log_message(self, *args):
        pass


class GuiTest(unittest.TestCase):
    def start_server(self, server):
        self.enterContext(server)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = directory / "requests.sqlite3"
        self.store = Store(self.path)
        self.server = LocalServer(self.store, project="sandbox")
        self.start_server(self.server)
        self.headers = {
            "Content-Type": "application/json",
            "Origin": self.server.origin,
            "X-Curloid-Token": self.server.token,
        }

    def request(self, method, path, body=None, headers=None):
        with closing(HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)) as conn:
            conn.request(method, path, body, headers or {})
            with conn.getresponse() as response:
                return response.status, response.headers, response.read()

    def api(self, action, *, expected=200, **fields):
        data = json.dumps(dict(fields, action=action))
        status, _, body = self.request("POST", "/api", data, self.headers)
        self.assertEqual(status, expected, body)
        return json.loads(body)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, "-m", "curloid", *args], env={**os.environ, "CURLOID_DB": str(self.path)},
            capture_output=True, check=True, timeout=5,
        ).stdout

    @unittest.skipIf(sys.platform == "win32", "POSIX SIGINT delivery")
    def test_headless_launch_and_shutdown(self):
        env = {**os.environ, "CURLOID_DB": str(self.path.parent / "unused.db")}
        child = self.enterContext(subprocess.Popen(
            [sys.executable, "-m", "curloid", "--db", str(self.path), "gui", "--no-browser", "--port", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        ))
        self.addCleanup(child.kill)
        timer = threading.Timer(10, child.kill)
        timer.start()
        self.addCleanup(timer.cancel)
        url = urlsplit(child.stdout.readline().decode().strip())
        self.assertEqual(url.hostname, "127.0.0.1")
        self.assertTrue(url.port)
        self.assertTrue(url.fragment)
        headers = {"Content-Type": "application/json", "Origin": "http://" + url.netloc,
                   "X-Curloid-Token": url.fragment}
        with closing(HTTPConnection(url.netloc, timeout=4)) as conn:
            conn.request("POST", "/api", '{"action":"env_create","name":"dev"}', headers)
            with conn.getresponse() as response:
                self.assertEqual(response.status, 200)
        with closing(HTTPConnection(url.netloc, timeout=4)) as conn:
            conn.request("POST", "/api", '{"action":"state"}', headers)
            with conn.getresponse() as response:
                self.assertIsNone(json.load(response)["project"])
        child.send_signal(signal.SIGINT)
        self.assertEqual(child.wait(timeout=4), 0)
        self.assertEqual(child.stderr.read(), b"")
        self.assertEqual(self.store.environments(), ["dev"])
        self.assertFalse((self.path.parent / "unused.db").exists())

    def test_project_is_fixed_by_launcher(self):
        self.api("env_create", name="dev", project="other")
        state = self.api("state", project="other")
        self.assertEqual(state["project"], "sandbox")
        self.assertEqual(self.store.environments(), ["dev"])
        self.assertNotIn(str(self.path), json.dumps(state))

    def test_only_bundled_assets_and_no_secret_in_page(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        assets = self.path.parent / "assets"
        assets.mkdir()
        for filename in ("index.html", "app.css", "app.js"):
            (assets / filename).write_text(filename)
        self.enterContext(patch("curloid.gui._WEB", assets))
        for path in ("/", "/index.html", "/app.css", "/app.js"):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body)
            self.assertNotIn(self.server.token.encode(), body)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertNotIn("Access-Control-Allow-Origin", headers)
        for path in ("/api", "/../gui.py", "/%2e%2e/store.py"):
            self.assertEqual(self.request("GET", path)[0], 404)
        self.assertEqual(self.request("GET", "/", headers={"Host": "example.org"})[0], 403)

    def test_reject_unauthenticated_or_foreign_requests_before_dispatch(self):
        payload = '{"action":"env_create","name":"should-not-exist"}'
        for key, value in (("Host", "localhost"), ("Origin", "null"), ("Origin", None),
                           ("Origin", "https://example.org"), ("X-Curloid-Token", None),
                           ("X-Curloid-Token", "wrong"), ("Content-Type", "text/plain")):
            headers = self.headers.copy()
            if value is None:
                del headers[key]
            else:
                headers[key] = value
            status, response_headers, _ = self.request("POST", "/api", payload, headers)
            self.assertEqual(status, 415 if key == "Content-Type" else 403)
            self.assertNotIn("Access-Control-Allow-Origin", response_headers)
        self.assertFalse(self.path.exists())

    def test_malformed_payloads_and_no_error_leaks(self):
        for body in ("not json", "[]", "null", '{"action":"send","headers":[1]}'):
            self.assertEqual(self.request("POST", "/api", body, self.headers)[0], 400)
        with redirect_stderr(StringIO()) as logs, patch(
            "curloid.gui.dispatch", side_effect=RuntimeError("test-secret")
        ):
            result = self.api("state", expected=500)
        self.assertNotIn("test-secret", str(result) + logs.getvalue())

    def test_cli_gui_round_trip(self):
        self.cli("save", "user", "https://example.org/{id}", "--json", '{"id":"{id}"}',
                 "--capture-header", "token=X-Id", "--capture-json", "id=$.id", "-H", "X-Test: {key}")
        item = self.api("load", name="user")
        self.assertEqual(item["method"], "POST")
        self.assertEqual(item["headers"], ["X-Test: {key}"])
        self.assertEqual(item["captureHeaders"], ["token=X-Id"])
        self.assertEqual(item["captureJson"], ["id=$.id"])
        self.assertEqual(item["bodyType"], "json")
        self.assertEqual(item["body"], '{"id":"{id}"}')
        self.api("save", **item, expected=400)
        self.api("save", **item, replace=True)
        self.assertEqual(self.api("state")["methods"], {"user": "POST"})
        self.assertEqual(self.cli("run", "--saved", "user", "--dry-run",
                                  "--var", "id=a/b", "--var", "key=foo"), b"https://example.org/a%2Fb\n")
        for method, kind in (("POST", "none"), ("POST", "text"), ("GET", "none")):
            self.api("save", name="user", url="https://example.org", method=method,
                     bodyType=kind, body="", replace=True)
            loaded = self.api("load", name="user")
            self.assertEqual((loaded["method"], loaded["bodyType"]), (method, kind))
            self.assertEqual(loaded["headers"], [])
        self.api("delete", name="user")
        self.assertEqual(self.cli("list"), b"")

    def test_send_preview_captures_and_http_errors(self):
        with patch("socket.getfqdn", return_value="localhost"):
            endpoint = HTTPServer(("127.0.0.1", 0), Endpoint)
        endpoint.calls = []
        self.start_server(endpoint)
        base = f"http://127.0.0.1:{endpoint.server_port}"
        self.api("env_create", name="dev")
        self.api("var_set", env="dev", key="item", value="a/b")
        fields = dict(method="POST", url=base + "/{item}", env="dev", headers=["X-Test: {item}"],
                      bodyType="json", body='{"name":"{item}"}', captureHeaders=["first=X-Id"],
                      captureJson=["answer=$.id"], timeout=2)
        self.assertEqual(self.api("preview", **fields), {"url": base + "/a%2Fb"})
        self.assertEqual(endpoint.calls, [])
        result = self.api("send", **fields)
        self.assertEqual(endpoint.calls, [("/a%2Fb", "a/b", b'{"name":"a/b"}')])
        self.assertEqual(result["status"], 201)
        self.assertGreaterEqual(result["elapsed_ms"], 0)
        self.assertEqual(result["size"], len(result["body"].encode()))
        self.assertEqual(result["headers"][-2:], [["X-Id", "a"], ["X-Id", "b"]])
        self.assertEqual(self.api("vars", env="dev"), {"keys": ["answer", "first", "item"]})
        self.assertEqual(self.store.variables("dev")["first"], "a")
        self.api("var_unset", env="dev", key="first")
        fields["captureJson"] = ["missing=$.absent"]
        failed = self.api("send", **fields)
        self.assertIn("capture_error", failed)
        self.assertEqual(failed["body"], '{"id":42}')
        self.assertNotIn("first", self.store.variables("dev"))
        result = self.api("send", **fields, vars=["item=bad"])
        self.assertEqual(result["status"], 422)
        self.assertNotIn("capture_error", result)
        self.assertEqual(result["body"], '{"id":42}')
        self.api("env_delete", name="dev")
        self.assertEqual(self.api("state")["environments"], [])

    def test_get_errors_and_no_runtime_fields_saved(self):
        with patch("curloid.gui_api.get") as send:
            send.return_value = Response(404, b"missing")
            fields = dict(method="GET", url="https://example.org/{q}", vars=["q=a/b"],
                          headers=["X-Secret: {q}"], timeout=3)
            self.api("save", name="get", **fields)
            loaded = self.api("load", name="get")
            self.assertNotIn("vars", loaded)
            self.assertNotIn("a/b", str(loaded))
            self.api("preview", **fields)
            send.assert_not_called()
            self.api("send", **fields, bodyType="text", body="bad", expected=400)
            send.assert_not_called()
            result = self.api("send", **fields)
            send.assert_called_once_with("https://example.org/a%2Fb", timeout=3, headers={"X-Secret": "a/b"})
            self.assertEqual((result["status"], result["body"]), (404, "missing"))

    def test_messages_and_websocket_preview(self):
        self.api("message_save", name="hi", text="Hello")
        self.assertEqual(self.api("message_load", name="hi"), {"text": "Hello"})
        self.assertEqual(self.api("state")["messages"], ["hi"])
        self.api("message_delete", name="hi")
        self.assertEqual(self.api("state")["messages"], [])
        fields = dict(method="WS", url="ws://localhost/{x}", vars=["x=a/b"])
        self.assertEqual(self.api("preview", **fields), {"url": "ws://localhost/a%2Fb"})
        self.api("preview", **fields, headers=["Upgrade: websocket"], expected=400)
