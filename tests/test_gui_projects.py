"""Per-request project selection through the authenticated GUI dispatcher."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from functools import cached_property
from pathlib import Path

from curloid.gui_api import dispatch
from curloid.models import ValidationError
from curloid.projects import DEFAULT_PROJECT
from curloid.store import Store


class GuiProjectTest(unittest.TestCase):
    @cached_property
    def root(self) -> Path:
        return Path(self.enterContext(tempfile.TemporaryDirectory()))

    @property
    def directory(self) -> Path:
        return self.root / "projects"

    @cached_property
    def launcher(self) -> Store:
        return Store(self.directory / "launch.sqlite3")

    def api(self, action: str, **fields: object) -> dict[str, object]:
        return dispatch(dict(action=action, **fields), self.launcher, project="launch")

    def test_discovery_and_cli_interoperability(self) -> None:
        self.assertEqual(self.api("projects"), {"projects": [DEFAULT_PROJECT, "launch"]})
        self.assertFalse(self.directory.exists())
        state = self.api("project_create", name="Team_B", workspace="launch")
        self.assertEqual(state["project"], "team_b")
        self.assertEqual(state["projects"], [DEFAULT_PROJECT, "launch", "team_b"])
        self.assertEqual(state["requests"], [])
        _ = self.api("save", name="user", url="https://example.org", workspace="Team_B")
        self.assertEqual(Store(self.directory / "team_b.sqlite3").names(), ["user"])
        Store(self.directory / "a.sqlite3").save("added", "https://example.org")
        self.assertEqual(self.api("projects")["projects"], [DEFAULT_PROJECT, "a", "launch", "team_b"])
        self.assertEqual(self.api("state", workspace="a")["requests"], ["added"])

    def test_selection_does_not_change_other_tabs(self) -> None:
        _ = self.api("project_create", name="next")
        _ = self.api("var_set", workspace="next", key="id", value="next")
        _ = self.api("var_set", workspace=DEFAULT_PROJECT, key="id", value="default")
        _ = self.api("var_set", project="next", key="id", value="launcher")
        _ = self.api("message_save", workspace="next", name="message", text="test")
        _ = self.api("env_create", workspace="next", name="dev")
        self.assertEqual(self.api("state")["project"], "launch")
        self.assertEqual(self.api("state")["messages"], [])
        self.assertEqual(self.api("state")["environments"], [])
        self.assertEqual(self.api("state", workspace="next")["environments"], ["dev"])
        for fields, value in (({}, "launcher"), ({"workspace": "next"}, "next"),
                              ({"workspace": DEFAULT_PROJECT}, "default")):
            result = self.api("preview", url="https://example.org/{id}", **fields)
            self.assertEqual(result["url"], "https://example.org/" + value)
        self.assertEqual(Store(self.root / "requests.sqlite3").variables(), {"id": "default"})

    def test_duplicate_and_simultaneous_creation(self) -> None:
        def create(name: str) -> bool:
            try:
                _ = self.api("project_create", name=name)
            except ValidationError:
                return False
            return True

        # Initialize the shared temporary directory before either worker starts.
        _ = self.launcher
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(create, ["DEMO", "demo"]), [True, False])
        _ = self.api("var_set", workspace="demo", key="id", value="preserved")
        for name in ("Demo", DEFAULT_PROJECT, "LAUNCH"):
            with self.assertRaisesRegex(ValidationError, "already exists"):
                _ = self.api("project_create", name=name)
        self.assertEqual(Store(self.directory / "demo.sqlite3").variables(), {"id": "preserved"})

    def test_malformed_or_linked_files_are_never_selected(self) -> None:
        self.directory.mkdir()
        target = self.root / "external.sqlite3"
        Store(target).save("outside", "https://example.org")
        (self.directory / "link.sqlite3").symlink_to(target)
        os.link(target, self.directory / "linked.sqlite3")
        _ = (self.directory / "bad.sqlite3").write_text("not a database")
        (self.directory / "folder.sqlite3").mkdir()
        _ = Store(self.directory / "invalid.name.sqlite3").names()
        self.assertEqual(self.api("projects")["projects"], [DEFAULT_PROJECT, "launch"])
        for value in ("link", "linked", "bad", "folder", "invalid.name", "missing",
                      "", "../external", "a/b", "a" * 65, "a\\b", "💡", 10):
            with self.subTest(value=value), self.assertRaises(ValidationError):
                _ = self.api("var_set", workspace=value, key="name", value="wrong")
        for value in ("link", "bad", "../external", "a/b", "a" * 65):
            with self.assertRaises(ValidationError):
                _ = self.api("project_create", name=value)
        self.assertFalse((self.directory / "missing.sqlite3").exists())
        self.assertEqual(Store(target).names(), ["outside"])
        self.assertEqual(Store(target).variables(), {})

    def test_omitted_workspace_rejects_linked_launcher(self) -> None:
        self.directory.mkdir()
        target = self.root / "elsewhere.sqlite3"
        self.launcher.path.symlink_to(target)
        with self.assertRaises(ValidationError):
            _ = self.api("state")
        self.assertFalse(target.exists())

    def test_linked_directory_is_rejected(self) -> None:
        external = self.root / "outside"
        external.mkdir()
        self.directory.symlink_to(external, target_is_directory=True)
        for data in ({"action": "project_create", "name": "new"},
                     {"action": "state", "workspace": "launch"}):
            with self.assertRaises(ValidationError):
                _ = self.api(**data)
        self.assertEqual(list(external.iterdir()), [])

    def test_custom_path_cannot_enumerate_select_or_create(self) -> None:
        store = Store(self.root / "custom.db")
        _ = self.launcher.names()
        self.assertEqual(dispatch({"action": "projects"}, store), {"projects": []})
        state = dispatch({"action": "state"}, store)
        self.assertIsNone(state["project"])
        self.assertEqual(state["projects"], [])
        with self.assertRaises(ValidationError):
            _ = dispatch({"action": "project_create", "name": "new"}, store)
        with self.assertRaises(ValidationError):
            _ = dispatch({"action": "state", "workspace": DEFAULT_PROJECT}, store)
        self.assertFalse((self.directory / "new.sqlite3").exists())
