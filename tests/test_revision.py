"""Portable project snapshots, privacy boundaries and atomic replacement."""

import json
import re
import tempfile
import unittest
from functools import cached_property
from pathlib import Path
from unittest.mock import patch

from curloid.models import PostBody, StorageError, ValidationError
from curloid.revision import Files, apply, export, validate, warnings
from curloid.store import Store


class RevisionTest(unittest.TestCase):
    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    @cached_property
    def source(self) -> Store:
        return Store(self.root / "source.sqlite3")

    @cached_property
    def dest(self) -> Store:
        return Store(self.root / "dest.sqlite3")

    def snapshot(self, store: Store) -> Files:
        with store.transaction() as db:
            return export(db)

    def restore(self, files: Files) -> None:
        with self.dest.transaction() as db:
            apply(db, files)

    def test_legacy_values_remain_private_after_upgrade(self) -> None:
        self.source.create_env("dev")
        self.source.set_var("token", "legacy-secret", "dev")
        with self.source.transaction() as db:
            _ = db.execute("DROP TABLE initial_variables")
        self.assertEqual(self.source.defaults("dev"), {"token": "legacy-secret"})
        before = self.snapshot(self.source)
        self.assertEqual(json.loads(before["environments/dev.json"]), {"name": "dev"})
        self.source.set_initial("token", "", "dev")
        after = self.snapshot(self.source)
        self.assertNotIn("legacy-secret", str(after))
        self.assertEqual(self.source.defaults("dev")["token"], "legacy-secret")
        self.restore(after)
        self.assertEqual(self.dest.defaults("dev")["token"], "")
        self.restore(before)
        self.assertEqual(self.dest.defaults("dev"), {})

    def test_invalid_shared_variables(self) -> None:
        self.source.set_initial("token", "")
        files = self.snapshot(self.source)
        for initial in ({}, {"bad key": "x"}, {"token": 4}, ["token"], None):
            with self.subTest(initial=initial), self.assertRaises(ValidationError):
                files["variables/global.json"] = json.dumps(
                    {"name": "global", "initial": initial}, sort_keys=True, indent=2
                ) + "\n"
                validate(files)

    def test_round_trip_templates_without_private_data(self) -> None:
        self.source.save("users", "{baseUrl}/users/{id}", headers=["tag=ETag"],
                         paths=["token=$.token"], request_headers=[
                             "Authorization: Bearer {token}", "Accept: application/json",
                         ])
        for name, body in [
            ("empty", PostBody()), ("blank", PostBody("")),
            ("text", PostBody("{name}")), ("login", PostBody('{"user":"{user}"}', True)),
        ]:
            self.source.save(name, "https://example.org/", post_body=body)
        self.source.create_env("dev")
        self.source.save_message("subscribe", ' {"topic":"雪"}\n')
        self.source.set_var("token", "secret-token", "dev")
        self.source.set_var("local_only", "secret-value")
        files = self.snapshot(self.source)
        self.assertIn("requests/users.json", files)
        self.assertIn("messages/subscribe.json", files)
        self.assertIn("environments/dev.json", files)
        self.assertIn("Bearer {token}", files["requests/users.json"])
        self.assertNotIn("secret", str(files))
        self.assertNotIn("local_only", str(files))
        self.assertNotIn(str(self.root), str(files))
        self.assertTrue(warnings(files))
        self.source.set_vars({"token": "new-secret", "another": "private"}, "dev")
        self.assertEqual(self.snapshot(self.source), files)

        self.dest.create_env("dev")
        self.dest.create_env("retired")
        self.dest.set_var("id", "local-id")
        self.dest.set_var("token", "own-token", "dev")
        self.dest.save("obsolete", "https://example.com/")
        self.dest.save_message("old", "old")
        self.restore(files)
        self.assertEqual(self.snapshot(self.dest), files)
        self.assertEqual(self.dest.defaults("dev"), {"id": "local-id", "token": "own-token"})
        self.assertEqual(self.dest.environments(), ["dev"])
        self.assertEqual(self.dest.names(), self.source.names())
        for name in self.source.names():
            self.assertEqual(self.dest.load_http(name), self.source.load_http(name))
        self.assertEqual(self.dest.load_message("subscribe"), ' {"topic":"雪"}\n')
        self.assertEqual(self.dest.message_names(), ["subscribe"])

    def test_empty_manifest_and_legacy_store(self) -> None:
        self.source.save("item", "https://example.org")
        self.restore(self.snapshot(self.source))
        self.assertEqual(self.dest.load("item"), "https://example.org")
        self.source.delete("item")
        empty = self.snapshot(self.source)
        self.assertEqual(set(empty), {"curloid.json"})
        self.assertEqual(warnings(empty), [])
        self.restore(empty)
        self.assertEqual(self.dest.names(), [])

    def test_names_are_data_never_paths(self) -> None:
        for name in ("../.git/config", "LIST", "list", "x" * 1000, "CON", "con", "雪", "foo:bar"):
            self.source.save_message(name, name)
        files = self.snapshot(self.source)
        self.assertEqual(len(files), 9)
        for path in files.keys() - {"curloid.json"}:
            self.assertTrue(re.fullmatch(r"messages/[a-z0-9_-]{1,100}\.json", path))
            self.assertNotEqual(path, "messages/con.json")
        self.restore(files)
        self.assertEqual(self.dest.message_names(), self.source.message_names())

    def test_literal_credentials_blocked_without_echoing_secret(self) -> None:
        for header in ["Authorization: Bearer private", "Proxy-Authorization: Basic private",
                       "X-API-Key: private", "Cookie: session=private", "X-Token: private-{n}"]:
            self.source.save("item", "https://example.org", replace=True, request_headers=[header])
            with self.assertRaises(ValidationError) as raised:
                _ = self.snapshot(self.source)
            self.assertNotIn("private", str(raised.exception))
        self.source.save("item", "https://example.org?api_key=private", replace=True)
        with self.assertRaises(ValidationError):
            _ = self.snapshot(self.source)
        self.source.save("item", "https://example.org?api_key={key}", replace=True)
        validate(self.snapshot(self.source))

    def test_reject_invalid_files_before_applying(self) -> None:
        self.dest.save_message("keep", "preserve")
        before = self.snapshot(self.dest)
        self.source.save("item", "https://example.org")
        files = self.snapshot(self.source)
        key = "requests/item.json"
        raw = files[key]
        for invalid in (
            {}, {"curloid.json": '{"format": 2}\n'},
            {**files, "../escape": raw}, {**files, "requests/copy.json": raw},
            {**files, key: raw.replace('"item"', '"item", "name": "item"')},
            {**files, key: raw.replace('"item"', '"\\ud800"')},
            {**files, key: raw.replace('"GET"', '"TRACE"')},
            {**files, key: raw.replace('"none"', '"json"')},
            {**files, key: raw.replace("https://", "file://")},
            {**files, key: raw.replace('"headers": []', '"headers": [false]')},
            {**files, key: raw.replace('"headers": []', '"headers": ["Host: example.com"]')},
            {**files, key: raw.replace('"captureJson": []', '"captureJson": ["bad"]')},
            {**files, key: raw.replace('"name":', '"extra": true, "name":')},
            {**files, key: json.dumps("not an object")}, {**files, key: "[" * 10000},
        ):
            with self.subTest(files=invalid), self.assertRaises(ValidationError):
                self.restore(invalid)
        self.assertEqual(self.snapshot(self.dest), before)
        for limit in ("MAX_FILE_BYTES", "MAX_TOTAL_BYTES", "MAX_FILES"):
            with patch("curloid.revision." + limit, 1), self.assertRaises(ValidationError):
                validate(files)

    def test_removing_private_environment_requires_explicit_cleanup(self) -> None:
        self.dest.create_env("prod")
        self.dest.set_var("token", "private", "prod")
        with self.assertRaisesRegex(ValidationError, "local variables"):
            self.restore(self.snapshot(self.source))
        self.assertEqual(self.dest.defaults("prod"), {"token": "private"})

    def test_transaction_rolls_back_partial_replacement(self) -> None:
        self.dest.save("keep", "https://example.com/")
        self.source.save_message("new", "hello")
        before = self.snapshot(self.dest)
        with self.dest.transaction() as db:
            _ = db.execute("CREATE TRIGGER stop BEFORE INSERT ON messages "
                           + "BEGIN SELECT RAISE(FAIL, 'test failure'); END")
        with self.assertRaises(StorageError):
            self.restore(self.snapshot(self.source))
        self.assertEqual(self.snapshot(self.dest), before)
