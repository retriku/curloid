"""Local persistence for named request templates."""

import sqlite3
from collections.abc import Generator, Iterable, Mapping, Sequence
from contextlib import closing, contextmanager
from pathlib import Path
from typing import NamedTuple, cast

from .models import BODY_METHODS, PostBody, StorageError, ValidationError
from .templates import validate_key

# Extend the existing post, post_data and post_json rules without a migration.
_METHOD_RULES = {
    method.lower() + suffix: (method, suffix)
    for method in BODY_METHODS for suffix in ("", "_data", "_json")
}


def _check_name(name: str) -> None:
    if not name.strip():
        raise StorageError("Request name cannot be blank")
    if name.splitlines() != [name]:
        raise StorageError("Request name must fit on one line")


def _check_message(name: str) -> None:
    if not name or not name.isprintable() or name.strip() != name:
        raise StorageError("Use a printable message name without surrounding spaces")


def _column(rows: Iterable[tuple[str]]) -> list[str]:
    return [value for (value,) in rows]


class SavedRequest(NamedTuple):
    url: str
    captures: list[str]
    paths: list[str]
    headers: list[str]
    body: PostBody | None
    # None denotes HTTP. An empty list is a WS connection without linked messages.
    messages: list[str] | None

    @property
    def method(self) -> str:
        if self.messages is not None:
            return "WS"
        return self.body.method if self.body else "GET"


