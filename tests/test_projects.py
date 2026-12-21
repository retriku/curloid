"""Global project selection across CLI invocations and GUI startup."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from curloid.__main__ import main


class ProjectTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home)}
        self.env.pop("CURLOID_DB", None)
        self.root = self.home / ".curloid"

    def cli(self, *args, status=0):
        result = subprocess.run(
            [sys.executable, "-m", "curloid", *args], env=self.env,
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, status, result.stderr)
        return result.stdout

    def test_existing_default_database(self):
        self.cli("save", "legacy", "https://example.org")
        self.assertTrue((self.root / "requests.sqlite3").is_file())
        self.assertEqual(self.cli("--project", "CURLOID_Project", "list"), "legacy\n")
        self.cli("--project", "curloid_project", "var", "set", "id=42")
        self.assertEqual(self.cli("var", "list"), "id\n")
        self.assertFalse((self.root / "projects").exists())

    def test_named_project_isolation(self):
        for project, value in (("TEAM-A", "first"), ("team-b", "second")):
            prefix = ("--project", project)
            self.cli(*prefix, "save", "user", "https://example.org/{id}")
            self.cli(*prefix, "env", "create", "dev")
            self.cli(*prefix, "var", "set", "id=" + value, "--env", "dev")
            self.cli(*prefix, "message", "save", value, "sample")

        for project, value in (("team-a", "first"), ("Team-B", "second")):
            prefix = ("--project", project)
            self.assertEqual(self.cli(*prefix, "message", "list"), value + "\n")
            self.assertEqual(self.cli(*prefix, "run", "--saved", "user", "--env", "dev", "--dry-run"),
                             f"https://example.org/{value}\n")
            self.assertEqual(self.cli(*prefix, "ws", "ws://localhost/{id}", "--env", "dev", "--dry-run"),
                             f"ws://localhost/{value}\n")
        self.cli("--project", "team-a", "delete", "user")
        self.assertEqual(self.cli("--project", "team-b", "list"), "user\n")
        self.assertFalse((self.root / "requests.sqlite3").exists())
        self.assertEqual(sorted(p.name for p in (self.root / "projects").iterdir()),
                         ["team-a.sqlite3", "team-b.sqlite3"])

    def test_precedence_and_conflicting_flags(self):
        custom = self.home / "custom.db"
        explicit = self.home / "explicit.db"
        self.env["CURLOID_DB"] = str(custom)
        self.cli("--project", "demo", "var", "set", "named=1")
        self.cli("--project", "curloid_project", "var", "set", "legacy=1")
        self.assertFalse(custom.exists())
        self.cli("var", "set", "custom=1")
        self.cli("--db", str(explicit), "var", "set", "explicit=1")
        self.assertEqual(self.cli("var", "list"), "custom\n")
        self.assertEqual(self.cli("--db", str(explicit), "var", "list"), "explicit\n")
        self.assertEqual(self.cli("--project", "demo", "var", "list"), "named\n")
        self.assertEqual(self.cli("--project", "curloid_project", "var", "list"), "legacy\n")
        self.cli("--project", "demo", "--db", str(explicit), "list", status=2)

    def test_name_boundaries_and_path_traversal(self):
        for name in ("", " ", " test", "test ", "a.b", "..", "../test", "foo/bar",
                     "foo\\bar", "/absolute", "a:b", "-bad", "雪", "K", "a" * 65, "a\n"):
            with self.subTest(name=name):
                self.cli("--project=" + name, "list", status=2)
        self.assertEqual(list(self.home.iterdir()), [])
        for name in ("_", "0", "A" * 64):
            self.cli("--project", name, "list")
            self.assertTrue((self.root / "projects" / f"{name.lower()}.sqlite3").is_file())

    def test_gui_receives_project_or_custom_database(self):
        custom = self.home / "other.db"
        for flags, env, name, path in (
            ([], {}, "curloid_project", self.root / "requests.sqlite3"),
            (["--project", "Demo"], {"CURLOID_DB": str(custom)}, "demo",
             self.root / "projects" / "demo.sqlite3"),
            (["--db", str(custom)], {}, None, custom),
            ([], {"CURLOID_DB": str(custom)}, None, custom),
        ):
            with self.subTest(flags=flags, env=env), patch.dict(os.environ, self.env | env, clear=True), \
                    patch("sys.argv", ["curloid", *flags, "gui", "--no-browser"]), \
                    patch("curloid.gui.launch") as launch:
                main()
                self.assertEqual(launch.call_args.args[0].path, path)
                self.assertEqual(launch.call_args.kwargs["project"], name)
