"""Command dispatch and exit status checks without network or database access."""

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import call, patch

from curloid.__main__ import main
from curloid.models import Response, StorageError, TransportError


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.get = self.enterContext(patch("curloid.__main__.get"))
        self.factory = self.enterContext(patch("curloid.__main__.Store"))
        self.store = self.factory.return_value
        self.store.defaults.return_value = {}

    def invoke(self, *args, status=0):
        stdout = io.TextIOWrapper(io.BytesIO(), encoding="utf-8")
        stderr = io.StringIO()
        with patch("sys.argv", ["curloid", *args]), redirect_stdout(stdout), redirect_stderr(stderr):
            try:
                main()
            except SystemExit as error:
                code = error.code
            else:
                code = 0
        self.assertEqual(code, status, stderr.getvalue())
        stdout.flush()
        return stdout.buffer.getvalue(), stderr.getvalue()

    def test_one_off_request(self):
        self.get.return_value = Response(200, b"\x00\xff")
        result = self.invoke(
            "run", "https://example.org/{id}?q={q}",
            "--var", "id=a/b", "--var", "q=x=y", "--timeout", "2.5",
        )
        self.assertEqual(result, (b"\x00\xff", "HTTP 200\n"))
        self.get.assert_called_once_with("https://example.org/a%2Fb?q=x%3Dy", timeout=2.5, headers={})
        self.assertEqual(self.store.method_calls, [])

    def test_saved_request_preserves_error_body(self):
        self.store.load_http.return_value = ("https://example.org/{id}", ["tag=ETag"], [], [], None)
        self.get.return_value = Response(404, b"missing")
        result = self.invoke("run", "--saved", "item", "--var", "id=42", status=1)
        self.assertEqual(result, (b"missing", "HTTP 404\n"))
        self.store.load_http.assert_called_once_with("item")
        self.get.assert_called_once_with("https://example.org/42", timeout=10, headers={})

    def test_capture_is_opt_in_and_only_commits_on_success(self):
        for status in (200, 302, 500):
            self.get.return_value = Response(status, b"data", (("ETag", "v2"),))
            self.invoke("run", "https://example.org", "--capture-header", "tag=ETag",
                        status=int(status >= 400))
        self.store.set_vars.assert_called_once_with({"tag": "v2"}, None)

    def test_storage_commands_never_send(self):
        url = "https://example.org/{id}"
        self.invoke("--db", "other.db", "save", "item", url)
        self.factory.assert_called_once_with(Path("other.db"))
        self.invoke("save", "item", url, "--replace")
        self.store.names.return_value = ["a", "item"]
        self.assertEqual(self.invoke("list"), (b"a\nitem\n", ""))
        self.invoke("delete", "item")
        self.assertEqual(self.store.method_calls, [
            call.save("item", url, replace=False, headers=[], paths=[], request_headers=[], post_body=None),
            call.save("item", url, replace=True, headers=[], paths=[], request_headers=[], post_body=None),
            call.names(), call.delete("item"),
        ])
        self.get.assert_not_called()

    def test_invalid_input_never_writes_or_sends(self):
        url = "https://example.org/{id}"
        for args in (
            ("save", "item", "ftp://example.org", "--replace"),
            ("save", "item", url, "--rep"),
            ("run",),
            ("run", url, "--saved", "item"),
            ("run", url),
            ("run", url, "--var", "id=1", "--var", "id=2"),
            ("run", "https://example.org", "--timeout", "nan", "--dry-run"),
            ("run", "https://example.org", "--timeout", "0"),
        ):
            with self.subTest(args=args):
                out, err = self.invoke(*args, status=2)
                self.assertEqual(out, b"")
                self.assertIn("error:", err)
        self.get.assert_not_called()
        self.assertEqual(self.store.method_calls, [call.defaults(None)])

    def test_storage_failure_prevents_request(self):
        self.store.load_http.side_effect = StorageError("Unknown request")
        self.assertEqual(self.invoke("run", "--saved", "missing", status=1),
                         (b"", "curloid: Unknown request\n"))
        self.get.assert_not_called()

    def test_transport_failure(self):
        self.get.side_effect = TransportError("Request timed out")
        self.assertEqual(self.invoke("run", "https://example.org", status=1),
                         (b"", "curloid: Request timed out\n"))
