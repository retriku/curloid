import gzip
import zlib
import ssl
import subprocess
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import ClassVar
from unittest.mock import Mock, patch

from curloid.compression import accept_encoding, decode_response
from curloid.http_client import get, post
from curloid.models import TransportError, ValidationError
from tests._typing import override


class RecordingServer(ThreadingHTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.paths: list[str] = []
        self.posts: list[tuple[str, str | None, bytes]] = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        assert isinstance(self.server, RecordingServer)
        self.server.paths.append(self.path)
        if self.path == "/compressed":
            self.send_response(200)
            self.send_header("X-Accept", "|".join(self.headers.get_all("Accept-Encoding", [])))
            self.send_header("Content-Encoding", "GZip")
            self.end_headers()
            _ = self.wfile.write(gzip.compress(b"hello"))
            return
        if self.path == "/slow":
            time.sleep(0.2)
            return
        status = {"/missing": 404, "/error": 500}.get(self.path, 200)
        self.send_response(status)
        self.send_header("X-Trace", "first")
        self.send_header("x-trace", "second")
        self.send_header("X-Empty", "")
        self.end_headers()
        _ = self.wfile.write(b"body\x00\xff")

    def do_POST(self):
        assert isinstance(self.server, RecordingServer)
        data = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.posts.append((self.path, self.headers["Content-Type"], data))
        self.send_response({"/redirect": 307, "/invalid": 422}.get(self.path, 201))
        self.send_header("Location", "/other")
        self.send_header("X-Trace", "created")
        self.end_headers()
        _ = self.wfile.write(b"reply")

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


class TransportTest(unittest.TestCase):
    base: ClassVar[str]
    server: ClassVar[RecordingServer]

    @classmethod
    @override
    def setUpClass(cls) -> None:
        # Skip the HTTP server's reverse DNS lookup to keep the suite offline.
        with patch("socket.getfqdn", return_value="localhost"):
            server = RecordingServer()
        cls.addClassCleanup(server.server_close)
        cls.base = f"http://127.0.0.1:{server.server_port}"
        cls.server = server
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cls.addClassCleanup(thread.join)
        cls.addClassCleanup(server.shutdown)

    def test_compression_negotiation_and_cli(self):
        url = self.base + "/compressed"
        result = get(url)
        self.assertIn(("X-Accept", accept_encoding()), result.headers)
        self.assertIn(("Content-Encoding", "GZip"), result.headers)
        self.assertEqual(result.body_bytes, b"hello")
        override = get(url, headers={"accept-encoding": "gzip"})
        self.assertIn(("X-Accept", "gzip"), override.headers)
        cli = subprocess.run([sys.executable, "-m", "curloid", "run", url],
                             capture_output=True, check=True, timeout=5)
        self.assertEqual(cli.stdout, b"hello")
        size = len(gzip.compress(b"hello"))
        self.assertEqual(cli.stderr, f"HTTP 200\n{size} B compressed, 5 B uncompressed\n".encode())

    def test_exact_target(self):
        path = "/users/a%2Fb?q=tea%20%26%20cake&q=2"
        response = get(self.base + path + "#local")
        self.assertEqual(response.status, 200)
        self.assertEqual(response.body_bytes, b"body\x00\xff")
        self.assertEqual(response.headers[-3:], (
            ("X-Trace", "first"), ("x-trace", "second"), ("X-Empty", ""),
        ))
        self.assertEqual(self.server.paths[-1], path)

    def test_http_errors_preserve_body(self):
        for path, code in (("/missing", 404), ("/error", 500)):
            with self.subTest(path=path):
                response = get(self.base + path)
                self.assertEqual(response.status, code)
                self.assertEqual(response.body_bytes, b"body\x00\xff")

    def test_post_bytes_and_response_metadata(self):
        data = "雪 & cake".encode()
        response = post(self.base + "/create?q=a%2Fb", data, headers={"content-type": "test/custom"})
        self.assertEqual(self.server.posts[-1], ("/create?q=a%2Fb", "test/custom", data))
        self.assertEqual(response.status, 201)
        self.assertEqual(response.body_bytes, b"reply")
        self.assertIn(("X-Trace", "created"), response.headers)

    def test_empty_post_no_redirect_or_retry(self):
        for path, code in (("/redirect", 307), ("/invalid", 422)):
            before = len(self.server.posts)
            gets = len(self.server.paths)
            response = post(self.base + path, b"")
            self.assertEqual(response.status, code)
            self.assertEqual(response.body_bytes, b"reply")
            self.assertEqual(self.server.posts[before:], [(path, None, b"")])
            self.assertEqual(len(self.server.paths), gets)

    def test_timeout(self):
        with self.assertRaisesRegex(TransportError, "timed out"):
            _ = get(self.base + "/slow", timeout=0.05)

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
        before = len(self.server.paths)
        _ = subprocess.run(
            [sys.executable, "-m", "curloid", "run", self.base, "--dry-run"],
            capture_output=True, check=True, timeout=5,
        )
        self.assertEqual(len(self.server.paths), before)


def decode_body(data: bytes, headers: tuple[tuple[str, str], ...]) -> bytes:
    return decode_response(200, data, headers).body_bytes


class CompressionTest(unittest.TestCase):
    def test_sizes_count_payload_bytes_once(self):
        body = "東京".encode()
        payload = zlib.compress(gzip.compress(body))
        response = decode_response(422, payload, (("Content-Encoding", "gzip, deflate"),))
        self.assertEqual(response.compressed_size, len(payload))
        self.assertEqual(response.body_bytes, body)
        self.assertIsNone(decode_response(200, body, (("Content-Encoding", "identity"),)).compressed_size)
        self.assertIsNone(decode_response(204, b"", (("Content-Encoding", "gzip"),)).compressed_size)

    def test_deflate_and_stacked_encodings(self):
        headers = (("content-encoding", "identity, gzip"), ("Content-Encoding", "deflate"))
        data = gzip.compress(b"hello")
        for bits in (15, -15):
            self.assertEqual(decode_body(zlib.compress(data, wbits=bits), headers), b"hello")
        self.assertEqual(decode_body(b"", headers), b"")

    @unittest.skipUnless("br" in accept_encoding(), "Install requirements-br.txt")
    def test_brotli(self):
        self.assertEqual(accept_encoding(), "gzip, br, deflate")
        encoded = bytes.fromhex("0b028068656c6c6f03")
        headers = (("Content-Encoding", "br"),)
        self.assertEqual(decode_body(encoded, headers), b"hello")
        with self.assertRaises(TransportError):
            _ = decode_body(encoded[:-1], headers)

    def test_without_brotli(self):
        with patch("curloid.compression._brotli", None):
            self.assertEqual(accept_encoding(), "gzip, deflate")
            with self.assertRaisesRegex(TransportError, "requirements-br"):
                _ = decode_body(b"data", (("Content-Encoding", "br"),))

    def test_invalid_and_oversized(self):
        for coding in ("gzip", "deflate", "unknown"):
            with self.assertRaises(TransportError):
                _ = decode_body(b"invalid", (("Content-Encoding", coding),))
        with patch("curloid.compression._LIMIT", 4):
            for coding, data in (("gzip", gzip.compress(b"hello")), ("deflate", zlib.compress(b"hello"))):
                with self.assertRaisesRegex(TransportError, "exceeds"):
                    _ = decode_body(data, (("Content-Encoding", coding),))


class IPv6Test(unittest.TestCase):
    @patch("curloid.http_client.HTTPConnection")
    def test_http_default_port(self, connection: Mock):
        _ = get("http://[::1]/")
        connection.assert_called_once_with("::1", 80, timeout=10)

    @patch("curloid.http_client.HTTPSConnection")
    def test_https_default_port(self, connection: Mock):
        _ = get("https://[::1]/")
        connection.assert_called_once_with("::1", 443, timeout=10)


class FailureTest(unittest.TestCase):
    @patch("curloid.http_client.HTTPConnection")
    def test_missing_host_rejected_before_connection(self, connection: Mock):
        with self.assertRaisesRegex(ValidationError, "host"):
            _ = get("http:///missing-host")
        connection.assert_not_called()

    @patch("curloid.http_client.HTTPSConnection")
    def test_tls_and_connection_errors(self, connection: Mock):
        for failure in (ssl.SSLError("secret"), ConnectionRefusedError("secret")):
            with self.subTest(failure=failure):
                request = Mock(side_effect=failure)
                close = Mock()
                connection.return_value = Mock(request=request, close=close)
                with self.assertRaises(TransportError) as error:
                    _ = get("https://example.org/secret")
                connection.assert_called_with("example.org", 443, timeout=10)
                self.assertNotIn("secret", str(error.exception))
                self.assertNotIn("example.org", str(error.exception))
                close.assert_called()

    def test_invalid_input(self):
        for url in ("file:///tmp/test", "ftp://example.org", "https://example.org/{x}"):
            with self.assertRaises(ValidationError):
                _ = get(url)
        for timeout in (0, -1, float("inf"), float("nan")):
            with self.assertRaises(ValidationError):
                _ = get("http://example.org", timeout)
