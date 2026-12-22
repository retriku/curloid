"""Resolve CLI databases and manage named projects for the local GUI."""

import os
import re
import secrets
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

from .models import StorageError, ValidationError
from .store import Store

DEFAULT_PROJECT = "curloid_project"


def select_project(project: str | None, db: Path | None) -> tuple[str | None, Path]:
    """Return the canonical project and database path, or None for a custom path."""
    if project is None:
        custom = db or os.getenv("CURLOID_DB")
        if custom:
            return None, Path(custom)
        project = DEFAULT_PROJECT

    name = canonical_name(project)
    return name, _path(Path.home() / ".curloid", name)


def canonical_name(project: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}", project):
        raise ValidationError(
            "Invalid project name. Use 1–64 ASCII letters, digits, underscores or hyphens, "
            + "with no leading hyphen."
        )
    return project.lower()


def _path(root: Path, name: str) -> Path:
    if name == DEFAULT_PROJECT:
        return root / "requests.sqlite3"
    return root / "projects" / f"{name}.sqlite3"


def _regular_file(path: Path) -> bool:
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _is_database(path: Path) -> bool:
    """Probe only existing Curloid databases without initializing other files."""
    try:
        if not _regular_file(path):
            return False
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=0)) as db:
            _ = db.execute("SELECT name, template FROM requests LIMIT 0")
        return True
    except (OSError, sqlite3.Error):
        return False


class Projects:
    """A launch context. Each tab selects a workspace independently."""

    def __init__(self, store: Store, project: str):
        self.launch_path: Path = store.path
        self.name: str = project
        parent = store.path.parent
        self.root: Path = parent.parent if parent.name == "projects" else parent
        self.directory: Path = self.root / "projects"
        self.initialized: bool = store.path.exists()

    def refresh_launcher(self) -> None:
        # A project may disappear in a separate GUI process. Only a genuinely
        # new launch is allowed to create a named database on first use.
        if self.name != DEFAULT_PROJECT and self.initialized and not self.launch_path.exists():
            self.name = DEFAULT_PROJECT
            self.launch_path = _path(self.root, self.name)
        self.initialized = self.launch_path.exists()

    def names(self) -> list[str]:
        names = {self.name}
        if self.directory.is_dir() and not self.directory.is_symlink():
            for path in self.directory.glob("*.sqlite3"):
                try:
                    name = canonical_name(path.stem)
                except ValidationError:
                    continue
                if path.name == f"{name}.sqlite3" and _is_database(path):
                    names.add(name)
        return [DEFAULT_PROJECT, *sorted(names - {DEFAULT_PROJECT})]

    def select(self, workspace: str) -> tuple[str, Store]:
        name = canonical_name(workspace)
        path = self.launch_path if name == self.name else _path(self.root, name)
        if self.root.is_symlink() or path.parent.is_symlink():
            raise ValidationError("Project directory cannot be a link")
        if name in (self.name, DEFAULT_PROJECT):
            if path.is_symlink() or (path.exists() and not _regular_file(path)):
                raise ValidationError("Invalid project database")
        elif not _is_database(path):
            raise ValidationError("Unknown project")
        return name, Store(path)

    def create(self, project: str) -> tuple[str, Store]:
        name = canonical_name(project)
        if name in (DEFAULT_PROJECT, self.name):
            raise ValidationError("Project already exists")
        path = _path(self.root, name)
        if self.directory.is_symlink():
            raise ValidationError("Project directory cannot be a link")
        try:
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Publish a fully initialized file without replacing a concurrent creation.
            with TemporaryDirectory(dir=self.directory) as temp:
                staging = Path(temp) / "new.sqlite3"
                _ = Store(staging).names()
                os.link(staging, path)
        except FileExistsError:
            raise ValidationError("Project already exists") from None
        except OSError:
            raise StorageError("Cannot create project database") from None
        return name, Store(path)

    def change(self, name: str, store: Store, target: str | None, expected: str) -> tuple[str, Store]:
        """Rename or remove a validated named project, never a custom path."""
        source = store.path
        if name == DEFAULT_PROJECT or source != _path(self.root, name):
            raise ValidationError("Only named projects can be renamed or deleted")
        if not _is_database(source):
            raise ValidationError("Project is unavailable")
        if target is None:
            result = self.select(DEFAULT_PROJECT)
        else:
            target = canonical_name(target)
            if target in (self.name, DEFAULT_PROJECT):
                raise ValidationError("Project already exists")
            result = target, Store(_path(self.root, target))

        # Moving just the main file is unsafe while SQLite has pending sidecars.
        for path in (source, result[1].path):
            if any(os.path.lexists(str(path) + suffix) for suffix in ("-wal", "-shm", "-journal")):
                raise ValidationError("Project database is busy")
        try:
            with closing(sqlite3.connect(source.absolute().as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                _ = db.execute("BEGIN EXCLUSIVE")
                if _identity(db) != expected or not _regular_file(source):
                    raise ValidationError("Project changed. Reload the project list.")
                if target is None:
                    source.unlink()
                else:
                    destination = result[1].path
                    # Unlike rename on POSIX, link fails if another writer took the name.
                    os.link(source, destination, follow_symlinks=False)
                    try:
                        source.unlink()
                    except OSError:
                        destination.unlink()
                        raise
        except FileExistsError:
            raise ValidationError("Project already exists") from None
        except (OSError, sqlite3.Error):
            raise StorageError("Cannot change project. Check that the database is idle.") from None

        if name == self.name:
            self.name, self.launch_path = result[0], result[1].path
            self.initialized = True
        return result


def _identity(db: sqlite3.Connection) -> str:
    row = cast(tuple[str] | None, db.execute(
        "SELECT token FROM project_identity WHERE slot=1"
    ).fetchone())
    if not row or not row[0]:
        raise ValidationError("Project identity unavailable")
    return row[0]


def project_id(store: Store, *, initialize: bool = False) -> str:
    """Identify a database across writes, independently of its reusable filename."""
    try:
        # Never create a missing file as a side effect of a stale ID check.
        uri = store.path.absolute().as_uri() + ("?mode=rw" if initialize else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db, db:
            if initialize:
                _ = db.execute(
                    "CREATE TABLE IF NOT EXISTS project_identity (slot INTEGER PRIMARY KEY, token TEXT NOT NULL)"
                )
                _ = db.execute(
                    "INSERT OR IGNORE INTO project_identity VALUES (1, ?)", (secrets.token_urlsafe(24),)
                )
            return _identity(db)
    except (sqlite3.Error, OSError):
        pass
    raise ValidationError("Project unavailable or changed. Reload the project list.")
