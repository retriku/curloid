"""Resolve CLI databases and manage named projects for the local GUI."""

import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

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
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            _ = db.execute("SELECT name, template FROM requests LIMIT 0")
        return True
    except (OSError, sqlite3.Error):
        return False


class Projects:
    """A fixed launch context. Each operation chooses its own database."""

    def __init__(self, store: Store, project: str):
        self.launcher: Store = store
        self.name: str = project
        parent = store.path.parent
        self.root: Path = parent.parent if parent.name == "projects" else parent
        self.directory: Path = self.root / "projects"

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
        path = self.launcher.path if name == self.name else _path(self.root, name)
        if self.root.is_symlink() or path.parent.is_symlink():
            raise ValidationError("Project directory cannot be a link")
        if name in (self.name, DEFAULT_PROJECT):
            if path.is_symlink() or (path.exists() and not _regular_file(path)):
                raise ValidationError("Invalid project database")
        elif not _is_database(path):
            raise ValidationError("Unknown project")
        return name, self.launcher if name == self.name else Store(path)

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
