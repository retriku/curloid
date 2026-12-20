"""Command-line entry point for Curloid."""

import argparse
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .body import body_keys, resolve_body
from .capture import CaptureError, extract, validate_captures
from .headers import header_keys, parse_headers, resolve_headers
from .http_client import get, post, validate_timeout
from .models import PostBody, StorageError, TransportError, ValidationError
from .store import Store
from .templates import placeholders, resolve, validate


@dataclass
class Arguments(argparse.Namespace):
    """Fields populated by the selected argparse command."""

    command: str = ""
    action: str = ""
    db: Path | None = None
    env: str | None = None
    var: list[str] = field(default_factory=list)
    header: list[str] = field(default_factory=list)
    capture_header: list[str] = field(default_factory=list)
    capture_json: list[str] = field(default_factory=list)
    method: str | None = None
    data: str | None = None
    json: str | None = None
    text: str = ""
    assignment: str = ""
    key: str = ""
    name: str = ""
    url: str = ""
    saved: str | None = None
    timeout: float = 10
    dry_run: bool = False
    replace: bool = False


def _select_body(args: Arguments, saved: PostBody | None = None) -> PostBody | None:
    if args.method == "GET":
        if args.data is not None or args.json is not None:
            raise ValidationError("GET cannot include a request body")
        return None
    if args.json is not None:
        return PostBody(args.json, is_json=True)
    if args.data is not None:
        return PostBody(args.data)
    if saved is not None:
        return saved
    return PostBody() if args.method == "POST" else None


