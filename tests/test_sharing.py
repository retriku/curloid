"""Integration with an actual, disposable Git remote and independent projects."""

import os
import shutil
import sys
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from curloid.gui_api import dispatch
from curloid.models import Response, ValidationError
from curloid.sharing import sync
from curloid.store import Store


def approve(store: Store, action: str, **fields: str) -> None:
    preview = sync(store, action, **fields)
    result = sync(store, action, confirm=str(preview["token"]), **fields)
    if not result["done"]:
        raise AssertionError("Operation was not applied")


@unittest.skipUnless(shutil.which("git"), "Git is optional for local projects")
class SharingTests(unittest.TestCase):
    def projects(self) -> tuple[Store, Store, str]:
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = patch.dict(os.environ, GIT_AUTHOR_NAME="A", GIT_AUTHOR_EMAIL="a@example.org",
                         GIT_COMMITTER_NAME="A", GIT_COMMITTER_EMAIL="a@example.org")
        self.enterContext(env)
        remote = str(root / "test.git")
        _ = subprocess.run(["git", "init", "-q", "--bare", "-b", "main", remote], check=True)
        a = Store(root / "a.sqlite3")
        b = Store(root / "b.sqlite3")
        a.save("users", "https://example.org/{id}")
        a.set_var("id", "private-value")
        approve(a, "share", remote=remote)
        approve(b, "join", remote=remote)
        return a, b, remote

    def test_share_initials_and_keep_response_values_private(self) -> None:
        a, b, remote = self.projects()
        a.create_env("dev")
        a.set_initial("id", "sample")
        a.set_initial("token", "global")
        a.set_initial("token", "", "dev")
        a.set_initial("cookie", "placeholder", "dev")
        approve(a, "push")
        approve(b, "pull")
        self.assertEqual(b.defaults(None), {"id": "sample", "token": "global"})
        self.assertEqual(a.defaults(None)["id"], "private-value")
        b.set_var("token", "private-global")
        self.assertEqual(b.defaults("dev")["token"], "")
        with patch("curloid.gui_api.get") as send:
            send.return_value = Response(200, b'{"token":"private-json"}', (("X-Auth", "private-header"),))
            _ = dispatch({"action": "send", "url": "https://example.org", "env": "dev",
                          "captureJson": ["token=$.token"], "captureHeaders": ["cookie=X-Auth"]}, b)
        self.assertEqual(b.variables("dev"), {"token": "private-json", "cookie": "private-header"})
        self.assertEqual(sync(b, "status")["state"], "clean")
        self.assertEqual(dispatch({"action": "var_get", "env": "dev", "key": "token",
                                   "initial": True}, b), {"value": ""})
        b.save_message("ping", "hello")
        approve(b, "push")
        c = Store(b.path.with_name("c.sqlite3"))
        approve(c, "join", remote=remote)
        self.assertEqual(c.defaults("dev"), {"token": "", "cookie": "placeholder", "id": "sample"})
        _ = dispatch({"action": "var_set", "env": "dev", "key": "token",
                      "initial": True, "value": "new"}, c)
        c.unset_var("cookie", "dev", initial=True)
        approve(c, "push")
        approve(b, "pull")
        self.assertEqual(b.variables("dev"), {"token": "private-json", "cookie": "private-header"})
        _ = dispatch({"action": "var_unset", "env": "dev", "key": "token"}, b)
        self.assertEqual(b.defaults("dev")["token"], "new")
        self.assertEqual(b.variable_layers("dev")[0], {"token": "new"})
        self.assertEqual(sync(b, "status")["state"], "clean")

    def test_cli_default_message(self) -> None:
        a, _, remote = self.projects()
        env = dict(os.environ, HOME=str(a.path.parent), USERPROFILE=str(a.path.parent))
        command = [sys.executable, "-m", "curloid", "--project", "fresh"]
        join = [*command, "git", "join", remote]
        token = subprocess.check_output(join, env=env, text=True).split("--confirm ")[1].strip()
        _ = subprocess.check_output([*join, "--confirm", token], env=env)
        _ = subprocess.check_output([*command, "message", "save", "ping", "hello"], env=env)
        preview = subprocess.check_output([*command, "git", "push"], env=env, text=True)
        self.assertIn("Commit: Update Curloid project", preview)
        self.assertIn("--confirm ", preview)

    def test_ws_roundtrip(self) -> None:
        a, b, _ = self.projects()
        a.save_message("init", '{"type":"connection_init"}')
        a.save("graph", "{base}/graphql", request_headers=["Authorization: Bearer {token}"],
               ws_messages=["init"])
        a.set_var("token", "private")
        approve(a, "push")
        approve(b, "pull")
        self.assertEqual(a.load_template("graph"), b.load_template("graph"))
        self.assertEqual(b.variables(), {})
        self.assertEqual(b.load_message("init"), '{"type":"connection_init"}')
        b.delete_message("init")
        approve(b, "push")
        approve(a, "pull")
        self.assertEqual(a.load_template("graph").messages, [])
        self.assertEqual(sync(a, "status")["state"], "clean")

    def test_roundtrip(self) -> None:
        a, b, remote = self.projects()
        self.assertEqual(b.variables(), {})
        self.assertEqual(b.load("users"), "https://example.org/{id}")
        b.save_message("ping", "hello")
        approve(b, "push", message="Add ping")
        self.assertEqual(sync(a, "status")["state"], "behind")
        approve(a, "pull")
        self.assertEqual(a.load_message("ping"), "hello")
        self.assertEqual(a.variables(), {"id": "private-value"})
        self.assertEqual(sync(a, "status")["state"], "clean")
        _ = Path(remote).rename(remote + ".offline")
        approve(a, "unlink")
        self.assertFalse(sync(a, "status")["linked"])

    def test_conflict_recovery(self) -> None:
        a, b, _ = self.projects()
        a.save_message("note", "local")
        b.save_message("note", "remote")
        approve(b, "push")
        with self.assertRaisesRegex(ValidationError, "Conflict"):
            _ = sync(a, "pull")
        approve(a, "pull", resolve="remote")
        self.assertEqual(a.load_message("note"), "remote")
        approve(a, "restore")
        self.assertEqual(a.load_message("note"), "local")

    def test_stale_preview_and_local_choice(self) -> None:
        a, b, _ = self.projects()
        a.save_message("note", "local")
        preview = sync(a, "push")
        a.save_message("second", "edited")
        with self.assertRaises(ValidationError):
            _ = sync(a, "push", confirm=str(preview["token"]))
        b.delete("users")
        approve(b, "push")
        with self.assertRaises(ValidationError):
            _ = sync(a, "push", confirm=str(preview["token"]))
        approve(a, "push", resolve="local")
        approve(b, "pull")
        self.assertEqual(b.load_message("note"), "local")
        self.assertEqual(b.names(), ["users"])

    def test_convergence_and_reconnect(self) -> None:
        a, b, remote = self.projects()
        for store in (a, b):
            store.save_message("same", "hello")
        approve(a, "push")
        self.assertEqual(sync(b, "status")["state"], "clean")
        b.save_message("extra", "next")
        self.assertEqual(sync(b, "status")["state"], "ahead")
        approve(a, "unlink")
        approve(a, "join", remote=remote)
        self.assertEqual(sync(a, "status")["state"], "clean")

    def test_gui_binding(self) -> None:
        a, _, remote = self.projects()
        with self.assertRaises(ValidationError):
            _ = dispatch({"action": "git", "operation": "status"}, a)
        root = a.path.parent
        store = Store(root / "requests.sqlite3")
        state = dispatch({"action": "state"}, store, project="curloid_project")
        fields = dict(action="git", operation="join", projectId=state["projectId"], remote=remote)
        preview = dispatch(fields, store, project="curloid_project")
        self.assertEqual(store.names(), [])
        _ = dispatch(dict(fields, confirm=preview["token"]), store, project="curloid_project")
        self.assertEqual(store.names(), ["users"])
