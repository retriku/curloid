"""Exercise the CLI in fresh processes with an isolated database and server."""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from email.message import Message
from functools import cached_property
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import final
from unittest.mock import patch

from tests._typing import override

class RecordingServer(HTTPServer):
    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), RecordingHandler)
        self.received: list[Message] = []
        self.bodies: list[bytes] = []
        self.methods: list[str] = []
        self.hosts: list[str] = []
        self.targets: list[str] = []


@final
class RecordingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        assert isinstance(self.server, RecordingServer)
        self.server.targets.append(self.path)
        self.server.received.append(self.headers)
        self.server.methods.append(self.command)
        self.server.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(201)
        self.send_header("X-Request-ID", "created")
        self.end_headers()
        _ = self.wfile.write(b'{"id":42}')

    do_PUT = do_PATCH = do_DELETE = do_POST

    def do_GET(self):
        assert isinstance(self.server, RecordingServer)
        self.server.received.append(self.headers)
        self.server.targets.append(self.path)
        self.server.hosts.append(self.headers["Host"])
        self.send_response(404 if self.path == "/missing" else 200)
        if self.path == "/capture":
            self.send_header("X-Request-ID", "a/b")
            self.end_headers()
            _ = self.wfile.write(b'{"users":[{"id":42}]}')
            return
        self.end_headers()
        _ = self.wfile.write(self.path.encode("ascii"))

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


