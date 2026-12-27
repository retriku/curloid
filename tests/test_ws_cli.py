"""Offline WebSocket workflow tests, including systems without websockets."""

import os
import subprocess
import sys
import tempfile
import unittest
from functools import cached_property
from pathlib import Path


class WebSocketCLI(unittest.TestCase):
    @cached_property
    def db(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory())) / "ws.sqlite3"

    def cli(self, *args: str, status: int = 0) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            [sys.executable, "-S", "-m", "curloid", *args],
            env={**os.environ, "CURLOID_DB": str(self.db), "PYTHONPATH": ""},
            capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)
        return result

    def test_message_and_request_names_are_independent(self) -> None:
        _ = self.cli("save", "join", "https://example.org")
        _ = self.cli("message", "save", "join", '{"action":"join"}')
        _ = self.cli("message", "save", "join", "other", status=1)
        _ = self.cli("message", "save", "join", "updated", "--replace")
        _ = self.cli("message", "save", "a", "empty")
        self.assertEqual(self.cli("message", "list").stdout, b"a\njoin\n")
        _ = self.cli("message", "delete", "join")
        _ = self.cli("message", "delete", "join", status=1)
        self.assertEqual(self.cli("list").stdout, b"join\n")
        self.assertEqual(self.cli("message", "list").stdout, b"a\n")

    def test_preview_offline_and_missing_dependency(self) -> None:
        self.assertEqual(self.cli("ws", "ws://localhost:9000", "--dry-run").stdout,
                         b"ws://localhost:9000\n")
        self.assertFalse(self.db.exists())
        failure = self.cli("ws", "ws://localhost:9000", status=1)
        self.assertIn(b"uv sync --locked", failure.stderr)

    def test_environment_and_header_preview(self) -> None:
        _ = self.cli("env", "create", "dev")
        _ = self.cli("var", "set", "base=wss://example.org/v1/", "--env", "dev")
        _ = self.cli("var", "set", "token=synthetic", "--env", "dev")
        result = self.cli("ws", "{base}/room/{id}", "--env", "dev", "--var", "id=a/b",
                          "-H", "Authorization: Bearer {token}", "--dry-run")
        self.assertEqual(result.stdout, b"wss://example.org/v1/room/a%2Fb\n")
        self.assertEqual(result.stderr, b"")
        self.assertEqual(self.cli("ws", "{scheme}://[::1]:{port}", "--var", "scheme=ws",
                                  "--var", "port=8000", "--dry-run").stdout, b"ws://[::1]:8000\n")

    def test_saved_connection(self) -> None:
        _ = self.cli("message", "save", "init", "hello")
        _ = self.cli("save", "graph", "-X", "WS", "{base}/graphql",
                     "-H", "Authorization: Bearer {token}", "--message", "init")
        _ = self.cli("save", "graph", "ws://localhost", "--replace", "--message", "missing", status=1)
        _ = self.cli("run", "--saved", "graph", "--dry-run", status=1)
        result = self.cli("ws", "--saved", "graph", "--var", "base=wss://example.org",
                          "-H", "authorization: override", "--dry-run")
        self.assertEqual(result.stdout, b"wss://example.org/graphql\n")
        _ = self.cli("save", "graph", "ws://localhost/again", "--replace")
        self.assertEqual(self.cli("ws", "--saved", "graph", "--dry-run").stdout, b"ws://localhost/again\n")
        _ = self.cli("save", "graph", "https://example.org", "--replace")
        _ = self.cli("ws", "--saved", "graph", "--dry-run", status=2)
        _ = self.cli("save", "bad", "https://example.org", "--message", "init", status=2)
        _ = self.cli("save", "bad", "ws://localhost", "--data", "no", status=2)
        _ = self.cli("save", "bad", "ws://localhost", "-H", "Upgrade: websocket", status=2)

    def test_message_only_override(self) -> None:
        result = self.cli("ws", "ws://localhost", "--var", "token=synthetic", "--dry-run")
        self.assertEqual(result.stdout, b"ws://localhost\n")
        self.assertEqual(result.stderr, b"")
        for value in ("bad name=secret", "bad", "=secret"):
            _ = self.cli("ws", "ws://localhost", "--var", value, "--dry-run", status=2)
        _ = self.cli("ws", "ws://localhost", "--var", "x=a", "--var", "x=b", "--dry-run", status=2)
        _ = self.cli("run", "http://localhost", "--var", "x=a", "--dry-run", status=2)

    def test_protocol_preview(self) -> None:
        _ = self.cli("ws", "ws://localhost", "-H", "sec-websocket-protocol: {protocol}, chat",
                     "--var", "protocol=graphql-transport-ws", "--dry-run")
        for value in ("", "a, ", "a, a", "invalid value", "x/y"):
            _ = self.cli("ws", "ws://localhost", "-H", "Sec-WebSocket-Protocol: " + value,
                         "--dry-run", status=2)

    def test_ws_inputs_fail_before_connection(self) -> None:
        for url in ("http://example.org", "wss://x/#", "ws://x:0", "ws://user:pass@x", "ws://x/{id}"):
            with self.subTest(url=url):
                _ = self.cli("ws", url, status=2)
        for header in ("Connection", "Upgrade", "Sec-WebSocket-Key", "sec-websocket-extensions"):
            failed = self.cli("ws", "ws://localhost", "-H", header + ": synthetic", status=2)
            self.assertNotIn(b"synthetic", failed.stderr)
        _ = self.cli("run", "ws://localhost", "--dry-run", status=2)
