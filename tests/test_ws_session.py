"""Loopback session checks. The core suite runs without the optional dependency."""

import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from http import HTTPStatus
from pathlib import Path

from curloid.store import Store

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


@unittest.skipIf(serve is None, "Install requirements-ws.txt for WebSocket tests")
class SessionTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "messages.sqlite3"

    def start(self, handler, *, client=_CLIENT, **kwargs):
        server = self.enterContext(serve(handler, "127.0.0.1", 0, close_timeout=2, **kwargs))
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

    def test_commands_and_exact_text(self):
        Store(self.db).save_message("sample", '{"x": 1}')
        received = []

        def collect(ws):
            received.extend(ws)

        proc = self.start(collect)
        out, err = proc.communicate(
            b'/help\n/list\n/send unknown\n/send sample\n  padded  \n{"a":  2}\n\n/quit\nignored\n',
            timeout=8,
        )
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(out, b"")
        self.assertIn(b"/send", err)
        self.assertIn(b"sample", err)
        self.assertIn(b"Unknown message", err)
        self.assertEqual(received, ['{"x": 1}', "  padded  ", '{"a":  2}', ""])

    def test_eof_sends_last_line(self):
        received = []
        proc = self.start(lambda ws: received.extend(ws))
        _, err = proc.communicate(b"last line", timeout=8)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(received, ["last line"])

    def test_server_close_with_partial_input(self):
        release = threading.Event()

        def interact(ws):
            ws.send("unsolicited")
            ws.send(b"\x00\xff")
            release.wait(5)
            ws.close(reason="test-secret")

        proc = self.start(interact)
        self.addCleanup(release.set)
        proc.stdin.write(b"unfinished")
        proc.stdin.flush()
        self.assertEqual(proc.stdout.readline(), b"unsolicited\n")
        self.assertEqual(proc.stdout.readline(), b"base64:AP8=\n")
        release.set()
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertNotIn(b"test-secret", proc.stderr.read())

    @unittest.skipIf(sys.platform == "win32", "SIGINT delivery requires a POSIX child")
    def test_interrupt(self):
        def interact(ws):
            ws.send("ready")
            for _ in ws:
                pass

        proc = self.start(interact)
        self.assertEqual(proc.stdout.readline(), b"ready\n")
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertNotIn(b"Traceback", proc.stderr.read())

    def test_remote_close_with_unsupported_input_reader(self):
        client = """
import asyncio
from unittest.mock import Mock
asyncio.SelectorEventLoop.add_reader = Mock(side_effect=NotImplementedError)
""" + _CLIENT

        def interact(ws):
            ws.send("ready")
            ws.close()

        proc = self.start(interact, client=client)
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertEqual(proc.stdout.read(), b"ready\n")
        self.assertNotIn(b"Traceback", proc.stderr.read())

    def test_refuse_redirect_without_leaking_credentials(self):
        attempts = []

        def redirect(ws, request):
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
