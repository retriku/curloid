"""Regression tests for GUI project lifecycle and stale browser tabs."""

import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import cached_property
from pathlib import Path
from unittest.mock import patch

from curloid.gui_api import Data, dispatch
from curloid.models import CurloidError, Response, ValidationError
from curloid.projects import DEFAULT_PROJECT
from curloid.store import Store


class ProjectManagementTest(unittest.TestCase):
    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    @cached_property
    def launcher(self) -> Store:
        return Store(self.root / "projects" / "alpha.sqlite3")

    def api(self, action: str, **fields: object) -> Data:
        return dispatch(dict(action=action, **fields), self.launcher, project="alpha")

    def selection(self, name: str = "alpha") -> Data:
        state = self.api("state", workspace=name)
        self.assertIsInstance(state["projectId"], str)
        return {"workspace": name, "projectId": state["projectId"]}

    def test_rename_preserves_data_and_follows_launch(self) -> None:
        selected = self.selection()
        _ = self.api("save", name="item", url="https://example.org/{id}", **selected)
        _ = self.api("env_create", name="dev", **selected)
        _ = self.api("var_set", key="id", value="42", env="dev", **selected)
        _ = self.api("message_save", name="hello", text="test", **selected)
        state = self.api("project_rename", name="Beta", **selected)
        self.assertEqual(state["project"], "beta")
        self.assertEqual(state["projects"], [DEFAULT_PROJECT, "beta"])
        self.assertEqual(state["messages"], ["hello"])
        self.assertEqual(state["requests"], ["item"])
        self.assertEqual(state["environments"], ["dev"])
        self.assertEqual(self.api("state"), state)
        self.assertEqual(self.api("vars", env="dev", workspace="beta"), {"keys": ["id"]})
        with self.assertRaises(ValidationError):
            _ = self.api("state", **selected)
        self.assertFalse(self.launcher.path.exists())

    def test_delete_requires_confirmation_and_falls_back(self) -> None:
        selected = self.selection()
        for confirm in ("Alpha", " alpha", "beta", ""):
            with self.assertRaises(ValidationError):
                _ = self.api("project_delete", confirm=confirm, **selected)
        with self.assertRaises(ValidationError):
            _ = self.api("project_delete", workspace="alpha", confirm="alpha")
        with self.assertRaises(ValidationError):
            _ = self.api("project_delete", confirm="alpha", projectId=selected["projectId"])
        self.assertTrue(self.launcher.path.exists())
        state = self.api("project_delete", confirm="alpha", **selected)
        self.assertEqual(state["project"], DEFAULT_PROJECT)
        self.assertEqual(state["projects"], [DEFAULT_PROJECT])
        self.assertEqual(self.api("state"), state)
        self.assertFalse(self.launcher.path.exists())

    def test_stale_tab_cannot_modify_reused_name(self) -> None:
        stale = self.selection()
        _ = self.api("project_delete", confirm="alpha", **stale)
        new = self.api("project_create", name="alpha")
        self.assertNotEqual(stale["projectId"], new["projectId"])
        for action, fields in (
            ("project_delete", {"confirm": "alpha"}), ("project_rename", {"name": "other"}),
            ("state", {}), ("env_create", {"name": "dev"}), ("var_set", {"key": "x", "value": "y"}),
        ):
            with self.assertRaises(ValidationError):
                _ = self.api(action, **fields, **stale)
        self.assertEqual(self.api("state", workspace="alpha"), new)
        self.assertEqual(self.api("vars", workspace="alpha"), {"keys": []})

    def test_protect_default_custom_and_existing_targets(self) -> None:
        default = self.selection(DEFAULT_PROJECT)
        custom = Store(self.root / "custom.db")
        for action in ("project_delete", "project_rename"):
            with self.assertRaises(ValidationError):
                _ = self.api(action, confirm=DEFAULT_PROJECT, name="moved", **default)
            with self.assertRaises(ValidationError):
                _ = dispatch({"action": action, "name": "x", "confirm": "alpha"}, custom)
        selected = self.selection()
        _ = self.api("project_create", name="beta")
        _ = self.api("env_create", workspace="beta", name="dev")
        for target in ("alpha", "BETA", DEFAULT_PROJECT, "../escape", "bad.name", ""):
            with self.assertRaises(ValidationError):
                _ = self.api("project_rename", name=target, **selected)
        self.assertEqual(self.api("state", workspace="beta")["environments"], ["dev"])
        self.assertFalse(custom.path.exists())

    def test_damaged_default_and_links_block_deletion(self) -> None:
        selected = self.selection()
        bad = self.root / "requests.sqlite3"
        _ = bad.write_bytes(b"invalid")
        with self.assertRaises(CurloidError):
            _ = self.api("project_delete", confirm="alpha", **selected)
        self.assertTrue(self.launcher.path.exists())
        link = self.launcher.path.with_name("linked.sqlite3")
        link.symlink_to(self.launcher.path)
        with self.assertRaises(ValidationError):
            _ = self.api("project_rename", name="linked", **selected)
        with self.assertRaises(ValidationError):
            _ = self.api("project_delete", workspace="linked", confirm="linked",
                         projectId=selected["projectId"])
        self.assertTrue(self.launcher.path.exists())

    def test_external_removal_does_not_recreate_launcher(self) -> None:
        selected = self.selection()
        other = Store(self.launcher.path)
        _ = dispatch(dict(action="project_delete", confirm="alpha", **selected), other, project="alpha")
        self.assertEqual(self.api("state")["project"], DEFAULT_PROJECT)
        self.assertFalse(self.launcher.path.exists())

    def test_block_changes_during_http_and_websocket_activity(self) -> None:
        selected = self.selection()
        started = threading.Event()
        release = threading.Event()

        def wait_for_response(*_args: object, **_kwargs: object) -> Response:
            started.set()
            _ = release.wait(5)
            return Response(200, b"")

        with patch("curloid.gui_api.get", wait_for_response), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(self.api, "send", url="https://example.org", **selected)
            try:
                self.assertTrue(started.wait(3))
                with self.assertRaisesRegex(ValidationError, "in use"):
                    _ = self.api("project_rename", name="other", **selected)
            finally:
                release.set()
            self.assertEqual(future.result()["status"], 200)
        with patch("curloid.gui_ws.sessions.active_for", return_value=True):
            with self.assertRaisesRegex(ValidationError, "in use"):
                _ = self.api("project_delete", confirm="alpha", **selected)

    def test_locked_database_stays_in_place(self) -> None:
        selected = self.selection()
        with closing(sqlite3.connect(self.launcher.path)) as db:
            _ = db.execute("BEGIN IMMEDIATE")
            with self.assertRaises(CurloidError):
                _ = self.api("project_rename", name="busy", **selected)
        self.assertTrue(self.launcher.path.exists())
        self.assertFalse(self.launcher.path.with_name("busy.sqlite3").exists())

    def test_delayed_capture_after_external_rename(self) -> None:
        self.check_delayed_capture(reuse=False)

    def test_delayed_capture_after_external_name_reuse(self) -> None:
        self.check_delayed_capture(reuse=True)

    def check_delayed_capture(self, *, reuse: bool) -> None:
        selected = self.selection()
        other_process = """
import sys
from curloid.gui_api import dispatch
from curloid.store import Store
store = Store(sys.argv[1])
dispatch(dict(action="project_rename", workspace="alpha", name="beta",
              projectId=sys.argv[2]), store, project="alpha")
if sys.argv[3] == "reuse":
    dispatch(dict(action="project_create", name="alpha"), store, project="alpha")
    store.set_var("id", "replacement")
"""

        def delayed(*_args: object, **_kwargs: object) -> Response:
            _ = subprocess.run(
                [sys.executable, "-c", other_process, str(self.launcher.path),
                 str(selected["projectId"]), "reuse" if reuse else "missing"],
                check=True, timeout=10,
            )
            return Response(200, b'{"id":42}')

        with patch("curloid.gui_api.get", delayed):
            result = self.api("send", url="https://example.org", captureJson=["id=$.id"], **selected)
        self.assertEqual(result["status"], 200)
        self.assertEqual(result["body"], '{"id":42}')
        if reuse:
            self.assertEqual(self.launcher.variables(), {"id": "replacement"})
        else:
            self.assertFalse(self.launcher.path.exists())
        self.assertIn("capture_error", result)
        self.assertEqual(Store(self.launcher.path.with_name("beta.sqlite3")).variables(), {})