class WorkflowTest(unittest.TestCase):
    @cached_property
    def db(self) -> Path:
        directory = self.enterContext(tempfile.TemporaryDirectory())
        return Path(directory) / "requests.sqlite3"

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def port(self) -> int:
        return self.server.server_port

    @cached_property
    def server(self) -> RecordingServer:
        # Avoid reverse DNS during server setup.
        with patch("socket.getfqdn", return_value="localhost"):
            server = self.enterContext(RecordingServer())
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        return server

    def cli(self, *args: str, status: int = 0) -> subprocess.CompletedProcess[bytes]:
        result = subprocess.run(
            [sys.executable, "-m", "curloid", *args],
            env={**os.environ, "CURLOID_DB": str(self.db)},
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def test_saved_json_post_and_scoped_capture(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("var", "set", "team=a/b", "--env", "dev")
        _ = self.cli("var", "set", "name=雪")
        _ = self.cli("save", "create", self.base + "/{team}", "-X", "post",
                     "--json", '{"name":"{name}","team":"{team}"}', "-H", "X-Team: {team}",
                 "--capture-header", "ref=X-Request-ID", "--capture-json", "id=$.id")
        run = ("run", "--saved", "create", "--env", "dev")
        preview = self.cli(*run, "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/a%2Fb")
        self.assertEqual(self.server.targets, [])
        name = 'A "quoted" 雪\n{team}'
        result = self.cli(*run, "--var", "name=" + name)
        self.assertEqual(result.stdout, b'{"id":42}')
        self.assertEqual(result.stderr, b"HTTP 201\n")
        self.assertEqual(json.loads(self.server.bodies[0]), {"name": name, "team": "a/b"})
        self.assertEqual(self.server.received[0]["X-Team"], "a/b")
        self.assertEqual(self.server.received[0]["Content-Type"], "application/json")
        _ = self.cli("run", self.base + "/{ref}/{id}", "--env", "dev")
        self.assertEqual(self.server.targets, ["/a%2Fb", "/created/42"])
        _ = self.cli(*run, "-X", "GET", status=1)
        # The GET response is plain text, so the saved JSON capture fails.
        self.assertEqual(len(self.server.bodies), 1)
        self.assertIsNone(self.server.received[-1].get("Content-Type"))
        _ = self.cli(*run, "-d", "raw={team}", "-H", "content-type: application/custom")
        self.assertEqual(self.server.bodies[-1], b"raw=a/b")
        self.assertEqual(self.server.received[-1].get_all("Content-Type"), ["application/custom"])
        _ = self.cli(*run)
        self.assertEqual(json.loads(self.server.bodies[-1]), {"name": "雪", "team": "a/b"})

    def test_saved_methods_and_one_time_overrides(self):
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                _ = self.cli("save", method, self.base + "/{id}", "-X", method.lower(),
                             "--json", '{"name":"{name}"}', "--capture-header", "ref=X-Request-ID")
                run = ("run", "--saved", method, "--var", "id=42")
                count = len(self.server.methods)
                _ = self.cli(*run, "--var", "name=Ada", "--dry-run")
                _ = self.cli(*run, "--json", "invalid", status=2)
                self.assertEqual(len(self.server.methods), count)
                _ = self.cli(*run, "--data", "new")
                _ = self.cli(*run, "--method", "POST")
                _ = self.cli(*run, "--var", "name=Ada")
                self.assertEqual(self.server.methods[-3:], [method, "POST", method])
                self.assertEqual(self.server.bodies[-3:], [b"new", b"", b'{"name":"Ada"}'])
                self.assertEqual(self.server.received[-1]["Content-Type"], "application/json")
                preview = self.cli("run", self.base + "/{ref}", "--dry-run")
                self.assertEqual(preview.stdout.decode().strip(), self.base + "/created")
        _ = self.cli("run", self.base, "-X", "DELETE")
        self.assertEqual(self.server.methods[-1], "DELETE")
        self.assertEqual(self.server.bodies[-1], b"")
        self.assertIsNone(self.server.received[-1].get("Content-Type"))

    def test_post_selection_and_validation(self):
        for flags in (("-X", "GET", "-d", "x"), ("--json", "{"), ("--json", "{}", "-d", "x"),
                      ("-d", "{missing}"), ("--json", '{"name":"{missing}"}')):
            _ = self.cli("run", self.base, *flags, status=2)
        self.assertEqual(self.server.targets, [])
        _ = self.cli("run", self.base, "--method", "POST")
        _ = self.cli("run", self.base, "--data", "café")
        self.assertEqual(self.server.bodies, [b"", "café".encode()])
        self.assertEqual(self.server.received[-1]["Content-Type"], "text/plain; charset=utf-8")

    def test_saved_headers_use_current_captures_without_url_encoding(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("save", "profile", self.base + "/profile",
                     "-H", "Authorization: Bearer {token}", "--header", "Accept: application/json",
                 "--capture-header", "server=Server")
        run = ("run", "--saved", "profile", "--env", "dev")
        _ = self.cli(*run, status=2)
        self.assertEqual(self.server.targets, [])
        _ = self.cli("run", self.base + "/capture", "--env", "dev",
                     "--capture-header", "token=X-Request-ID")
        preview = self.cli(*run, "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/profile")
        self.assertEqual(preview.stderr, b"")
        _ = self.cli(*run)
        self.assertEqual(self.server.received[-1]["Authorization"], "Bearer a/b")
        self.assertEqual(self.server.received[-1]["Accept"], "application/json")
        self.assertIn(b"server", self.cli("var", "list", "--env", "dev").stdout)
        _ = self.cli("run", self.base + "/capture", "--env", "dev",
                     "--capture-json", "token=$.users[0].id")
        _ = self.cli(*run, "-H", "authorization: once")
        self.assertEqual(self.server.received[-1].get_all("Authorization"), ["once"])
        _ = self.cli(*run)
        self.assertEqual(self.server.received[-1]["Authorization"], "Bearer 42")
        _ = self.cli("run", "--saved", "profile", status=2)
        self.assertEqual(self.server.targets, ["/capture", "/profile", "/capture", "/profile", "/profile"])

    def test_url_and_header_share_a_variable(self):
        _ = self.cli("run", self.base + "/{part}", "-H", "X-Part: {part}", "--var", "part=a/b")
        self.assertEqual(self.server.received[0]["X-Part"], "a/b")
        self.assertEqual(self.server.targets, ["/a%2Fb"])

    def test_bad_header_value_never_sends_or_prints(self):
        result = self.cli("run", self.base, "-H", "Authorization: Bearer {token}",
                          "--var", "token=private-value\r\nX-Fake: yes", status=2)
        self.assertNotIn(b"private-value", result.stderr + result.stdout)
        self.assertEqual(self.server.targets, [])

    def test_capture_then_reuse_in_environment(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("var", "set", "id=old")
        _ = self.cli("save", "lookup", self.base + "/capture",
                     "--capture-header", "rid=x-request-id", "--capture-json", "id=$.users[0].id")
        run = ("run", "--saved", "lookup", "--env", "dev")
        _ = self.cli(*run, "--dry-run")
        _ = self.cli(*run, "--capture-header", "id=ETag", status=2)
        _ = self.cli("run", self.base, "--capture-json", "id=$..bad", status=2)
        self.assertEqual(self.server.targets, [])
        self.assertEqual(self.cli("var", "list", "--env", "dev").stdout, b"")
        result = self.cli(*run, "--capture-json", "copy=$.users[0].id")
        self.assertEqual(result.stdout, b'{"users":[{"id":42}]}')
        self.assertEqual(result.stderr, b"HTTP 200\n")
        _ = self.cli("run", self.base + "/users/{id}?rid={rid}&copy={copy}", "--env", "dev")
        self.assertEqual(self.server.targets, ["/capture", "/users/42?rid=a%2Fb&copy=42"])
        preview = self.cli("run", self.base + "/{id}", "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/old")

    def test_capture_failures_preserve_values_and_output(self):
        _ = self.cli("var", "set", "rid=old")
        result = self.cli("run", self.base + "/capture", "--capture-header", "rid=X-Request-ID",
                          "--capture-json", "id=$.absent", status=1)
        self.assertEqual(result.stdout, b'{"users":[{"id":42}]}')
        self.assertNotIn(b"a/b", result.stderr)
        _ = self.cli("run", self.base + "/missing", "--capture-header", "rid=Server", status=1)
        preview = self.cli("run", self.base + "/{rid}", "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/old")
        self.assertEqual(self.cli("var", "list").stdout, b"rid\n")

    def test_reuse_template_across_processes(self):
        template = self.base + "/users/{id}?lang={lang}"
        _ = self.cli("save", "user", template)
        self.assertEqual(self.cli("list").stdout, b"user\n")
        self.assertEqual(self.server.targets, [])

        for user, lang, target in (
            ("42", "en", "/users/42?lang=en"),
            ("a/b", "fr & en", "/users/a%2Fb?lang=fr%20%26%20en"),
        ):
            result = self.cli("run", "--saved", "user", "--var", f"id={user}",
                              "--var", f"lang={lang}")
            self.assertEqual(result.stdout, target.encode("ascii"))
            self.assertEqual(result.stderr, b"HTTP 200\n")
        self.assertEqual(self.server.targets, ["/users/42?lang=en", "/users/a%2Fb?lang=fr%20%26%20en"])
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT name, template FROM requests").fetchall()
        self.assertEqual(rows, [("user", template)])

    def test_missing_variable_and_deleted_name_never_send(self):
        _ = self.cli("save", "user", self.base + "/users/{id}")
        missing = self.cli("run", "--saved", "user", status=2)
        self.assertIn(b"Missing variables: id", missing.stderr)
        _ = self.cli("delete", "user")
        deleted = self.cli("run", "--saved", "user", "--var", "id=42", status=1)
        self.assertIn(b"Unknown request", deleted.stderr)
        self.assertEqual(self.cli("list").stdout, b"")
        self.assertEqual(self.server.targets, [])

    def test_plain_url_and_http_error(self):
        success = self.cli("run", self.base + "/plain?x=1")
        self.assertEqual(success.stdout, b"/plain?x=1")
        self.assertEqual(success.stderr, b"HTTP 200\n")
        failure = self.cli("run", self.base + "/missing", status=1)
        self.assertEqual(failure.stdout, b"/missing")
        self.assertEqual(failure.stderr, b"HTTP 404\n")
        self.assertEqual(self.server.targets, ["/plain?x=1", "/missing"])
        self.assertFalse(self.db.exists())

    def test_shared_initial_cli(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("var", "set", "id=global", "--initial")
        _ = self.cli("var", "set", "id=first", "--env", "dev", "--initial")
        _ = self.cli("var", "set", "id=local", "--env", "dev")
        _ = self.cli("var", "set", "private=secret", "--env", "dev")
        self.assertEqual(self.cli("var", "list", "--env", "dev", "--initial").stdout, b"id\n")
        args = ("run", self.base + "/{id}", "--env", "dev")
        _ = self.cli(*args)
        _ = self.cli("var", "unset", "id", "--env", "dev")
        _ = self.cli(*args)
        _ = self.cli("var", "unset", "id", "--env", "dev", "--initial")
        _ = self.cli(*args)
        self.assertEqual(self.server.targets, ["/local", "/first", "/global"])

    def test_environment_overrides_and_fallback(self):
        template = self.base + "/users/{id}?lang={lang}"
        _ = self.cli("save", "user", template)
        _ = self.cli("env", "create", "dev")
        _ = self.cli("env", "create", "stage")
        _ = self.cli("var", "set", "id=100")
        _ = self.cli("var", "set", "lang=en")
        _ = self.cli("var", "set", "id=a/b", "--env", "dev")
        _ = self.cli("var", "set", "lang=fr", "--env", "stage")
        saved = ("run", "--saved", "user")
        preview = self.cli(*saved, "--env", "dev", "--dry-run")
        self.assertEqual(preview.stdout.decode(), self.base + "/users/a%2Fb?lang=en\n")
        self.assertEqual(self.server.targets, [])

        _ = self.cli(*saved, "--env", "dev", "--var", "id=42")
        _ = self.cli(*saved, "--env", "dev")
        _ = self.cli("run", template, "--env", "stage")
        _ = self.cli(*saved)
        _ = self.cli("var", "unset", "id", "--env", "dev")
        _ = self.cli(*saved, "--env", "dev")
        _ = self.cli("env", "delete", "dev")
        _ = self.cli(*saved, "--env", "stage")
        self.assertEqual(self.server.targets, [
            "/users/42?lang=en", "/users/a%2Fb?lang=en",
            "/users/100?lang=fr", "/users/100?lang=en",
            "/users/100?lang=en", "/users/100?lang=fr",
        ])

    def test_invalid_scopes_and_variables_never_send(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("var", "set", "id=42", "--env", "dev")
        _ = self.cli("var", "set", "id=7")
        url = self.base + "/users/{id}"
        _ = self.cli("run", url, "--env", "dev", "--var", "bad=1", status=2)
        _ = self.cli("run", url, "--env", "dev", "--var", "id=", "--var", "id=9", status=2)
        _ = self.cli("env", "delete", "dev")
        _ = self.cli("run", url, "--env", "dev", "--var", "id=5", status=1)
        _ = self.cli("var", "unset", "id")
        _ = self.cli("run", url, status=2)
        self.assertEqual(self.server.targets, [])

    def test_saved_host_selection(self):
        template = f"http://{{Host}}:{self.port}/users/{{id}}?q={{term}}"
        _ = self.cli("save", "user", template)
        _ = self.cli("var", "set", "Host=127.0.0.1")
        for env, host in (("dev", "localhost"), ("prod", "127.0.0.1")):
            _ = self.cli("env", "create", env)
            _ = self.cli("var", "set", "Host=" + host, "--env", env)
        run = ("run", "--saved", "user", "--var", "id=a/b", "--var", "term=tea & cake")
        target = "/users/a%2Fb?q=tea%20%26%20cake"
        preview = self.cli(*run, "--env", "dev", "--dry-run")
        self.assertEqual(preview.stdout.decode(), f"http://localhost:{self.port}{target}\n")
        self.assertEqual(self.server.targets, [])
        _ = self.cli(*run, "--env", "dev")
        _ = self.cli(*run, "--env", "prod")
        _ = self.cli(*run, "--env", "prod", "--var", "Host=localhost")
        _ = self.cli(*run, "--env", "prod")
        _ = self.cli(*run)
        hosts = ["localhost", "127.0.0.1", "localhost", "127.0.0.1", "127.0.0.1"]
        self.assertEqual(self.server.hosts, [f"{host}:{self.port}" for host in hosts])
        self.assertEqual(self.server.targets, [target] * len(hosts))

    def test_invalid_host_never_sends(self):
        _ = self.cli("save", "user", f"http://{{host}}:{self.port}/")
        run = ("run", "--saved", "user")
        _ = self.cli(*run, status=2)
        _ = self.cli("var", "set", "host=127.0.0.1")
        for host in ("", "user@localhost", "localhost:80", "localhost/", "localhost?x",
                     "localhost#x", "https://localhost", "bad..name"):
            with self.subTest(host=host):
                _ = self.cli(*run, "--var", "host=" + host, status=2)
        _ = self.cli("var", "set", "host=localhost/path")
        _ = self.cli(*run, "--dry-run", status=2)
        self.assertEqual(self.server.targets, [])

    def test_environment_scheme_host_and_port(self):
        _ = self.cli("save", "base", "{scheme}://{host}:{port}")
        for env, scheme, host, port in (
            ("dev", "http", "localhost", "8080"),
            ("prod", "https", "api.example.com", ""),
        ):
            _ = self.cli("env", "create", env)
            for pair in (f"scheme={scheme}", f"host={host}", f"port={port}"):
                _ = self.cli("var", "set", pair, "--env", env)
        run = ("run", "--saved", "base")
        _ = self.cli("var", "set", "port=3000")
        dev = self.cli(*run, "--env", "dev", "--dry-run")
        prod = self.cli(*run, "--env", "prod", "--dry-run")
        self.assertEqual(dev.stdout, b"http://localhost:8080\n")
        self.assertEqual(prod.stdout, b"https://api.example.com\n")
        override = self.cli(*run, "--env", "dev", "--var", "port=", "--dry-run")
        self.assertEqual(override.stdout, b"http://localhost\n")
        for value in ("scheme=ftp", "port=0", "port=65536", "port=80/path"):
            _ = self.cli(*run, "--env", "dev", "--var", value, status=2)
        _ = self.cli("var", "unset", "port")
        _ = self.cli(*run, "--var", "host=localhost", "--var", "scheme=http", status=2)
        self.assertEqual(self.server.targets, [])
        _ = self.cli(*run, "--env", "dev", "--var", f"port={self.port}")
        self.assertEqual(self.server.hosts, [f"localhost:{self.port}"])
        self.assertEqual(self.server.targets, ["/"])
        self.assertEqual(self.cli(*run, "--env", "dev", "--dry-run").stdout, dev.stdout)

    def test_saved_and_direct_base_urls(self):
        _ = self.cli("save", "users", "{baseUrl}/users")
        _ = self.cli("var", "set", "baseUrl=" + self.base + "/global")
        for env, url in (("dev", "http://localhost:8080"), ("prod", "https://api.example.com")):
            _ = self.cli("env", "create", env)
            _ = self.cli("var", "set", "baseUrl=" + url, "--env", env)
            preview = self.cli("run", "--saved", "users", "--env", env, "--dry-run")
            self.assertEqual(preview.stdout.decode(), url + "/users\n")
        for bad in ("", self.base + "/?q=x", self.base + "/{id}", self.base + "#"):
            _ = self.cli("run", "--saved", "users", "--env", "dev", "--var", "baseUrl=" + bad, status=2)
        _ = self.cli("run", "{missing}/users", status=2)
        self.assertEqual(self.server.targets, [])
        _ = self.cli("run", "--saved", "users", "--env", "dev", "--var", "baseUrl=" + self.base + "/v1/")
        _ = self.cli("run", "{baseUrl}/users/{id}?q={term}", "--var", "id=a/b", "--var", "term=a&b")
        self.assertEqual(self.server.targets, ["/v1/users", "/global/users/a%2Fb?q=a%26b"])