def _run(args: Arguments, store: Store) -> None:
    validate_timeout(args.timeout)
    values: dict[str, str] = {}
    for assignment in args.var:
        name, sep, value = assignment.partition("=")
        if not name or not sep:
            raise ValidationError("Expected --var NAME=VALUE")
        if name in values:
            raise ValidationError(f"Duplicate variable: {name}")
        values[name] = value

    template = args.url
    outgoing = parse_headers(args.header)
    headers, paths = args.capture_header, args.capture_json
    saved_body = None
    if args.saved is not None:
        template, saved_headers, saved_paths, specs, saved_body = store.load_http(args.saved)
        # Discard overridden templates before looking up their variables.
        overridden = {name.lower() for name in outgoing}
        for name, value in parse_headers(specs).items():
            if name.lower() not in overridden:
                outgoing[name] = value
        headers = saved_headers + headers
        paths = saved_paths + paths
    validate_captures(headers, paths)
    websocket = args.command == "ws"
    if websocket:
        for name in outgoing:
            if name.lower() in ("connection", "upgrade") or name.lower().startswith("sec-websocket-"):
                raise ValidationError("WebSocket handshake headers are managed automatically")
    url_keys = placeholders(template, websocket=websocket)
    body = _select_body(args, saved_body)
    other_keys = header_keys(outgoing)
    if body is not None and body.template is not None:
        other_keys.update(body_keys(body.template, is_json=body.is_json))
    missing = (url_keys | other_keys) - values.keys()
    if args.env is not None or missing:
        defaults = store.defaults(args.env)
        values.update({key: defaults[key] for key in missing if key in defaults})
    # Preserve URL errors for overrides unused by any part of the request.
    url_values = {k: v for k, v in values.items() if k in url_keys or k not in other_keys}
    url = resolve(template, url_values, websocket=websocket)
    resolved_headers = resolve_headers(outgoing, values)
    payload = b""
    if body is not None and body.template is not None:
        payload = resolve_body(body.template, values, is_json=body.is_json)
        if not any(name.lower() == "content-type" for name in resolved_headers):
            resolved_headers["Content-Type"] = (
                "application/json" if body.is_json else "text/plain; charset=utf-8"
            )
    if args.dry_run:
        print(url)
        return
    if websocket:
        try:
            from .ws_session import run_session
        except ImportError:
            raise TransportError(
                "WebSocket support requires websockets. Run python3 -m pip install -r requirements-ws.txt"
            ) from None
        run_session(url, resolved_headers, args.timeout, store)
        return
    if body is None:
        response = get(url, timeout=args.timeout, headers=resolved_headers)
    else:
        response = post(url, payload, timeout=args.timeout, headers=resolved_headers)
    print(f"HTTP {response.status}", file=sys.stderr)
    _ = sys.stdout.buffer.write(response.body_bytes)
    if 200 <= response.status < 300 and (headers or paths):
        store.set_vars(extract(response, headers, paths), args.env)
    if response.status >= 400:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="curloid", allow_abbrev=False, description="Send HTTP requests and open live WebSocket sessions."
    )
    _ = parser.add_argument(
        "--db", type=Path,
        help="Override the saved request database file (or set CURLOID_DB)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", allow_abbrev=False, help="Send or preview a GET or POST request")
    source = run.add_mutually_exclusive_group(required=True)
    _ = source.add_argument("url", metavar="URL", nargs="?")
    _ = source.add_argument("--saved", metavar="NAME", help="Use a saved template")
    ws = commands.add_parser(
        "ws", allow_abbrev=False, help="Open a WebSocket session",
        epilog="Type text, /send NAME, /list, /help or /quit. Incoming messages appear immediately.",
    )
    _ = ws.add_argument("url", metavar="URL", help="ws:// or wss:// URL template")
    for command in (run, ws):
        _ = command.add_argument("--env", metavar="NAME", help="Use this environment for this run only")
        _ = command.add_argument("--var", action="append", default=[], metavar="NAME=VALUE")
        _ = command.add_argument("--timeout", type=float, default=10,
                                 help="Timeout in seconds (default 10, opening and closing for ws)")
        _ = command.add_argument("--dry-run", action="store_true", help="Print the URL without sending")
    message = commands.add_parser("message", allow_abbrev=False, help="Manage WebSocket text messages")
    actions = message.add_subparsers(dest="action", required=True)
    save_message = actions.add_parser("save", allow_abbrev=False, help="Save a reusable text or JSON payload")
    _ = save_message.add_argument("name", metavar="NAME")
    _ = save_message.add_argument("text", metavar="TEXT")
    _ = save_message.add_argument("--replace", action="store_true", help="Overwrite an existing message")
    _ = actions.add_parser("list", allow_abbrev=False, help="List message names")
    remove_message = actions.add_parser("delete", allow_abbrev=False, help="Delete a saved message")
    _ = remove_message.add_argument("name", metavar="NAME")
    save = commands.add_parser("save", allow_abbrev=False, help="Save a named URL template")
    _ = save.add_argument("name", metavar="NAME")
    _ = save.add_argument("url", metavar="URL")
    _ = save.add_argument("--replace", action="store_true", help="Overwrite an existing name")
    for command in (run, save, ws):
        _ = command.add_argument(
            "-H", "--header", action="append", default=[], metavar="NAME: VALUE",
            help="Send a request header, e.g. 'Authorization: Bearer {token}' (repeatable)",
        )
    for command in (run, save):
        _ = command.add_argument(
            "-X", "--method", type=str.upper, choices=("GET", "POST"),
            help="HTTP method (default GET, or POST with a body)",
        )
        bodies = command.add_mutually_exclusive_group()
        _ = bodies.add_argument("-d", "--data", metavar="TEXT", help="POST UTF-8 text with {variables}")
        _ = bodies.add_argument("--json", metavar="JSON", help="POST JSON with {variables} in string values")
        _ = command.add_argument(
            "--capture-header", action="append", default=[], metavar="KEY=HEADER",
            help="Store the first matching response header after a 2xx response (repeatable)",
        )
        _ = command.add_argument(
            "--capture-json", action="append", default=[], metavar="KEY=JSONPATH",
            help="Store a JSON scalar after a 2xx response, e.g. 'id=$.users[0].id' (repeatable)",
        )
    _ = commands.add_parser("list", allow_abbrev=False, help="List saved request names")
    delete = commands.add_parser("delete", allow_abbrev=False, help="Delete a saved request")
    _ = delete.add_argument("name", metavar="NAME")
    env = commands.add_parser("env", allow_abbrev=False, help="Manage environments")
    actions = env.add_subparsers(dest="action", required=True)
    for action in ("create", "list", "delete"):
        command = actions.add_parser(action, allow_abbrev=False)
        if action != "list":
            _ = command.add_argument("name", metavar="NAME")

    var = commands.add_parser("var", allow_abbrev=False, help="Manage stored variables")
    actions = var.add_subparsers(dest="action", required=True)
    for action in ("set", "list", "unset"):
        command = actions.add_parser(action, allow_abbrev=False)
        _ = command.add_argument("--env", metavar="NAME", help="Use this scope instead of globals")
        if action == "set":
            _ = command.add_argument("assignment", metavar="KEY=VALUE")
        elif action == "unset":
            _ = command.add_argument("key", metavar="KEY")

    args = parser.parse_args(namespace=Arguments())
    store = Store(args.db or os.getenv("CURLOID_DB") or Path.home() / ".curloid" / "requests.sqlite3")
    try:
        if args.command == "save":
            validate(args.url)
            _ = parse_headers(args.header)
            validate_captures(args.capture_header, args.capture_json)
            body = _select_body(args)
            if body is not None and body.template is not None:
                _ = body_keys(body.template, is_json=body.is_json)
            store.save(args.name, args.url, replace=args.replace,
                       headers=args.capture_header, paths=args.capture_json,
                       request_headers=args.header, post_body=body)
        elif args.command == "list":
            for name in store.names():
                print(name)
        elif args.command == "delete":
            store.delete(args.name)
        elif args.command == "message":
            if args.action == "save":
                store.save_message(args.name, args.text, args.replace)
            elif args.action == "delete":
                store.delete_message(args.name)
            else:
                for name in store.message_names():
                    print(name)
        elif args.command == "env":
            if args.action == "create":
                store.create_env(args.name)
            elif args.action == "delete":
                store.delete_env(args.name)
            else:
                for name in store.environments():
                    print(name)
        elif args.command == "var":
            if args.action == "set":
                key, sep, value = args.assignment.partition("=")
                if not sep:
                    raise ValidationError("Expected KEY=VALUE")
                store.set_var(key, value, args.env)
            elif args.action == "unset":
                store.unset_var(args.key, args.env)
            else:
                for key in store.variables(args.env):
                    print(key)
        else:
            _run(args, store)
    except ValidationError as error:
        parser.error(str(error))
    except (CaptureError, TransportError, StorageError) as error:
        parser.exit(1, f"curloid: {error}\n")


if __name__ == "__main__":
    main()
