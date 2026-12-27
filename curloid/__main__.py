"""Command-line entry point for Curloid."""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from .capture import CaptureError, extract
from .http_client import get, send
from .models import BODY_METHODS, StorageError, TransportError, ValidationError
from .projects import select_project
from .requests import Request, prepare, save_request
from .store import Store


@dataclass
class Arguments(Request):
    """Fields populated by the selected argparse command."""

    command: str = ""
    action: str = ""
    db: Path | None = None
    project: str | None = None
    text: str = ""
    assignment: str = ""
    key: str = ""
    name: str = ""
    dry_run: bool = False
    replace: bool = False
    initial: bool = False
    port: int = 0
    no_browser: bool = False
    remote: str = ""
    message: str = ""
    resolve: str = ""
    confirm: str = ""


def _run(args: Arguments, store: Store) -> None:
    websocket = args.command == "ws"
    request = prepare(args, store, websocket=websocket)
    url, resolved_headers = request.url, request.headers
    headers, paths = request.capture_headers, request.capture_paths
    if args.dry_run:
        print(url)
        return
    if websocket:
        try:
            from .ws_session import run_session
        except ImportError:
            raise TransportError(
                "WebSocket support requires websockets. Run uv sync --locked and use uv run curloid ws"
            ) from None
        run_session(url, resolved_headers, args.timeout, store, request.messages, env=args.env, overrides=args.var)
        return
    if request.payload is None:
        response = get(url, timeout=args.timeout, headers=resolved_headers)
    else:
        response = send(request.method, url, request.payload, timeout=args.timeout, headers=resolved_headers)
    print(f"HTTP {response.status}", file=sys.stderr)
    if response.compressed_size is not None:
        print(f"{response.compressed_size} B compressed, {len(response.body_bytes)} B uncompressed",
              file=sys.stderr)
    _ = sys.stdout.buffer.write(response.body_bytes)
    if 200 <= response.status < 300 and (headers or paths):
        store.set_vars(extract(response, headers, paths), args.env)
    if response.status >= 400:
        raise SystemExit(1)


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="curloid", allow_abbrev=False, description="Send HTTP requests and open live WebSocket sessions."
    )
    storage = parser.add_mutually_exclusive_group()
    _ = storage.add_argument(
        "--project", metavar="NAME",
        help="Use a named project (default curloid_project). Overrides CURLOID_DB.",
    )
    _ = storage.add_argument(
        "--db", type=Path,
        help="Override the saved request database file (or set CURLOID_DB)",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    gui = commands.add_parser("gui", allow_abbrev=False, help="Open the local browser interface")
    _ = gui.add_argument("--no-browser", action="store_true", help="Print the local URL without opening it")
    _ = gui.add_argument("--port", type=int, default=0, help="Local port (default: automatically selected)")
    run = commands.add_parser("run", allow_abbrev=False, help="Send or preview an HTTP request")
    source = run.add_mutually_exclusive_group(required=True)
    _ = source.add_argument("url", metavar="URL", nargs="?")
    _ = source.add_argument("--saved", metavar="NAME", help="Use a saved template")
    ws = commands.add_parser(
        "ws", allow_abbrev=False, help="Open a WebSocket session",
        epilog="Type literal text, /send NAME, /list, /headers, /help or /quit. " +
               "/send expands {variables} from --var, the selected environment and globals.",
    )
    ws_source = ws.add_mutually_exclusive_group(required=True)
    _ = ws_source.add_argument("url", metavar="URL", nargs="?", help="ws:// or wss:// URL template")
    _ = ws_source.add_argument("--saved", metavar="NAME", help="Open a saved WebSocket connection")
    for command in (run, ws):
        _ = command.add_argument("--env", metavar="NAME", help="Use this environment for this run only")
        _ = command.add_argument("--var", action="append", default=[], metavar="NAME=VALUE")
        _ = command.add_argument("--timeout", type=float, default=10,
                                 help="Timeout in seconds (default 10, opening and closing for ws)")
        _ = command.add_argument("--dry-run", action="store_true", help="Print the URL without sending")
    message = commands.add_parser("message", allow_abbrev=False, help="Manage WebSocket text messages")
    actions = message.add_subparsers(dest="action", required=True)
    save_message = actions.add_parser("save", allow_abbrev=False, help="Save text or JSON with {variables} in string values")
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
    _ = save.add_argument("--message", dest="messages", action="append", default=[], metavar="NAME",
                          help="Link an existing WebSocket message (repeatable)")
    for command in (run, save, ws):
        _ = command.add_argument(
            "-H", "--header", action="append", default=[], metavar="NAME: VALUE",
            help="Send a request header, e.g. 'Authorization: Bearer {token}' (repeatable)",
        )
    for command in (run, save):
        _ = command.add_argument(
            "-X", "--method", type=str.upper, choices=("GET", *BODY_METHODS, "WS") if command is save else ("GET", *BODY_METHODS),
            help="Request method (use WS when saving a WebSocket base URL variable)",
        )
        bodies = command.add_mutually_exclusive_group()
        _ = bodies.add_argument("-d", "--data", metavar="TEXT", help="Send UTF-8 text with {variables}")
        _ = bodies.add_argument("--json", metavar="JSON", help="Send JSON with {variables} in string values")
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
        _ = command.add_argument("--initial", action="store_true",
                                 help="Manage initial values shared in Git. Never use secrets.")
        if action == "set":
            _ = command.add_argument("assignment", metavar="KEY=VALUE")
        elif action == "unset":
            _ = command.add_argument("key", metavar="KEY")

    git = commands.add_parser("git", allow_abbrev=False, help="Share saved templates on Git main")
    actions = git.add_subparsers(dest="action", required=True)
    for action, help_text in (
        ("share", "Publish to an empty repository"), ("join", "Import into an empty project"),
        ("status", "Check for changes"), ("history", "List recent commits"),
        ("diff", "Compare local files to main"), ("push", "Commit and push local changes"),
        ("pull", "Apply changes from main"), ("unlink", "Disconnect without deleting data"),
        ("restore", "Recover the last local conflict backup"),
    ):
        command = actions.add_parser(action, help=help_text, allow_abbrev=False)
        if action in ("share", "join"):
            _ = command.add_argument("remote", help="SSH or HTTPS URL, or absolute bare repository path")
        if action in ("push", "share"):
            _ = command.add_argument("-m", "--message", default="", help="Commit message")
        if action in ("push", "pull"):
            _ = command.add_argument("--resolve", default="", choices=["local" if action == "push" else "remote"],
                                     help="Choose one entire project version on conflict")
        if action not in ("status", "history", "diff"):
            _ = command.add_argument("--confirm", default="", metavar="TOKEN", help="Apply a reviewed preview")

    args = parser.parse_args(namespace=Arguments())
    try:
        project, database = select_project(args.project, args.db)
        store = Store(database)
        if args.command == "git":
            from .sharing import run_cli
            if project is None:
                raise ValidationError("Git sharing requires a named project")
            run_cli(store, args.action, args.remote, args.message, args.confirm, args.resolve)
        elif args.command == "save":
            save_request(args, store, args.name, args.replace)
        elif args.command == "gui":
            from .gui import launch
            launch(store, args.port, open_browser=not args.no_browser, project=project)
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
                if args.initial:
                    store.set_initial(key, value, args.env)
                else:
                    store.set_var(key, value, args.env)
            elif args.action == "unset":
                store.unset_var(args.key, args.env, initial=args.initial)
            else:
                values = store.variable_layers(args.env)[0] if args.initial else store.variables(args.env)
                for key in values:
                    print(key)
        else:
            _run(args, store)
    except ValidationError as error:
        parser.error(str(error))
    except (CaptureError, TransportError, StorageError) as error:
        parser.exit(1, f"curloid: {error}\n")


if __name__ == "__main__":
    main()
