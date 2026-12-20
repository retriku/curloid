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
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch


class RecordingHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.targets.append(self.path)
        self.server.received.append(self.headers)
        self.server.bodies.append(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(201)
        self.send_header("X-Request-ID", "created")
        self.end_headers()
        self.wfile.write(b'{"id":42}')

    def do_GET(self):
        self.server.received.append(self.headers)
        self.server.targets.append(self.path)
        self.server.hosts.append(self.headers["Host"])
        self.send_response(404 if self.path == "/missing" else 200)
        if self.path == "/capture":
            self.send_header("X-Request-ID", "a/b")
            self.end_headers()
            self.wfile.write(b'{"users":[{"id":42}]}')
            return
        self.end_headers()
        self.wfile.write(self.path.encode("ascii"))

    def log_message(self, *args):
        pass


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(directory) / "requests.sqlite3"
        # Avoid reverse DNS during server setup.
        with patch("socket.getfqdn", return_value="localhost"):
            server = self.enterContext(HTTPServer(("127.0.0.1", 0), RecordingHandler))
        self.base = f"http://127.0.0.1:{server.server_port}"
        self.port = server.server_port
        self.received = server.received = []
        self.bodies = server.bodies = []
        self.hosts = server.hosts = []
        self.targets = server.targets = []
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    def cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-m", "curloid", *args],
            env={**os.environ, "CURLOID_DB": str(self.db)},
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def test_saved_json_post_and_scoped_capture(self):
        self.cli("env", "create", "dev")
        self.cli("var", "set", "team=a/b", "--env", "dev")
        self.cli("var", "set", "name=雪")
        self.cli("save", "create", self.base + "/{team}", "-X", "post",
                 "--json", '{"name":"{name}","team":"{team}"}', "-H", "X-Team: {team}",
                 "--capture-header", "ref=X-Request-ID", "--capture-json", "id=$.id")
        run = ("run", "--saved", "create", "--env", "dev")
        preview = self.cli(*run, "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/a%2Fb")
        self.assertEqual(self.targets, [])
        name = 'A "quoted" 雪\n{team}'
        result = self.cli(*run, "--var", "name=" + name)
        self.assertEqual(result.stdout, b'{"id":42}')
        self.assertEqual(result.stderr, b"HTTP 201\n")
        self.assertEqual(json.loads(self.bodies[0]), {"name": name, "team": "a/b"})
        self.assertEqual(self.received[0]["X-Team"], "a/b")
        self.assertEqual(self.received[0]["Content-Type"], "application/json")
        self.cli("run", self.base + "/{ref}/{id}", "--env", "dev")
        self.assertEqual(self.targets, ["/a%2Fb", "/created/42"])
        self.cli(*run, "-X", "GET", status=1)
        # The GET response is plain text, so the saved JSON capture fails.
        self.assertEqual(len(self.bodies), 1)
        self.assertIsNone(self.received[-1].get("Content-Type"))
        self.cli(*run, "-d", "raw={team}", "-H", "content-type: application/custom")
        self.assertEqual(self.bodies[-1], b"raw=a/b")
        self.assertEqual(self.received[-1].get_all("Content-Type"), ["application/custom"])
        self.cli(*run)
        self.assertEqual(json.loads(self.bodies[-1])["name"], "雪")

    def test_post_selection_and_validation(self):
        for flags in (("-X", "GET", "-d", "x"), ("--json", "{"), ("--json", "{}", "-d", "x"),
                      ("-d", "{missing}"), ("--json", '{"name":"{missing}"}')):
            self.cli("run", self.base, *flags, status=2)
        self.assertEqual(self.targets, [])
        self.cli("run", self.base, "--method", "POST")
        self.cli("run", self.base, "--data", "café")
        self.assertEqual(self.bodies, [b"", "café".encode()])
        self.assertEqual(self.received[-1]["Content-Type"], "text/plain; charset=utf-8")

    def test_saved_headers_use_current_captures_without_url_encoding(self):
        self.cli("env", "create", "dev")
        self.cli("save", "profile", self.base + "/profile",
                 "-H", "Authorization: Bearer {token}", "--header", "Accept: application/json",
                 "--capture-header", "server=Server")
        run = ("run", "--saved", "profile", "--env", "dev")
        self.cli(*run, status=2)
        self.assertEqual(self.targets, [])
        self.cli("run", self.base + "/capture", "--env", "dev",
                 "--capture-header", "token=X-Request-ID")
        preview = self.cli(*run, "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/profile")
        self.assertEqual(preview.stderr, b"")
        self.cli(*run)
        self.assertEqual(self.received[-1]["Authorization"], "Bearer a/b")
        self.assertEqual(self.received[-1]["Accept"], "application/json")
        self.assertIn(b"server", self.cli("var", "list", "--env", "dev").stdout)
        self.cli("run", self.base + "/capture", "--env", "dev",
                 "--capture-json", "token=$.users[0].id")
        self.cli(*run, "-H", "authorization: once")
        self.assertEqual(self.received[-1].get_all("Authorization"), ["once"])
        self.cli(*run)
        self.assertEqual(self.received[-1]["Authorization"], "Bearer 42")
        self.cli("run", "--saved", "profile", status=2)
        self.assertEqual(self.targets, ["/capture", "/profile", "/capture", "/profile", "/profile"])

    def test_url_and_header_share_a_variable(self):
        self.cli("run", self.base + "/{part}", "-H", "X-Part: {part}", "--var", "part=a/b")
        self.assertEqual(self.received[0]["X-Part"], "a/b")
        self.assertEqual(self.targets, ["/a%2Fb"])

    def test_bad_header_value_never_sends_or_prints(self):
        result = self.cli("run", self.base, "-H", "Authorization: Bearer {token}",
                          "--var", "token=private-value\r\nX-Fake: yes", status=2)
        self.assertNotIn(b"private-value", result.stderr + result.stdout)
        self.assertEqual(self.targets, [])

    def test_capture_then_reuse_in_environment(self):
        self.cli("env", "create", "dev")
        self.cli("var", "set", "id=old")
        self.cli("save", "lookup", self.base + "/capture",
                 "--capture-header", "rid=x-request-id", "--capture-json", "id=$.users[0].id")
        run = ("run", "--saved", "lookup", "--env", "dev")
        self.cli(*run, "--dry-run")
        self.cli(*run, "--capture-header", "id=ETag", status=2)
        self.cli("run", self.base, "--capture-json", "id=$..bad", status=2)
        self.assertEqual(self.targets, [])
        self.assertEqual(self.cli("var", "list", "--env", "dev").stdout, b"")
        result = self.cli(*run, "--capture-json", "copy=$.users[0].id")
        self.assertEqual(result.stdout, b'{"users":[{"id":42}]}')
        self.assertEqual(result.stderr, b"HTTP 200\n")
        self.cli("run", self.base + "/users/{id}?rid={rid}&copy={copy}", "--env", "dev")
        self.assertEqual(self.targets, ["/capture", "/users/42?rid=a%2Fb&copy=42"])
        preview = self.cli("run", self.base + "/{id}", "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/old")

    def test_capture_failures_preserve_values_and_output(self):
        self.cli("var", "set", "rid=old")
        result = self.cli("run", self.base + "/capture", "--capture-header", "rid=X-Request-ID",
                          "--capture-json", "id=$.absent", status=1)
        self.assertEqual(result.stdout, b'{"users":[{"id":42}]}')
        self.assertNotIn(b"a/b", result.stderr)
        self.cli("run", self.base + "/missing", "--capture-header", "rid=Server", status=1)
        preview = self.cli("run", self.base + "/{rid}", "--dry-run")
        self.assertEqual(preview.stdout.decode().strip(), self.base + "/old")
        self.assertEqual(self.cli("var", "list").stdout, b"rid\n")

    def test_reuse_template_across_processes(self):
        template = self.base + "/users/{id}?lang={lang}"
        self.cli("save", "user", template)
        self.assertEqual(self.cli("list").stdout, b"user\n")
        self.assertEqual(self.targets, [])

        for user, lang, target in (
            ("42", "en", "/users/42?lang=en"),
            ("a/b", "fr & en", "/users/a%2Fb?lang=fr%20%26%20en"),
        ):
            result = self.cli("run", "--saved", "user", "--var", f"id={user}",
                              "--var", f"lang={lang}")
            self.assertEqual(result.stdout, target.encode("ascii"))
            self.assertEqual(result.stderr, b"HTTP 200\n")
        self.assertEqual(self.targets, ["/users/42?lang=en", "/users/a%2Fb?lang=fr%20%26%20en"])
        with closing(sqlite3.connect(self.db)) as db:
            rows = db.execute("SELECT name, template FROM requests").fetchall()
        self.assertEqual(rows, [("user", template)])

    def test_missing_variable_and_deleted_name_never_send(self):
        self.cli("save", "user", self.base + "/users/{id}")
        missing = self.cli("run", "--saved", "user", status=2)
        self.assertIn(b"Missing variables: id", missing.stderr)
        self.cli("delete", "user")
        deleted = self.cli("run", "--saved", "user", "--var", "id=42", status=1)
        self.assertIn(b"Unknown request", deleted.stderr)
        self.assertEqual(self.cli("list").stdout, b"")
        self.assertEqual(self.targets, [])

    def test_plain_url_and_http_error(self):
        success = self.cli("run", self.base + "/plain?x=1")
        self.assertEqual(success.stdout, b"/plain?x=1")
        self.assertEqual(success.stderr, b"HTTP 200\n")
        failure = self.cli("run", self.base + "/missing", status=1)
        self.assertEqual(failure.stdout, b"/missing")
        self.assertEqual(failure.stderr, b"HTTP 404\n")
        self.assertEqual(self.targets, ["/plain?x=1", "/missing"])
        self.assertFalse(self.db.exists())

    def test_environment_overrides_and_fallback(self):
        template = self.base + "/users/{id}?lang={lang}"
        self.cli("save", "user", template)
        self.cli("env", "create", "dev")
        self.cli("env", "create", "stage")
        self.cli("var", "set", "id=100")
        self.cli("var", "set", "lang=en")
        self.cli("var", "set", "id=a/b", "--env", "dev")
        self.cli("var", "set", "lang=fr", "--env", "stage")
        saved = ("run", "--saved", "user")
        preview = self.cli(*saved, "--env", "dev", "--dry-run")
        self.assertEqual(preview.stdout.decode(), self.base + "/users/a%2Fb?lang=en\n")
        self.assertEqual(self.targets, [])

        self.cli(*saved, "--env", "dev", "--var", "id=42")
        self.cli(*saved, "--env", "dev")
        self.cli("run", template, "--env", "stage")
        self.cli(*saved)
        self.cli("var", "unset", "id", "--env", "dev")
        self.cli(*saved, "--env", "dev")
        self.cli("env", "delete", "dev")
        self.cli(*saved, "--env", "stage")
        self.assertEqual(self.targets, [
            "/users/42?lang=en", "/users/a%2Fb?lang=en",
            "/users/100?lang=fr", "/users/100?lang=en",
            "/users/100?lang=en", "/users/100?lang=fr",
        ])

    def test_invalid_scopes_and_variables_never_send(self):
        self.cli("env", "create", "dev")
        self.cli("var", "set", "id=42", "--env", "dev")
        self.cli("var", "set", "id=7")
        url = self.base + "/users/{id}"
        self.cli("run", url, "--env", "dev", "--var", "bad=1", status=2)
        self.cli("run", url, "--env", "dev", "--var", "id=", "--var", "id=9", status=2)
        self.cli("env", "delete", "dev")
        self.cli("run", url, "--env", "dev", "--var", "id=5", status=1)
        self.cli("var", "unset", "id")
        self.cli("run", url, status=2)
        self.assertEqual(self.targets, [])

    def test_saved_host_selection(self):
        template = f"http://{{Host}}:{self.port}/users/{{id}}?q={{term}}"
        self.cli("save", "user", template)
        self.cli("var", "set", "Host=127.0.0.1")
        for env, host in (("dev", "localhost"), ("prod", "127.0.0.1")):
            self.cli("env", "create", env)
            self.cli("var", "set", "Host=" + host, "--env", env)
        run = ("run", "--saved", "user", "--var", "id=a/b", "--var", "term=tea & cake")
        target = "/users/a%2Fb?q=tea%20%26%20cake"
        preview = self.cli(*run, "--env", "dev", "--dry-run")
        self.assertEqual(preview.stdout.decode(), f"http://localhost:{self.port}{target}\n")
        self.assertEqual(self.targets, [])
        self.cli(*run, "--env", "dev")
        self.cli(*run, "--env", "prod")
        self.cli(*run, "--env", "prod", "--var", "Host=localhost")
        self.cli(*run, "--env", "prod")
        self.cli(*run)
        hosts = ["localhost", "127.0.0.1", "localhost", "127.0.0.1", "127.0.0.1"]
        self.assertEqual(self.hosts, [f"{host}:{self.port}" for host in hosts])
        self.assertEqual(self.targets, [target] * len(hosts))

    def test_invalid_host_never_sends(self):
        self.cli("save", "user", f"http://{{host}}:{self.port}/")
        run = ("run", "--saved", "user")
        self.cli(*run, status=2)
        self.cli("var", "set", "host=127.0.0.1")
        for host in ("", "user@localhost", "localhost:80", "localhost/", "localhost?x",
                     "localhost#x", "https://localhost", "bad..name"):
            with self.subTest(host=host):
                self.cli(*run, "--var", "host=" + host, status=2)
        self.cli("var", "set", "host=localhost/path")
        self.cli(*run, "--dry-run", status=2)
        self.assertEqual(self.targets, [])

    def test_environment_scheme_host_and_port(self):
        self.cli("save", "base", "{scheme}://{host}:{port}")
        for env, scheme, host, port in (
            ("dev", "http", "localhost", "8080"),
            ("prod", "https", "api.example.com", ""),
        ):
            self.cli("env", "create", env)
            for pair in (f"scheme={scheme}", f"host={host}", f"port={port}"):
                self.cli("var", "set", pair, "--env", env)
        run = ("run", "--saved", "base")
        self.cli("var", "set", "port=3000")
        dev = self.cli(*run, "--env", "dev", "--dry-run")
        prod = self.cli(*run, "--env", "prod", "--dry-run")
        self.assertEqual(dev.stdout, b"http://localhost:8080\n")
        self.assertEqual(prod.stdout, b"https://api.example.com\n")
        override = self.cli(*run, "--env", "dev", "--var", "port=", "--dry-run")
        self.assertEqual(override.stdout, b"http://localhost\n")
        for value in ("scheme=ftp", "port=0", "port=65536", "port=80/path"):
            self.cli(*run, "--env", "dev", "--var", value, status=2)
        self.cli("var", "unset", "port")
        self.cli(*run, "--var", "host=localhost", "--var", "scheme=http", status=2)
        self.assertEqual(self.targets, [])
        self.cli(*run, "--env", "dev", "--var", f"port={self.port}")
        self.assertEqual(self.hosts, [f"localhost:{self.port}"])
        self.assertEqual(self.targets, ["/"])
        self.assertEqual(self.cli(*run, "--env", "dev", "--dry-run").stdout, dev.stdout)

    def test_saved_and_direct_base_urls(self):
        self.cli("save", "users", "{baseUrl}/users")
        self.cli("var", "set", "baseUrl=" + self.base + "/global")
        for env, url in (("dev", "http://localhost:8080"), ("prod", "https://api.example.com")):
            self.cli("env", "create", env)
            self.cli("var", "set", "baseUrl=" + url, "--env", env)
            preview = self.cli("run", "--saved", "users", "--env", env, "--dry-run")
            self.assertEqual(preview.stdout.decode(), url + "/users\n")
        for bad in ("", self.base + "/?q=x", self.base + "/{id}", self.base + "#"):
            self.cli("run", "--saved", "users", "--env", "dev", "--var", "baseUrl=" + bad, status=2)
        self.cli("run", "{missing}/users", status=2)
        self.assertEqual(self.targets, [])
        self.cli("run", "--saved", "users", "--env", "dev", "--var", "baseUrl=" + self.base + "/v1/")
        self.cli("run", "{baseUrl}/users/{id}?q={term}", "--var", "id=a/b", "--var", "term=a&b")
        self.assertEqual(self.targets, ["/v1/users", "/global/users/a%2Fb?q=a%26b"])