class Store:
    def __init__(self, path: str | Path, *, project_id: str | None = None) -> None:
        self.path: Path = Path(path)
        self.project_id: str | None = project_id
        self._bound: sqlite3.Connection | None = None

    @classmethod
    def bind(cls, db: sqlite3.Connection) -> "Store":
        """Use the caller's open transaction for a multi-record import or export."""
        path = cast(str, db.execute("PRAGMA database_list").fetchone()[2])
        store = cls(path or ":memory:")
        store._bound = db
        return store

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection, None, None]:
        """Hold the project write lock until all related changes succeed."""
        with self._connect() as db:
            if not db.in_transaction:
                _ = db.execute("BEGIN IMMEDIATE")
            yield db

    def _verify_project(self, db: sqlite3.Connection) -> None:
        if self.project_id is not None and not db.execute(
            "SELECT 1 FROM project_identity WHERE slot = 1 AND token = ?", (self.project_id,)
        ).fetchone():
            raise StorageError("Project changed. Reopen the project.")

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection, None, None]:
        if self._bound is not None:
            if not self._bound.in_transaction:
                raise StorageError("Expected an open project transaction")
            yield self._bound
            return
        try:
            if self.project_id is None:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                connection = sqlite3.connect(self.path)
            else:
                # A delayed response must never recreate a removed project.
                connection = sqlite3.connect(self.path.absolute().as_uri() + "?mode=rw", uri=True)
            with closing(connection) as db, db:
                _ = db.execute("PRAGMA foreign_keys = ON")
                if self.project_id is not None:
                    # Check the identity under the same lock as the eventual write.
                    _ = db.execute("BEGIN IMMEDIATE")
                    self._verify_project(db)
                _ = db.execute(
                    """CREATE TABLE IF NOT EXISTS requests (
                        name TEXT PRIMARY KEY NOT NULL, template TEXT NOT NULL
                    )"""
                )
                yield db
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"Cannot access request database: {error}") from None

    def save(
        self, name: str, template: str, replace: bool = False, *,
        headers: Sequence[str] = (), paths: Sequence[str] = (),
        request_headers: Sequence[str] = (), post_body: PostBody | None = None,
        ws_messages: Sequence[str] | None = None,
    ) -> None:
        """Save the original template, overwriting only with explicit consent."""
        _check_name(name)
        if post_body is not None and post_body.method not in BODY_METHODS:
            raise StorageError("Unsupported HTTP method")
        conflict = "DO UPDATE SET template = excluded.template" if replace else "DO NOTHING"
        with self._connect() as db:
            cursor = db.execute(
                "INSERT INTO requests (name, template) VALUES (?, ?) ON CONFLICT(name) " + conflict,
                (name, template),
            )
            if not cursor.rowcount:
                raise StorageError(f"Request {name!r} already exists. Use --replace to overwrite it.")

            # Keep all per-request rules in the existing transaction and schema.
            if ws_messages is not None:
                if headers or paths or post_body is not None:
                    raise StorageError("WebSockets cannot have an HTTP body or captures")
                if len(set(ws_messages)) != len(ws_messages):
                    raise StorageError("Duplicate WebSocket message")
                if ws_messages and not set(ws_messages).issubset(Store.bind(db).message_names()):
                    raise StorageError("Unknown WebSocket message. Save the message first.")
            if headers or paths or request_headers or post_body is not None or ws_messages is not None:
                _ = db.execute(
                    """CREATE TABLE IF NOT EXISTS capture_rules (
                        request TEXT NOT NULL, kind TEXT NOT NULL, assignment TEXT NOT NULL
                    )"""
                )
            if _has_rules_table(db):
                _ = db.execute("DELETE FROM capture_rules WHERE request = ?", (name,))
                if ws_messages is not None:
                    _ = db.execute("INSERT INTO capture_rules VALUES (?, 'ws', '')", (name,))
                    _ = db.executemany("INSERT INTO capture_rules VALUES (?, 'ws_message', ?)",
                                       ((name, message) for message in ws_messages))
                if post_body is not None:
                    kind = post_body.method.lower()
                    if post_body.template is not None:
                        kind += "_json" if post_body.is_json else "_data"
                    _ = db.execute(
                        "INSERT INTO capture_rules VALUES (?, ?, ?)",
                        (name, kind, post_body.template or ""),
                    )
                groups = (("header", headers), ("json", paths), ("request_header", request_headers))
                for kind, rules in groups:
                    _ = db.executemany(
                        "INSERT INTO capture_rules VALUES (?, ?, ?)",
                        ((name, kind, rule) for rule in rules),
                    )

    def load(self, name: str) -> str:
        return self.load_with_rules(name)[0]

    def load_with_rules(self, name: str) -> tuple[str, list[str], list[str]]:
        template, headers, paths, _ = self.load_request(name)
        return template, headers, paths

    def load_request(self, name: str) -> tuple[str, list[str], list[str], list[str]]:
        template, headers, paths, outgoing, _ = self.load_http(name)
        return template, headers, paths, outgoing

    def load_http(
        self, name: str,
    ) -> tuple[str, list[str], list[str], list[str], PostBody | None]:
        item = self.load_template(name)
        if item.messages is not None:
            raise StorageError("This is a WebSocket connection. Use ws --saved NAME.")
        return item.url, item.captures, item.paths, item.headers, item.body

    def load_template(self, name: str) -> SavedRequest:
        """Read a request in one snapshot. A missing method rule means a legacy GET."""
        _check_name(name)
        with self._connect() as db:
            if not db.in_transaction:
                _ = db.execute("BEGIN")
            templates = _column(db.execute("SELECT template FROM requests WHERE name = ?", (name,)))
            if not templates:
                raise StorageError(f"Unknown request {name!r}")
            if not _has_rules_table(db):
                return SavedRequest(templates[0], [], [], [], None, None)
            headers: list[str] = []
            paths: list[str] = []
            outgoing: list[str] = []
            groups = {"header": headers, "json": paths, "request_header": outgoing}
            body = None
            messages: list[str] | None = None
            rows = db.execute(
                "SELECT kind, assignment FROM capture_rules WHERE request = ? ORDER BY rowid",
                (name,),
            )
            for kind, value in cast(Iterable[tuple[str, str]], rows):
                if kind in groups:
                    groups[kind].append(value)
                elif kind == "ws" and messages is None and not value:
                    messages = []
                elif kind == "ws_message" and messages is not None:
                    messages.append(value)
                elif kind in _METHOD_RULES and body is None:
                    method, suffix = _METHOD_RULES[kind]
                    body = PostBody(value if suffix else None, is_json=suffix == "_json", method=method)
                else:
                    raise StorageError("Unknown or conflicting saved request rule")
            if messages is not None and (body or headers or paths):
                raise StorageError("Conflicting WebSocket request rules")
            return SavedRequest(templates[0], headers, paths, outgoing, body, messages)

    def names(self) -> list[str]:
        """Return saved names in sorted order."""
        with self._connect() as db:
            return _column(db.execute("SELECT name FROM requests ORDER BY name"))

    def delete(self, name: str) -> None:
        """Remove an existing named template."""
        _check_name(name)
        with self._connect() as db:
            if not db.execute("DELETE FROM requests WHERE name = ?", (name,)).rowcount:
                raise StorageError(f"Unknown request {name!r}")

            if _has_rules_table(db):
                _ = db.execute("DELETE FROM capture_rules WHERE request = ?", (name,))

    @contextmanager
    def _messages(self) -> Generator[sqlite3.Connection, None, None]:
        with self._connect() as db:
            _ = db.execute(
                "CREATE TABLE IF NOT EXISTS messages (name TEXT PRIMARY KEY NOT NULL, body TEXT NOT NULL)"
            )
            yield db

    def save_message(self, name: str, body: str, replace: bool = False) -> None:
        _check_message(name)
        conflict = "DO UPDATE SET body = excluded.body" if replace else "DO NOTHING"
        with self._messages() as db:
            cursor = db.execute(
                "INSERT INTO messages (name, body) VALUES (?, ?) ON CONFLICT(name) " + conflict,
                (name, body),
            )
            if not cursor.rowcount:
                raise StorageError(f"Message {name!r} already exists. Use --replace to overwrite it.")

    def message_names(self) -> list[str]:
        with self._messages() as db:
            return _column(db.execute("SELECT name FROM messages ORDER BY name"))

    def load_message(self, name: str) -> str:
        _check_message(name)
        with self._messages() as db:
            rows = _column(db.execute("SELECT body FROM messages WHERE name = ?", (name,)))
            if not rows:
                raise StorageError(f"Unknown message {name!r}")
            return rows[0]

    def delete_message(self, name: str) -> None:
        _check_message(name)
        with self._messages() as db:
            if not db.execute("DELETE FROM messages WHERE name = ?", (name,)).rowcount:
                raise StorageError(f"Unknown message {name!r}")
            if _has_rules_table(db):
                _ = db.execute("DELETE FROM capture_rules WHERE kind = 'ws_message' AND assignment = ?", (name,))

    @contextmanager
    def _scopes(self) -> Generator[sqlite3.Connection, None, None]:
        """Initialize variable storage separately from legacy request operations."""
        with self._connect() as db:
            if not db.in_transaction:
                _ = db.execute("BEGIN")
            _ = db.execute("CREATE TABLE IF NOT EXISTS environments (name TEXT PRIMARY KEY NOT NULL)")
            _ = db.execute(
                """CREATE TABLE IF NOT EXISTS variables (
                    scope TEXT NOT NULL REFERENCES environments(name) ON DELETE CASCADE,
                    key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(scope, key)
                )"""
            )
            # Only explicit initial values enter Git. Legacy values and captures
            # stay in variables, so upgrading cannot publish existing secrets.
            _ = db.execute(
                """CREATE TABLE IF NOT EXISTS initial_variables (
                    scope TEXT NOT NULL REFERENCES environments(name) ON DELETE CASCADE,
                    key TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(scope, key)
                )"""
            )
            # The empty name is reserved for globals so each key stays unique.
            _ = db.execute("INSERT OR IGNORE INTO environments(name) VALUES ('')")
            yield db

    def create_env(self, name: str) -> None:
        _check_env(name)
        with self._scopes() as db:
            if not db.execute("INSERT OR IGNORE INTO environments VALUES (?)", (name,)).rowcount:
                raise StorageError(f"Environment {name!r} already exists")

    def environments(self) -> list[str]:
        with self._scopes() as db:
            return _column(db.execute(
                "SELECT name FROM environments WHERE name <> '' ORDER BY name"
            ))

    def delete_env(self, name: str) -> None:
        _check_env(name)
        with self._scopes() as db:
            if not db.execute("DELETE FROM environments WHERE name = ?", (name,)).rowcount:
                raise StorageError(f"Unknown environment {name!r}")

    def set_var(self, key: str, value: str, env: str | None = None) -> None:
        self.set_vars({key: value}, env)

    def set_vars(self, values: Mapping[str, str], env: str | None = None) -> None:
        """Commit a complete group of variable updates or none of them."""
        for key in values:
            validate_key(key)
        with self._scopes() as db:
            scope = _scope(db, env)
            _ = db.executemany(
                """INSERT INTO variables(scope, key, value) VALUES (?, ?, ?)
                   ON CONFLICT(scope, key) DO UPDATE SET value = excluded.value""",
                ((scope, key, value) for key, value in values.items()),
            )

    def set_initial(self, key: str, value: str, env: str | None = None) -> None:
        validate_key(key)
        with self._scopes() as db:
            _ = db.execute(
                """INSERT INTO initial_variables(scope, key, value) VALUES (?, ?, ?)
                   ON CONFLICT(scope, key) DO UPDATE SET value = excluded.value""",
                (_scope(db, env), key, value),
            )

    def variable_layers(self, env: str | None = None) -> tuple[dict[str, str], dict[str, str]]:
        """Return shared initials and private overrides separately for one scope."""
        with self._scopes() as db:
            scope = _scope(db, env)
            initial = dict[str, str](db.execute(
                "SELECT key, value FROM initial_variables WHERE scope = ? ORDER BY key", (scope,)
            ))
            local = dict[str, str](db.execute(
                "SELECT key, value FROM variables WHERE scope = ? ORDER BY key", (scope,)
            ))
            return initial, local

    def variables(self, env: str | None = None) -> dict[str, str]:
        initial, local = self.variable_layers(env)
        return dict(sorted((initial | local).items()))

    def unset_var(self, key: str, env: str | None = None, *, initial: bool = False) -> None:
        validate_key(key)
        with self._scopes() as db:
            scope = _scope(db, env)
            query = ("DELETE FROM initial_variables WHERE scope = ? AND key = ?" if initial else
                     "DELETE FROM variables WHERE scope = ? AND key = ?")
            if not db.execute(query, (scope, key)).rowcount:
                if not initial and db.execute(
                    "SELECT 1 FROM initial_variables WHERE scope = ? AND key = ?", (scope, key)
                ).fetchone():
                    raise StorageError("Only a shared initial value exists. Use var unset --initial to remove it.")
                raise StorageError(f"Unknown variable {key!r}")

    def defaults(self, env: str | None) -> dict[str, str]:
        """Read a consistent snapshot without creating or migrating a database."""
        if env is not None:
            _check_env(env)
        if self._bound is not None:
            values = self.variables()
            if env is not None:
                values.update(self.variables(env))
            return values
        try:
            if self.project_id is not None or self.path.exists():
                uri = self.path.absolute().as_uri() + "?mode=ro"
                with closing(sqlite3.connect(uri, uri=True)) as db:
                    _ = db.execute("BEGIN")
                    self._verify_project(db)
                    if db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='variables'"
                    ).fetchone():
                        scope = _scope(db, env)
                        # A scoped initial outranks even a local global. Older
                        # databases have no initial_variables until the next write.
                        if db.execute(
                            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='initial_variables'"
                        ).fetchone():
                            return dict(db.execute(
                                """SELECT key, value FROM (
                                    SELECT scope, key, value, 0 AS priority FROM initial_variables WHERE scope IN ('', ?)
                                    UNION ALL
                                    SELECT scope, key, value, 1 FROM variables WHERE scope IN ('', ?)
                                ) ORDER BY scope, priority""", (scope, scope)
                            ))
                        return dict(db.execute(
                            "SELECT key, value FROM variables WHERE scope IN ('', ?) ORDER BY scope", (scope,)
                        ))
        except (OSError, sqlite3.Error) as error:
            raise StorageError(f"Cannot read variable defaults: {error}") from None
        if env is not None:
            raise StorageError(f"Unknown environment {env!r}")
        return {}


def _has_rules_table(db: sqlite3.Connection) -> bool:
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='capture_rules'"
    ).fetchone() is not None


def _check_env(name: str) -> None:
    if not name.strip() or name.splitlines() != [name] or name != name.strip():
        raise ValidationError("Expected a nonblank environment name without surrounding spaces")


def _scope(db: sqlite3.Connection, env: str | None) -> str:
    if env is None:
        return ""
    _check_env(env)
    if not db.execute("SELECT 1 FROM environments WHERE name = ?", (env,)).fetchone():
        raise StorageError(f"Unknown environment {env!r}")
    return env
