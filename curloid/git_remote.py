"""Exchange project revisions on main without checking out remote content."""

import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from .models import StorageError, ValidationError
from .revision import MAX_FILES, MAX_FILE_BYTES, MAX_TOTAL_BYTES

_HOST = r"[a-zA-Z0-9][a-zA-Z0-9._-]*"
_REPO = r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*/?"
_FILE = re.compile(r"curloid\.json|variables/global\.json|(?:requests|messages|environments)/[a-zA-Z0-9_-]{1,100}\.json")
_SHA = re.compile(r"[0-9a-f]{40}")
_MAIN = "refs/heads/main"
# Preserve these root files as Git objects. They never enter a project revision.
_METADATA = frozenset({".gitignore", ".gitlab-ci.yml"})


def protocol(url: str) -> str:
    """Only accept explicit transports. Never put tokens or passwords in Git URLs."""
    if url.isprintable() and len(url) <= 2048:
        if re.fullmatch(rf"https://{_HOST}(?::[0-9]{{1,5}})?/{_REPO}", url):
            return "https"
        if re.fullmatch(rf"ssh://(?:{_HOST}@)?{_HOST}(?::[0-9]{{1,5}})?/{_REPO}", url
                        ) or re.fullmatch(rf"git@{_HOST}:{_REPO}", url):
            return "ssh"
        path = Path(url)
        if path.is_absolute() and not url.startswith(("//", "\\\\")):
            try:
                if (path / "HEAD").is_file() and (path / "objects").is_dir():
                    return "file"
            except OSError:
                pass
    raise ValidationError("Use an HTTPS or SSH Git URL without credentials, or an absolute bare repository path.")


def _check_file(name: str, size: int, total: int, *, remote: bool = False) -> None:
    if not _FILE.fullmatch(name) and not (remote and name in _METADATA):
        raise ValidationError("Unexpected file in shared project. Use a dedicated Curloid repository.")
    if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
        raise ValidationError("Shared project exceeds the file or project size limit.")


