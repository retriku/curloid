import ssl
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from curloid.http_client import get, post
from curloid.models import TransportError, ValidationError


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.paths.append(self.path)
        if self.path == "/slow":
            time.sleep(0.2)
            return
        status = {"/missing": 404, "/error": 500}.get(self.path, 200)
        self.send_response(status)
        self.send_header("X-Trace", "first")
        self.send_header("x-trace", "second")
        self.send_header("X-Empty", "")
        self.end_headers()
        self.wfile.write(b"body\x00\xff")

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path, self.headers["Content-Type"], data))
        self.send_response({"/redirect": 307, "/invalid": 422}.get(self.path, 201))
        self.send_header("Location", "/other")
        self.send_header("X-Trace", "created")
        self.end_headers()
        self.wfile.write(b"reply")

    def log_message(self, *args):
        pass


class TransportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Skip the HTTP server's reverse DNS lookup to keep the suite offline.
        with patch("socket.getfqdn", return_value="localhost"):
            server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.addClassCleanup(server.server_close)
        cls.base = f"http://127.0.0.1:{server.server_port}"
        cls.paths = server.paths = []
        cls.posts = server.posts = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)

    def test_exact_target(self):
        path = "/users/a%2Fb?q=tea%20%26%20cake&q=2"
        response = get(self.base + path + "#local")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body_bytes, b"body\x00\xff")
        self.assertEqual(response.headers[-3:], (
            ("X-Trace", "first"), ("x-trace", "second"), ("X-Empty", ""),
        ))
        self.assertEqual(self.paths[-1], path)

    def test_http_errors_preserve_body(self):
        for path, code in (("/missing", 404), ("/error", 500)):
            with self.subTest(path=path):
                response = get(self.base + path)
                self.assertEqual(response.status, code)
                self.assertEqual(response.body_bytes, b"body\x00\xff")

    def test_post_bytes_and_response_metadata(self):
        data = "雪 & cake".encode()
        response = post(self.base + "/create?q=a%2Fb", data, headers={"content-type": "test/custom"})
        self.assertEqual(self.posts[-1], ("/create?q=a%2Fb", "test/custom", data))
        self.assertEqual(response.status, 201)
        self.assertEqual(response.body_bytes, b"reply")
        self.assertIn(("X-Trace", "created"), response.headers)

    def test_empty_post_no_redirect_or_retry(self):
        for path, code in (("/redirect", 307), ("/invalid", 422)):
            before = len(self.posts)
            gets = len(self.paths)
            response = post(self.base + path, b"")
            self.assertEqual(response.status, code)
            self.assertEqual(response.body_bytes, b"reply")
            self.assertEqual(self.posts[before:], [(path, None, b"")])
            self.assertEqual(len(self.paths), gets)

    def test_timeout(self):
        with self.assertRaisesRegex(TransportError, "timed out"):
            get(self.base + "/slow", timeout=0.05)

    def test_cli(self):
        for path, code in (("/ok", 200), ("/missing", 404), ("/error", 500)):
            with self.subTest(path=path):
                result = subprocess.run(
                    [sys.executable, "-m", "curloid", "run", self.base + "/{id}",
                     "--var", "id=" + path[1:], "--timeout", "2"],
                    capture_output=True, timeout=5,
                )
                self.assertEqual(result.returncode, int(code >= 400))
                self.assertEqual(result.stdout, b"body\x00\xff")
                self.assertEqual(result.stderr, f"HTTP {code}\n".encode())

    def test_preview_stays_offline(self):
        before = len(self.paths)
        subprocess.run(
            [sys.executable, "-m", "curloid", "run", self.base, "--dry-run"],
            capture_output=True, check=True, timeout=5,
        )
        self.assertEqual(len(self.paths), before)


class IPv6Test(unittest.TestCase):
    @patch("curloid.http_client.HTTPConnection")
    def test_http_default_port(self, connection):
        get("http://[::1]/")
        connection.assert_called_once_with("::1", 80, timeout=10)

    @patch("curloid.http_client.HTTPSConnection")
    def test_https_default_port(self, connection):
        get("https://[::1]/")
        connection.assert_called_once_with("::1", 443, timeout=10)


class FailureTest(unittest.TestCase):
    @patch("curloid.http_client.HTTPConnection")
    def test_missing_host_rejected_before_connection(self, connection):
        with self.assertRaisesRegex(ValidationError, "host"):
            get("http:///missing-host")
        connection.assert_not_called()

    @patch("curloid.http_client.HTTPSConnection")
    def test_tls_and_connection_errors(self, connection):
        for failure in (ssl.SSLError("secret"), ConnectionRefusedError("secret")):
            with self.subTest(failure=failure):
                connection.return_value.request.side_effect = failure
                with self.assertRaises(TransportError) as error:
                    get("https://example.org/secret")
                connection.assert_called_with("example.org", 443, timeout=10)
                self.assertNotIn("secret", str(error.exception))
                self.assertNotIn("example.org", str(error.exception))
                connection.return_value.close.assert_called()

    def test_invalid_input(self):
        for url in ("file:///tmp/test", "ftp://example.org", "https://example.org/{x}"):
            with self.assertRaises(ValidationError):
                get(url)
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValidationError):
                get("http://example.org", timeout)
