"""Saved method and Git project compatibility checks."""

import tempfile
import unittest
from functools import cached_property
from pathlib import Path

from curloid.models import PostBody, StorageError, ValidationError
from curloid.revision import apply, export
from curloid.store import Store

_URL = "https://example.org/items/{id}"


class MethodStorageTest(unittest.TestCase):
    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_round_trip_methods_bodies_and_rules(self) -> None:
        source = Store(self.root / "source.sqlite3")
        dest = Store(self.root / "dest.sqlite3")
        source.set_var("token", "private-value")
        for method in ("PUT", "PATCH", "DELETE"):
            for kind, body in (
                ("none", PostBody(method=method)),
                ("blank", PostBody("", method=method)),
                ("text", PostBody("雪 {id}", method=method)),
                ("json", PostBody('{"id":"{id}"}', is_json=True, method=method)),
            ):
                name = method.lower() + "-" + kind
                source.save(name, _URL, headers=["tag=ETag"], paths=["token=$.token"],
                            request_headers=["Authorization: Bearer {token}"], post_body=body)
                self.assertEqual(source.load_http(name), (
                    _URL, ["tag=ETag"], ["token=$.token"], ["Authorization: Bearer {token}"], body,
                ))
        with source.transaction() as db:
            files = export(db)
        self.assertNotIn("private-value", str(files))
        for method in ("PUT", "PATCH", "DELETE"):
            self.assertIn(f'"method": "{method}"', files[f"requests/{method.lower()}-none.json"])
        with dest.transaction() as db:
            apply(db, files)
            self.assertEqual(export(db), files)
        for name in source.names():
            self.assertEqual(dest.load_http(name), source.load_http(name))

    def test_legacy_and_replaced_rules(self) -> None:
        store = Store(self.root / "project.sqlite3")
        store.save("item", _URL)
        self.assertIsNone(store.load_http("item")[-1])
        with store.transaction() as db:
            _ = db.execute("CREATE TABLE capture_rules (request TEXT, kind TEXT, assignment TEXT)")
            _ = db.execute("INSERT INTO capture_rules VALUES ('item', 'post_data', 'legacy')")
        self.assertEqual(store.load_http("item")[-1], PostBody("legacy"))
        for method in ("PUT", "PATCH", "DELETE", "POST"):
            body = PostBody(method=method)
            store.save("item", _URL, replace=True, post_body=body)
            self.assertEqual(store.load_http("item")[-1], body)
        store.save("item", _URL, replace=True)
        self.assertIsNone(store.load_http("item")[-1])

    def test_invalid_or_conflicting_method_cannot_silently_change_request(self) -> None:
        store = Store(self.root / "project.sqlite3")
        body = PostBody("data", method="PATCH")
        store.save("item", _URL, post_body=body)
        with self.assertRaises(StorageError):
            store.save("item", _URL, replace=True, post_body=PostBody(method="TRACE"))
        with store.transaction() as db:
            files = export(db)
        key = "requests/item.json"
        for method in ("GET", "TRACE", "delete", "WS"):
            with self.subTest(method=method), self.assertRaises(ValidationError), store.transaction() as db:
                apply(db, {**files, key: files[key].replace('"PATCH"', f'"{method}"')})
        self.assertEqual(store.load_http("item")[-1], body)
        for kind in ("delete", "unknown"):
            with store.transaction() as db:
                _ = db.execute("INSERT INTO capture_rules VALUES ('item', ?, '')", (kind,))
            with self.assertRaises(StorageError):
                _ = store.load_http("item")
            store.save("item", _URL, replace=True, post_body=body)
