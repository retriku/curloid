"""Portable, deterministic project files. Only explicit initial values enter this format."""

import hashlib
import json
import re
import sqlite3
from typing import cast
from urllib.parse import unquote_plus

from .body import body_keys
from .capture import validate_captures
from .headers import parse_headers
from .models import BODY_METHODS, PostBody, ValidationError
from .store import Store
from .templates import validate as validate_url, validate_key
from .ws_headers import validate_ws_headers

Files = dict[str, str]
_Record = dict[str, object]
MAX_FILES = 1000
MAX_FILE_BYTES = 1024 * 1024
MAX_TOTAL_BYTES = 8 * MAX_FILE_BYTES

_MANIFEST = "curloid.json"
_VERSION = '{"format": 1}\n'
_REQUEST_KEYS = {
    "name", "url", "method", "headers", "captureHeaders", "captureJson", "bodyType", "body",
}
_SECRET = re.compile(r"(?:authorization|api[-_]?key|token|password|secret|cookie)$", re.I)
_REFERENCE = r"\{[a-zA-Z_][a-zA-Z_0-9-]*\}"


def _path(group: str, name: str) -> str:
    # Plain lowercase names get readable paths. Use a disjoint namespace for
    # everything else, including case variants, device names and separators.
    if re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", name) and not re.fullmatch(
        r"con|prn|aux|nul|com\d|lpt\d", name
    ):
        stem = name
    else:
        slug = re.sub("[^a-z0-9_-]+", "-", name.lower())[:30]
        stem = "_" + slug + "_" + hashlib.sha256(name.encode()).hexdigest()
    return f"{group}/{stem}.json"


def _encode(record: _Record) -> str:
    return json.dumps(record, sort_keys=True, indent=2) + "\n"


def _text(record: _Record, key: str) -> str:
    value = record.get(key)
    if not isinstance(value, str):
        raise ValidationError("Expected text in shared project")
    _ = value.encode("utf-8")
    return value


def _strings(record: _Record, key: str) -> list[str]:
    value = record.get(key)
    if not isinstance(value, list) or not all(isinstance(s, str) for s in cast(list[object], value)):
        raise ValidationError("Expected a text list in shared project")
    items = cast(list[str], value)
    for item in items:
        _ = item.encode("utf-8")
    return items


def _request_body(record: _Record) -> PostBody | None:
    method = _text(record, "method")
    kind = _text(record, "bodyType")
    body = _text(record, "body")
    if kind == "none" and not body:
        if method == "GET":
            return None
        if method in BODY_METHODS:
            return PostBody(method=method)
    elif kind in ("text", "json") and method in BODY_METHODS:
        _ = body_keys(body, is_json=kind == "json")
        return PostBody(body, is_json=kind == "json", method=method)
    raise ValidationError("Invalid shared request method or body")


def _check_request(record: _Record) -> None:
    websocket = _text(record, "method") == "WS"
    expected = {"name", "url", "method", "headers", "messages"} if websocket else _REQUEST_KEYS
    if record.keys() != expected:
        raise ValidationError("Invalid shared request fields")
    url = _text(record, "url")
    validate_url(url, websocket=websocket)
    headers = parse_headers(_strings(record, "headers"))
    if websocket:
        validate_ws_headers(headers)
    else:
        validate_captures(_strings(record, "captureHeaders"), _strings(record, "captureJson"))
        _ = _request_body(record)
    for name, value in headers.items():
        if _SECRET.search(name) and value and not re.fullmatch(
            r"(?:(?:Bearer|Basic|Token) +)?" + _REFERENCE, value.strip(), re.I
        ):
            raise ValidationError("Replace literal authentication headers with variable placeholders")
    for field in url.partition("?")[2].partition("#")[0].split("&"):
        key, _, arg = field.partition("=")
        if _SECRET.search(unquote_plus(key)) and arg and not re.fullmatch(_REFERENCE, arg):
            raise ValidationError("Replace literal URL credentials with variable placeholders")


def _initials(record: _Record) -> dict[str, str]:
    if "initial" not in record:
        return {}
    raw = record["initial"]
    if not isinstance(raw, dict) or not raw:
        raise ValidationError("Expected a nonempty map of shared initial values")
    values = cast(_Record, raw)
    for key in values:
        validate_key(key)
    return {key: _text(values, key) for key in values}