class Remote:
    """One temporary Git repository per operation. The caller supplies a trusted remote."""

    def __init__(self, url: str) -> None:
        self.url: str = url
        self.head: str = ""
        self._protocol: str = protocol(url)
        self._temp: TemporaryDirectory[str] | None = None

    @property
    def _root(self) -> Path:
        if self._temp is None:
            raise StorageError("Open the Git remote first.")
        return Path(self._temp.name)

    def _git(self, *args: str, data: bytes = b"", limit: int = 512 * 1024) -> bytes:
        # Keep user credentials and identity, but isolate from any parent checkout.
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")
               or k.startswith(("GIT_AUTHOR_", "GIT_COMMITTER_"))
               or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
        env.update(GIT_ALLOW_PROTOCOL=self._protocol, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never",
                   GIT_SSH_COMMAND="ssh -o BatchMode=yes", GIT_NO_REPLACE_OBJECTS="1")
        command = ["git", "-c", f"core.hooksPath={self._root / 'disabled-hooks'}",
                   "-c", "gc.auto=0", "-c", "fetch.fsckObjects=true", "-c", "commit.gpgSign=false", *args]
        try:
            # Git errors can echo credentials or untrusted server messages.
            with TemporaryFile() as output:
                result = subprocess.run(command, cwd=self._root, env=env, input=data, timeout=30,
                                        stdout=output, stderr=subprocess.DEVNULL)
                if result.returncode:
                    if args[0] == "push":
                        raise StorageError("Git push failed. Refresh changes and check write access.")
                    if args[0] == "commit-tree":
                        raise StorageError("Cannot commit. Check Git user.name and user.email.")
                    raise StorageError(f"Git {args[0]} failed. Check the repository, connection and Git credentials.")
                _ = output.seek(0)
                raw = output.read(limit + 1)
                if len(raw) > limit:
                    raise ValidationError("Git response exceeds the shared project limit.")
                return raw
        except subprocess.TimeoutExpired:
            raise StorageError("Git timed out. Check the connection and refresh before retrying.") from None
        except FileNotFoundError:
            raise StorageError("Git is unavailable. Install Git and check PATH.") from None
        except OSError:
            raise StorageError("Cannot run Git or access temporary storage.") from None

    def __enter__(self) -> "Remote":
        try:
            self._temp = TemporaryDirectory(prefix="curloid-git-")
            _ = self._git("init", "--bare", "--template=", "--initial-branch=main", "--object-format=sha1", ".")
            if self._protocol == "file":
                if self._git("-C", self.url, "rev-parse", "--is-bare-repository").strip() != b"true":
                    raise ValidationError("Local sharing requires a bare Git repository.")
            refs = self._git("ls-remote", "--refs", self.url)
            self.head = ""
            if refs:
                if not any(line.endswith(b"\trefs/heads/main") for line in refs.splitlines()):
                    raise ValidationError("Use an empty Git repository or a project on the main branch.")
                _ = self._git("fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--depth=20",
                              self.url, _MAIN)
                self.head = self._git("rev-parse", "--verify", "FETCH_HEAD").decode("ascii").strip()
            return self
        except BaseException as exc:
            self.__exit__()
            if isinstance(exc, OSError):
                raise StorageError("Cannot create temporary Git storage.") from None
            raise

    def __exit__(self, *_exc: object) -> None:
        if self._temp is not None:
            self._temp.cleanup()
            self._temp = None

    def history(self) -> list[str]:
        if not self.head:
            return []
        raw = self._git("log", "--max-count=20", "--format=%h %s", "--abbrev=12", self.head)
        return ["".join(c for c in line if c.isprintable())[:240]
                for line in raw.decode("utf-8", "replace").splitlines()]

    def _entries(self, sha: str) -> list[tuple[str, bytes, int]]:
        if not _SHA.fullmatch(sha):
            raise ValidationError("Expected a complete Git commit ID.")
        # Inspect the full tree before reading any blob. Reject links, executables,
        # submodules and unrelated files so an update cannot silently remove them.
        entries = self._git("ls-tree", "-rlz", sha).rstrip(b"\0").split(b"\0")
        if len(entries) > MAX_FILES:
            raise ValidationError("Too many files in shared project.")
        blobs: list[tuple[str, bytes, int]] = []
        total = 0
        for line in entries:
            match = re.fullmatch(rb"100644 blob ([0-9a-f]{40}) +([0-9]+)\t([ -~]+)", line)
            if not match:
                raise ValidationError("Expected a shared project containing only regular JSON files.")
            name = match[3].decode("ascii")
            size = int(match[2])
            total += size
            _check_file(name, size, total, remote=True)
            blobs.append((name, match[1], size))
        return blobs

    def read(self, sha: str) -> dict[str, str]:
        if not sha:
            return {}
        blobs = [entry for entry in self._entries(sha) if entry[0] not in _METADATA]
        files: dict[str, str] = {}
        total = sum(size for _, _, size in blobs)
        raw = self._git("cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid, _ in blobs),
                        limit=total + 80 * len(blobs))
        pos = 0
        for name, oid, size in blobs:
            header = oid + b" blob " + str(size).encode() + b"\n"
            if name in files or not raw.startswith(header, pos):
                raise ValidationError("Invalid Git project contents.")
            pos += len(header)
            try:
                files[name] = raw[pos:pos + size].decode("utf-8")
            except UnicodeDecodeError:
                raise ValidationError("Shared files must use UTF-8.") from None
            pos += size + 1
        return files

    def _tree(self, files: dict[str, str]) -> str:
        if "curloid.json" not in files or len(files) > MAX_FILES:
            raise ValidationError("Invalid project manifest or file count.")
        # Always use the current parent, even if a historical revision was read.
        retained = [entry for entry in self._entries(self.head) if entry[0] in _METADATA] if self.head else []
        if len(files) + len(retained) > MAX_FILES:
            raise ValidationError("Too many files in shared project.")
        paths: list[str] = []
        total = sum(size for _, _, size in retained)
        try:
            # Only numeric temporary names reach the filesystem. Git receives the
            # logical names as index records, without applying checkout filters.
            for index, (name, text) in enumerate(files.items()):
                data = text.encode("utf-8")
                total += len(data)
                _check_file(name, len(data), total)
                path = f"payload-{index}"
                _ = (self._root / path).write_bytes(data)
                paths.append(path)
        except (OSError, UnicodeEncodeError):
            raise StorageError("Cannot stage shared project files.") from None
        hashes = self._git("hash-object", "-w", "--no-filters", "--stdin-paths",
                           data="".join(p + "\n" for p in paths).encode()).decode("ascii").splitlines()
        records = "".join(f"100644 {oid}\t{name}\0" for name, oid in zip(files, hashes, strict=True))
        records += "".join(f"100644 {oid.decode('ascii')}\t{name}\0" for name, oid, _ in retained)
        _ = self._git("read-tree", "--empty")
        _ = self._git("update-index", "-z", "--index-info", data=records.encode())
        return self._git("write-tree").decode("ascii").strip()

    def push(self, files: dict[str, str], message: str) -> str:
        if not message.strip() or len(message) > 1024 or not message.isprintable():
            raise ValidationError("Use a single-line commit message of 1–1024 characters.")
        parents = ["-p", self.head] if self.head else []
        sha = self._git("commit-tree", self._tree(files), *parents, data=(message + "\n").encode())
        commit = sha.decode("ascii").strip()
        _ = self._git("push", "--quiet", "--no-verify", "--no-follow-tags", self.url, f"{commit}:{_MAIN}")
        self.head = commit
        return commit
