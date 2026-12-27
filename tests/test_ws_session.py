"""Loopback session checks. The core suite runs without the optional dependency."""

from __future__ import annotations

import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from functools import cached_property
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, cast

from curloid.store import Store

if TYPE_CHECKING:
    from websockets.http11 import Request, Response
    from websockets.sync.server import ServerConnection

try:
    from websockets.sync.server import serve
except ImportError:
    serve = None


_CLIENT = """
import sys
from curloid.models import TransportError
from curloid.store import Store
from curloid.ws_session import run_session
try:
    run_session(sys.argv[1], {"Authorization": "Bearer test-secret"}, 2, Store(sys.argv[2]))
except TransportError as error:
    sys.exit(str(error))
"""


@unittest.skipIf(serve is None, "Run uv sync --locked for WebSocket tests")
class SessionTest(unittest.TestCase):
    @cached_property
    def db(self) -> Path:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        return Path(directory) / "messages.sqlite3"

    def start(self, handler: Callable[[ServerConnection], None], *, client: str = _CLIENT,
              process_request: Callable[[ServerConnection, Request], Response | None] | None = None,
              ) -> subprocess.Popen[bytes]:
        assert serve is not None
        server = self.enterContext(serve(handler, "127.0.0.1", 0, close_timeout=2, process_request=process_request))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(server.shutdown)
        url = f"ws://127.0.0.1:{server.socket.getsockname()[1]}/?token=test-secret"
        proc = self.enterContext(subprocess.Popen(
            [sys.executable, "-c", client, url, str(self.db)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        ))
        self.addCleanup(proc.kill)
        watchdog = threading.Timer(10, proc.kill)
        watchdog.start()
        self.addCleanup(watchdog.cancel)
        return proc

    def test_commands_and_exact_text(self) -> None:
        Store(self.db).save_message("sample", '{"x": 1}')
        received: list[str | bytes] = []

        def collect(ws: ServerConnection) -> None:
            received.extend(ws)

        proc = self.start(collect)
        out, err = proc.communicate(
            b'/help\n/headers\n/list\n/send unknown\n/send sample\n  padded  \n{"a":  2}\n\n/quit\nignored\n',
            timeout=8,
        )
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(out, b"")
        self.assertIn(b"/send", err)
        self.assertIn(b"Sec-WebSocket-Version: 13", err)
        self.assertNotIn(b"test-secret", err)
        self.assertIn(b"sample", err)
        self.assertIn(b"Unknown message", err)
        self.assertEqual(received, ['{"x": 1}', "  padded  ", '{"a":  2}', ""])

    def test_predefined_message_variables(self) -> None:
        store = Store(self.db)
        store.create_env("dev")
        store.set_vars({"token": "global", "client": "global-only", "scope": "global"})
        store.set_vars({"token": 'quote"\n\\{client}', "scope": "dev"}, "dev")
        template = '{"type":"connection_init", "payload":{"Authorization":"Bearer {token}","{key}":"{client}"}}'
        store.save_message("init", template)
        store.save_message("verify", "{scope} {token} {extra}")
        store.save_message("missing", "{scope} {missing}")
        received: list[str | bytes] = []

        def collect(ws: ServerConnection) -> None:
            for frame in ws:
                received.append(frame)
                if len(received) == 1:
                    store.set_var("token", "updated", "dev")
                    ws.send("ready")

        client = """
import sys
from curloid.__main__ import main
sys.argv = ["curloid", "--db", sys.argv[2], "ws", sys.argv[1], "--env", "dev",
            "--var", "scope=temporary", "--var", "extra=a=b"]
main()
"""
        proc = self.start(collect, client=client)
        assert proc.stdin is not None and proc.stdout is not None
        _ = proc.stdin.write(b"/send init\n")
        proc.stdin.flush()
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        out, err = proc.communicate(b"/send missing\n/send verify\n{token}\n/quit\n", timeout=8)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(out, b"")
        self.assertIn(b"Missing variables: missing", err)
        self.assertNotIn(b"updated", err)
        self.assertNotIn(b"temporary", err)
        self.assertEqual(received, [
            r'{"type":"connection_init", "payload":{"Authorization":"Bearer quote\"\n\\{client}","{key}":"global-only"}}',
            "temporary updated a=b", "{token}",
        ])
        self.assertEqual(store.load_message("init"), template)

    def test_eof_sends_last_line(self) -> None:
        received: list[str | bytes] = []
        proc = self.start(lambda ws: received.extend(ws))
        _, err = proc.communicate(b"last line", timeout=8)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(received, ["last line"])

    def test_server_close_with_partial_input(self) -> None:
        release = threading.Event()

        def interact(ws: ServerConnection) -> None:
            ws.send("unsolicited")
            ws.send(b"\x00\xff")
            _ = release.wait(5)
            ws.close(reason="test-secret")

        proc = self.start(interact)
        self.addCleanup(release.set)
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        _ = proc.stdin.write(b"unfinished")
        proc.stdin.flush()
        self.assertEqual(proc.stdout.readline(), b"unsolicited\n")
        self.assertEqual(proc.stdout.readline(), b"base64:AP8=\n")
        release.set()
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertNotIn(b"test-secret", cast(bytes, proc.stderr.read()))

    @unittest.skipIf(sys.platform == "win32", "SIGINT delivery requires a POSIX child")
    def test_interrupt(self) -> None:
        def interact(ws: ServerConnection) -> None:
            ws.send("ready")
            for _ in ws:
                pass

        proc = self.start(interact)
        assert proc.stdout is not None and proc.stderr is not None
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertNotIn(b"Traceback", cast(bytes, proc.stderr.read()))

    def test_remote_close_with_unsupported_input_reader(self) -> None:
        client = """
import asyncio
from unittest.mock import Mock
asyncio.SelectorEventLoop.add_reader = Mock(side_effect=NotImplementedError)
""" + _CLIENT

        def interact(ws: ServerConnection) -> None:
            ws.send("ready")
            ws.close()

        proc = self.start(interact, client=client)
        self.assertEqual(proc.wait(timeout=5), 0)
        assert proc.stdout is not None and proc.stderr is not None
        self.assertEqual(proc.stdout.read(), b"ready\n")
        self.assertNotIn(b"Traceback", cast(bytes, proc.stderr.read()))

    def test_refuse_redirect_without_leaking_credentials(self) -> None:
        attempts: list[str] = []

        def redirect(ws: ServerConnection, request: Request) -> Response | None:
            attempts.append(request.path)
            response = ws.respond(HTTPStatus.FOUND, "test-secret")
            response.headers["Location"] = "/redirected"
            return response

        proc = self.start(lambda ws: None, process_request=redirect)
        out, err = proc.communicate(timeout=8)
        self.assertEqual(len(attempts), 1)
        self.assertNotEqual(proc.returncode, 0)
        self.assertEqual(out, b"")
        self.assertNotIn(b"test-secret", err)
        self.assertNotIn(b"Traceback", err)