def _records(files: Files) -> dict[str, list[_Record]]:
    if len(files) > MAX_FILES or files.get(_MANIFEST) != _VERSION:
        raise ValidationError("Missing or unsupported curloid.json, or too many shared files")
    groups: dict[str, list[_Record]] = {"requests": [], "messages": [], "environments": [], "variables": []}
    size = 0
    try:
        for path, content in files.items():
            length = len(content.encode())
            size += length
            if length > MAX_FILE_BYTES or size > MAX_TOTAL_BYTES:
                raise ValidationError("Shared project exceeds its size limit")
            if path == _MANIFEST:
                continue
            group = path.partition("/")[0]
            raw = cast(object, json.loads(content))
            if group not in groups or not isinstance(raw, dict):
                raise ValidationError("Unexpected shared file")
            record = cast(_Record, raw)
            name = _text(record, "name")
            if not name.strip() or not name.isprintable() or _path(group, name) != path:
                raise ValidationError("Invalid shared file name or path")
            if group == "requests":
                _check_request(record)
            elif group == "messages":
                if record.keys() != {"name", "body"} or name != name.strip():
                    raise ValidationError("Invalid shared message")
                _ = _text(record, "body")
            elif group == "variables":
                if name != "global" or record.keys() != {"name", "initial"}:
                    raise ValidationError("Invalid global variables file")
                _ = _initials(record)
            else:
                if record.keys() not in ({"name"}, {"name", "initial"}) or name != name.strip():
                    raise ValidationError("Invalid shared environment")
                _ = _initials(record)
            # Exact encoding rejects duplicate JSON keys and ensures that
            # immediately exporting an imported project produces no changes.
            if _encode(record) != content:
                raise ValidationError("Expected canonical Curloid JSON without duplicate keys")
            groups[group].append(record)
    except (ValueError, RecursionError):
        raise ValidationError("Invalid JSON or encoding in shared project") from None
    available = {_text(r, "name") for r in groups["messages"]}
    for request in groups["requests"]:
        if request["method"] == "WS":
            linked = _strings(request, "messages")
            if len(set(linked)) != len(linked) or not available.issuperset(linked):
                raise ValidationError("Duplicate or unknown message in shared WebSocket connection")
    return groups


def validate(files: Files) -> None:
    """Check all records before writing anything to the local project."""
    _ = _records(files)


def warnings(files: Files) -> list[str]:
    """Explain the limits of secret detection without echoing any content."""
    groups = _records(files)
    shared = bool(groups["variables"]) or any("initial" in row for row in groups["environments"])
    if not shared and not groups["requests"] and not groups["messages"]:
        return []
    return [
        "Review literal URLs, headers, bodies and messages for secrets before publishing. "
        + "Initial values are shared in plaintext. Local overrides and response captures stay private. "
        + "Check destinations before sending requests that use local credentials."
    ]


def export(db: sqlite3.Connection) -> Files:
    """Read the public templates from one transaction, without resolving variables."""
    store = Store.bind(db)
    files: Files = {_MANIFEST: _VERSION}
    for name in store.names():
        item = store.load_template(name)
        if item.messages is not None:
            files[_path("requests", name)] = _encode({
                "name": name, "url": item.url, "method": "WS",
                "headers": item.headers, "messages": item.messages,
            })
            continue
        url, captures, paths, headers, body, _ = item
        kind = "none"
        if body is not None and body.template is not None:
            kind = "json" if body.is_json else "text"
        files[_path("requests", name)] = _encode({
            "name": name, "url": url, "method": body.method if body is not None else "GET",
            "headers": headers, "captureHeaders": captures, "captureJson": paths,
            "bodyType": kind, "body": (body.template or "") if body else "",
        })
    for name in store.message_names():
        files[_path("messages", name)] = _encode({"name": name, "body": store.load_message(name)})
    environments = store.environments()
    # Read only the public table, never effective defaults or captured values.
    by_scope: dict[str, dict[str, str]] = {}
    for scope, key, value in cast(list[tuple[str, str, str]], db.execute(
        "SELECT scope, key, value FROM initial_variables"
    ).fetchall()):
        by_scope.setdefault(scope, {})[key] = value
    if "" in by_scope:
        files["variables/global.json"] = _encode({"name": "global", "initial": by_scope[""]})
    for name in environments:
        record: _Record = {"name": name}
        if name in by_scope:
            record["initial"] = by_scope[name]
        files[_path("environments", name)] = _encode(record)
    validate(files)
    return dict(sorted(files.items()))


def apply(db: sqlite3.Connection, files: Files) -> None:
    """Replace templates in the caller's transaction, preserving private values."""
    groups = _records(files)
    store = Store.bind(db)
    current = set(store.environments())
    incoming = {_text(r, "name") for r in groups["environments"]}
    for name in current - incoming:
        if db.execute("SELECT 1 FROM variables WHERE scope = ? LIMIT 1", (name,)).fetchone():
            raise ValidationError(
                f"Cannot remove environment {name!r} with local variables. "
                + "Move or unset those values first."
            )
    for name in current - incoming:
        store.delete_env(name)
    for name in incoming - current:
        store.create_env(name)
    # Pull and restore replace just the shared layer, including removals.
    _ = db.execute("DELETE FROM initial_variables")
    for group in ("variables", "environments"):
        for record in groups[group]:
            scope = "" if group == "variables" else _text(record, "name")
            _ = db.executemany(
                "INSERT INTO initial_variables(scope, key, value) VALUES (?, ?, ?)",
                ((scope, key, value) for key, value in _initials(record).items()),
            )
    for name in store.names():
        store.delete(name)
    for name in store.message_names():
        store.delete_message(name)
    for message in groups["messages"]:
        store.save_message(_text(message, "name"), _text(message, "body"))
    for request in groups["requests"]:
        if request["method"] == "WS":
            store.save(_text(request, "name"), _text(request, "url"),
                       request_headers=_strings(request, "headers"), ws_messages=_strings(request, "messages"))
            continue
        store.save(
            _text(request, "name"), _text(request, "url"),
            headers=_strings(request, "captureHeaders"), paths=_strings(request, "captureJson"),
            request_headers=_strings(request, "headers"), post_body=_request_body(request),
        )
