import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from functools import cached_property
from pathlib import Path

from curloid.models import PostBody, StorageError
from curloid.store import Store


TEMPLATE = "https://example.org/users/{id}"


class StoreTest(unittest.TestCase):
    @cached_property
    def path(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory())) / "nested" / "test.sqlite3"

    @cached_property
    def store(self) -> Store:
        return Store(self.path)

    def test_reopen_and_delete(self):
        self.assertEqual(self.store.names(), [])
        self.store.save("z", TEMPLATE)
        self.store.save("a's request", TEMPLATE)
        reopened = Store(self.path)
        self.assertEqual(reopened.names(), ["a's request", "z"])
        self.assertEqual(reopened.load("a's request"), TEMPLATE)
        reopened.delete("a's request")
        self.assertEqual(self.store.names(), ["z"])
        for method in (self.store.load, self.store.delete):
            with self.assertRaisesRegex(StorageError, "Unknown request"):
                _ = method("a's request")

    def test_rules_follow_request_lifecycle(self):
        self.store.save("old", TEMPLATE)
        self.assertEqual(self.store.load_with_rules("old"), (TEMPLATE, [], []))
        self.store.save("a", TEMPLATE, headers=["tag=ETag"], paths=["id=$.id"])
        self.assertEqual(Store(self.path).load_with_rules("a"), (TEMPLATE, ["tag=ETag"], ["id=$.id"]))
        with self.assertRaises(StorageError):
            self.store.save("a", TEMPLATE)
        self.assertEqual(self.store.load_with_rules("a")[1], ["tag=ETag"])
        self.store.save("a", TEMPLATE, replace=True)
        self.assertEqual(self.store.load_with_rules("a"), (TEMPLATE, [], []))
        self.store.save("a", TEMPLATE, replace=True, headers=["tag=ETag"])
        self.store.delete("a")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM capture_rules").fetchall(), [])
        self.assertEqual(self.store.load("old"), TEMPLATE)

    def test_header_templates_survive_reopen_and_clear_with_request(self):
        self.store.save("old", TEMPLATE)
        self.assertEqual(self.store.load_request("old"), (TEMPLATE, [], [], []))
        specs = ["Authorization: Bearer {token}", "Accept: application/json"]
        self.store.save("user", TEMPLATE, headers=["tag=ETag"], request_headers=specs)
        self.assertEqual(Store(self.path).load_request("user"), (TEMPLATE, ["tag=ETag"], [], specs))
        self.assertEqual(self.store.load_with_rules("user"), (TEMPLATE, ["tag=ETag"], []))
        self.store.save("user", TEMPLATE, replace=True)
        self.assertEqual(self.store.load_request("user"), (TEMPLATE, [], [], []))
        self.store.save("user", TEMPLATE, replace=True, request_headers=specs)
        self.store.delete("user")
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT * FROM capture_rules").fetchall(), [])

    def test_batch_rollback_on_second_write(self):
        self.store.set_var("first", "old")
        with closing(sqlite3.connect(self.path)) as db:
            _ = db.execute("CREATE TRIGGER stop BEFORE INSERT ON variables WHEN NEW.key = 'second' "
                           + "BEGIN SELECT RAISE(FAIL, 'test failure'); END")
        with self.assertRaises(StorageError):
            self.store.set_vars({"first": "new", "second": "value"})
        self.assertEqual(self.store.variables(), {"first": "old"})

    def test_literal_message_body_across_sessions(self):
        payload = '  {"channel":"{id}"}\n雪  '
        self.store.save_message("join room", payload)
        with self.assertRaises(StorageError):
            self.store.save_message("join room", "change")
        self.assertEqual(Store(self.path).load_message("join room"), payload)
        self.store.save_message("join room", "", replace=True)
        self.assertEqual(self.store.load_message("join room"), "")
        self.store.delete_message("join room")
        with self.assertRaises(StorageError):
            _ = self.store.load_message("join room")
        for bad in ("", " ", "name ", "two\nlines"):
            with self.assertRaises(StorageError):
                self.store.save_message(bad, payload)

    def test_post_replacement_and_legacy_get(self):
        self.store.save("old", TEMPLATE)
        self.assertIsNone(self.store.load_http("old")[-1])
        for body in (PostBody(), PostBody(""), PostBody("雪"), PostBody('{"id":"{id}"}', True)):
            self.store.save("item", TEMPLATE, replace=True, post_body=body)
            self.assertEqual(Store(self.path).load_http("item")[-1], body)
        self.assertIsNone(self.store.load_http("old")[-1])
        self.store.save("item", TEMPLATE, replace=True)
        self.assertIsNone(self.store.load_http("item")[-1])
        self.store.save("item", TEMPLATE, replace=True, post_body=PostBody())
        self.store.delete("item")
        self.store.save("item", TEMPLATE)
        self.assertIsNone(self.store.load_http("item")[-1])

    def test_invalid_names(self):
        for name in ("", "  ", "\t", "two\nlines", "name\r"):
            with self.subTest(name=name), self.assertRaises(StorageError):
                self.store.save(name, TEMPLATE)

    def test_replacement_is_explicit(self):
        self.store.save("user", TEMPLATE)
        with self.assertRaisesRegex(StorageError, "--replace"):
            self.store.save("user", "https://example.org")
        self.assertEqual(self.store.load("user"), TEMPLATE)
        self.store.save("user", "https://example.org", replace=True)
        self.assertEqual(self.store.load("user"), "https://example.org")

    def test_failed_write_preserves_previous_entry(self):
        self.store.save("user", TEMPLATE)
        with closing(sqlite3.connect(self.path)) as db:
            _ = db.execute(
                "CREATE TRIGGER reject_update AFTER UPDATE ON requests "
                + "BEGIN SELECT RAISE(FAIL, 'test failure'); END"
            )
        with self.assertRaisesRegex(StorageError, "test failure"):
            self.store.save("user", "https://example.org", replace=True)
        self.assertEqual(Store(self.path).load("user"), TEMPLATE)

    def cli(self, *args: str, status: int = 0):
        result = subprocess.run(
            [sys.executable, "-m", "curloid", *args],
            env={**os.environ, "CURLOID_DB": str(self.path)},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result

    def test_separate_cli_sessions(self):
        _ = self.cli("save", "user", TEMPLATE)
        self.assertEqual(self.cli("list").stdout, "user\n")
        self.assertEqual(self.cli("--db", str(self.path.parent / "other.db"), "list").stdout, "")
        _ = self.cli("save", "user", "ftp://example.org", "--replace", status=2)
        result = self.cli("run", "--saved", "user", "--var", "id=runtime/value", "--dry-run")
        self.assertEqual(result.stdout, "https://example.org/users/runtime%2Fvalue\n")
        self.assertNotIn(b"runtime", self.path.read_bytes())
        self.assertEqual(self.store.load("user"), TEMPLATE)
        _ = self.cli("delete", "user")
        self.assertIn("Unknown request", self.cli("run", "--saved", "user", status=1).stderr)

    def test_scopes_preserve_legacy_requests(self):
        self.store.save("user", TEMPLATE)
        for env in ("stage", "dev"):
            self.store.create_env(env)
            self.store.set_var("id", env, env)
        self.store.set_var("id", "old")
        self.store.set_var("id", "global")
        self.store.delete_env("dev")
        reopened = Store(self.path)
        reopened.create_env("dev")
        self.assertEqual(reopened.variables("dev"), {})
        self.assertEqual(reopened.variables("stage"), {"id": "stage"})
        self.assertEqual(reopened.variables(), {"id": "global"})
        self.assertEqual(reopened.load("user"), TEMPLATE)

    def test_variable_commands(self):
        _ = self.cli("env", "create", "test")
        _ = self.cli("env", "create", "alpha")
        self.assertEqual(self.cli("env", "list").stdout, "alpha\ntest\n")
        _ = self.cli("var", "set", "z=")
        _ = self.cli("var", "set", "id=a=b")
        _ = self.cli("var", "set", "id=test", "--env", "test")
        self.assertEqual(self.store.variables(), {"id": "a=b", "z": ""})
        self.assertEqual(self.cli("var", "list").stdout, "id\nz\n")
        self.assertEqual(self.cli("var", "list", "--env", "test").stdout, "id\n")
        _ = self.cli("var", "unset", "id", "--env", "test")
        self.assertEqual(self.store.variables("test"), {})
        _ = self.cli("env", "delete", "test")
        self.assertEqual(self.store.environments(), ["alpha"])
        self.assertEqual(self.store.variables()["id"], "a=b")

    def test_bad_variable_commands(self):
        _ = self.cli("env", "create", "dev")
        _ = self.cli("env", "create", "dev", status=1)
        _ = self.cli("env", "delete", "", status=2)
        _ = self.cli("var", "set", "1bad=x", status=2)
        _ = self.cli("var", "set", "bad", status=2)
        _ = self.cli("var", "set", "x=y", "--env", "missing", status=1)
        _ = self.cli("var", "list", "--env", "missing", status=1)
        _ = self.cli("var", "unset", "x", status=1)

    def test_run_precedence_and_isolation(self):
        self.store.create_env("dev")
        self.store.set_var("id", "global")
        self.store.set_var("lang", "fr & en")
        self.store.set_var("other", "unused")
        self.store.set_var("id", "a/b", "dev")
        self.store.set_var("other", "unused", "dev")
        template = TEMPLATE + "?lang={lang}"
        self.store.save("user", template)
        run = ("run", "--saved", "user", "--dry-run")
        self.assertEqual(self.cli(*run, "--env", "dev", "--var", "id=").stdout,
                         "https://example.org/users/?lang=fr%20%26%20en\n")
        self.assertEqual(self.cli(*run, "--env", "dev").stdout,
                         "https://example.org/users/a%2Fb?lang=fr%20%26%20en\n")
        self.assertEqual(self.cli(*run).stdout,
                         "https://example.org/users/global?lang=fr%20%26%20en\n")
        self.store.set_var("id", "", "dev")
        self.assertEqual(self.cli("run", TEMPLATE, "--env", "dev", "--dry-run").stdout,
                         "https://example.org/users/\n")
        _ = self.cli(*run, "--env", "dev", "--var", "unused=x", status=2)
        _ = self.cli(*run, "--env", "dev", "--var", "id=1", "--var", "id=2", status=2)
        self.assertEqual(self.store.load("user"), template)

    def test_no_database_required_for_one_off_requests(self):
        _ = self.cli("run", TEMPLATE, "--var", "id=7", "--dry-run")
        _ = self.cli("run", TEMPLATE, "--dry-run", status=2)
        _ = self.cli("run", TEMPLATE, "--env", "bad", "--var", "id=7", "--dry-run", status=1)
        self.assertFalse(self.path.exists())
        self.store.save("user", TEMPLATE)
        before = self.path.read_bytes()
        _ = self.cli("run", TEMPLATE, "--dry-run", status=2)
        self.assertEqual(self.path.read_bytes(), before)
