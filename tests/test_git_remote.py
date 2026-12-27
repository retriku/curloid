"""Git plumbing tests using isolated disposable bare repositories."""

import os
import shutil
import subprocess
import tempfile
import unittest
from functools import cached_property
from pathlib import Path
from unittest.mock import patch

from curloid.git_remote import Remote, protocol
from curloid.models import StorageError, ValidationError
from curloid.revision import MAX_FILE_BYTES

_IDENTITY = {
    "GIT_AUTHOR_NAME": "Alice", "GIT_AUTHOR_EMAIL": "alice@example.org",
    "GIT_COMMITTER_NAME": "Alice", "GIT_COMMITTER_EMAIL": "alice@example.org",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}
_FILES = {"curloid.json": '{"format": 1}\n', "messages/hi.json": "🎈\r\n"}


class RemoteValidationTest(unittest.TestCase):
    def test_allowed_transports(self) -> None:
        self.assertEqual(protocol("https://github.com/org/project.git"), "https")
        self.assertEqual(protocol("git@gitlab.com:team/sub/project.git"), "ssh")
        self.assertEqual(protocol("ssh://git@git.example.org:2222/some/repo"), "ssh")

    def test_reject_unsafe_urls_without_echoing_credentials(self) -> None:
        for url in (
            "https://secret@host/repo", "https://host/repo?secret", "http://host/repo",
            "ssh://git:secret@host/repo", "ext::something", "git@-option:repo", "git@host:repo\n",
            "--upload-pack=bad", "file:///tmp/project", "./relative", "ssh://git@host/one;two",
        ):
            with self.subTest(url=url), self.assertRaises(ValidationError) as error:
                _ = Remote(url)
            self.assertNotIn("secret", str(error.exception))

    def test_missing_binary_and_timeout(self) -> None:
        for error in (FileNotFoundError(), subprocess.TimeoutExpired("git", 30)):
            with patch("subprocess.run", side_effect=error), self.assertRaises(StorageError):
                with Remote("https://example.org/project"):
                    self.fail("Cannot start Git")


@unittest.skipUnless(shutil.which("git"), "Git is optional for local projects")
class GitRemoteTest(unittest.TestCase):
    @cached_property
    def repo(self) -> str:
        self.enterContext(patch.dict(os.environ, _IDENTITY))
        repo = Path(self.enterContext(tempfile.TemporaryDirectory())) / "Shared Project.git"
        _ = subprocess.run(["git", "init", "--bare", "--template=", "-q", "-b", "main", str(repo)], check=True)
        return str(repo)

    def test_two_users_history_and_stale_push(self) -> None:
        with Remote(self.repo) as alice:
            self.assertEqual((alice.head, alice.history(), alice.read("")), ("", [], {}))
            first = alice.push(_FILES, "Share a project")
        with Remote(self.repo) as alice, Remote(self.repo) as bob:
            self.assertEqual(bob.read(bob.head), _FILES)
            second = alice.push({"curloid.json": _FILES["curloid.json"]}, "Delete message")
            with self.assertRaisesRegex(StorageError, "push failed"):
                _ = bob.push({**_FILES, "messages/hi.json": "changed"}, "Bob edits")
        with Remote(self.repo) as fresh:
            self.assertEqual(fresh.head, second)
            self.assertEqual(fresh.read(first), _FILES)
            self.assertEqual(fresh.read(second), {"curloid.json": _FILES["curloid.json"]})
            self.assertEqual(fresh.history(), [second[:12] + " Delete message", first[:12] + " Share a project"])

    def test_gitlab_metadata_stays_in_git_across_updates(self) -> None:
        def git(*args: str, data: bytes = b"") -> bytes:
            return subprocess.check_output(["git", "-C", self.repo, *args], input=data).strip()

        with Remote(self.repo) as remote:
            first = remote.push(_FILES, "Share")
        entries = git("ls-tree", first).splitlines()
        for name in (b".gitignore", b".gitlab-ci.yml"):
            oid = git("hash-object", "-w", "--stdin", data=b"# " + name + b"\r\n")
            entries.append(b"100644 blob " + oid + b"\t" + name)
        tree = git("mktree", data=b"\n".join(entries) + b"\n")
        parent = git("commit-tree", tree.decode(), "-p", first, data=b"Add GitLab files").decode()
        _ = git("update-ref", "refs/heads/main", parent)
        with Remote(self.repo) as remote:
            self.assertEqual(remote.read(remote.head), _FILES)
            self.assertEqual(remote.read(first), _FILES)
            updated = {"curloid.json": _FILES["curloid.json"]}
            head = remote.push(updated, "Delete message")
            self.assertEqual(remote.read(head), updated)
        self.assertEqual(git("diff", "--name-only", parent, head), b"messages/hi.json")

    def test_invalid_input_never_publishes(self) -> None:
        with Remote(self.repo) as remote:
            for name in ("../escape", "requests/.git/config", "messages/../../x.json", "README.md",
                         ".gitignore", ".gitlab-ci.yml", "requests/.gitignore"):
                with self.assertRaises(ValidationError):
                    _ = remote.push({**_FILES, name: "text"}, "Bad name")
            with self.assertRaises(ValidationError):
                _ = remote.push({"curloid.json": "x" * (MAX_FILE_BYTES + 1)}, "Too large")
            with self.assertRaises(ValidationError):
                _ = remote.push(_FILES, "   ")
            with self.assertRaises(ValidationError):
                _ = remote.read("--help")
        with Remote(self.repo) as remote:
            self.assertEqual(remote.head, "")

    def test_reject_remote_symbolic_links(self) -> None:
        def plumbing(*args: str, data: bytes = b"") -> str:
            return subprocess.check_output(["git", "-C", self.repo, *args], input=data).decode().strip()

        blob = plumbing("hash-object", "-w", "--stdin", data=b"outside")
        tree = plumbing("mktree", data=f"120000 blob {blob}\tcurloid.json\n".encode())
        commit = plumbing("commit-tree", tree, data=b"Add a link")
        _ = plumbing("update-ref", "refs/heads/main", commit)
        with Remote(self.repo) as remote, self.assertRaises(ValidationError):
            _ = remote.read(remote.head)

    def test_reject_unrelated_branch(self) -> None:
        with Remote(self.repo) as remote:
            _ = remote.push(_FILES, "First commit")
        _ = subprocess.run(["git", "-C", self.repo, "branch", "-m", "main", "other"], check=True)
        with self.assertRaisesRegex(ValidationError, "main"):
            with Remote(self.repo):
                self.fail("Existing repository has no main")
