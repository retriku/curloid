"""Local persistence for named request templates."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .models import StorageError


def _check_name(name: str) -> None:
    if not name.strip():
        raise StorageError("Request name cannot be blank")
    if name.splitlines() != [name]:
        raise StorageError("Request name must fit on one line")


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS requests "
                    "(name TEXT PRIMARY KEY NOT NULL, template TEXT NOT NULL)"
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"Cannot access request database: {error}") from None

    def save(self, name: str, template: str, replace: bool = False) -> None:
        """Save the original template, overwriting only with explicit consent."""
        _check_name(name)
        conflict = "DO UPDATE SET template = excluded.template" if replace else "DO NOTHING"
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO requests (name, template) VALUES (?, ?) "
                "ON CONFLICT(name) " + conflict,
                (name, template),
            )
            if not cursor.rowcount:
                raise StorageError(f"Request {name!r} already exists. Use --replace to overwrite it.")

    def load(self, name: str) -> str:
        """Return the original template for a known name."""
        _check_name(name)
        with self._connect() as db:
            row = db.execute("SELECT template FROM requests WHERE name = ?", (name,)).fetchone()
            if row is None:
                raise StorageError(f"Unknown request {name!r}")
            return row[0]

    def names(self) -> list[str]:
        """Return saved names in sorted order."""
        with self._connect() as db:
            return [row[0] for row in db.execute("SELECT name FROM requests ORDER BY name")]

    def delete(self, name: str) -> None:
        """Remove an existing named template."""
        _check_name(name)
        with self._connect() as db:
            if not db.execute("DELETE FROM requests WHERE name = ?", (name,)).rowcount:
                raise StorageError(f"Unknown request {name!r}")
