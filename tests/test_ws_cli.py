"""Offline WebSocket workflow tests, including systems without websockets."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class WebSocketCLI(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(tempfile.TemporaryDirectory())) / "ws.sqlite3"

    def cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-S", "-m", "curloid", *args],
            env={**os.environ, "CURLOID_DB": str(self.db), "PYTHONPATH": ""},
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
        return result

    def test_message_and_request_names_are_independent(self):
        self.cli("save", "join", "https://example.org")
        self.cli("message", "save", "join", '{"action":"join"}')
        self.cli("message", "save", "join", "other", status=1)
        self.cli("message", "save", "join", "updated", "--replace")
        self.cli("message", "save", "a", "empty")
        self.assertEqual(self.cli("message", "list").stdout, b"a\njoin\n")
        self.cli("message", "delete", "join")
        self.cli("message", "delete", "join", status=1)
        self.assertEqual(self.cli("list").stdout, b"join\n")
        self.assertEqual(self.cli("message", "list").stdout, b"a\n")

    def test_preview_offline_and_missing_dependency(self):
        self.assertEqual(self.cli("ws", "ws://localhost:9000", "--dry-run").stdout,
                         b"ws://localhost:9000\n")
        self.assertFalse(self.db.exists())
        failure = self.cli("ws", "ws://localhost:9000", status=1)
        self.assertIn(b"requirements-ws.txt", failure.stderr)

    def test_environment_and_header_preview(self):
        self.cli("env", "create", "dev")
        self.cli("var", "set", "base=wss://example.org/v1/", "--env", "dev")
        self.cli("var", "set", "token=synthetic", "--env", "dev")
        result = self.cli("ws", "{base}/room/{id}", "--env", "dev", "--var", "id=a/b",
                          "-H", "Authorization: Bearer {token}", "--dry-run")
        self.assertEqual(result.stdout, b"wss://example.org/v1/room/a%2Fb\n")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(self.cli("ws", "{scheme}://[::1]:{port}", "--var", "scheme=ws",
                                  "--var", "port=8000", "--dry-run").stdout, b"ws://[::1]:8000\n")

    def test_ws_inputs_fail_before_connection(self):
        for url in ("http://example.org", "wss://x/#", "ws://x:0", "ws://user:pass@x", "ws://x/{id}"):
            with self.subTest(url=url):
                self.cli("ws", url, status=2)
        for header in ("Connection", "Upgrade", "Sec-WebSocket-Key", "sec-websocket-protocol"):
            failed = self.cli("ws", "ws://localhost", "-H", header + ": synthetic", status=2)
            self.assertNotIn(b"synthetic", failed.stderr)
        self.cli("run", "ws://localhost", "--dry-run", status=2)
