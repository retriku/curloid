"""Request preparation shared by the terminal and browser interfaces."""

from dataclasses import dataclass, field

from .body import body_keys, resolve_body
from .capture import validate_captures
from .headers import header_keys, parse_headers, resolve_headers
from .http_client import validate_timeout
from .models import BODY_METHODS, PostBody, ValidationError
from .store import Store
from .templates import placeholders, resolve, validate, validate_key
from .ws_headers import protocols, validate_ws_headers


@dataclass
class Request:
    url: str = ""
    saved: str | None = None
    env: str | None = None
    var: list[str] = field(default_factory=list)
    header: list[str] = field(default_factory=list)
    capture_header: list[str] = field(default_factory=list)
    capture_json: list[str] = field(default_factory=list)
    method: str | None = None
    data: str | None = None
    json: str | None = None
    timeout: float = 10
    messages: list[str] = field(default_factory=list)


@dataclass
class Prepared:
    method: str
    url: str
    headers: dict[str, str]
    payload: bytes | None
    capture_headers: list[str]
    capture_paths: list[str]
    messages: list[str] = field(default_factory=list)


def _select_body(args: Request, saved: PostBody | None = None) -> PostBody | None:
    if args.method == "GET":
        if args.data is not None or args.json is not None:
            raise ValidationError("GET cannot include a request body")
        return None
    method = args.method or (saved.method if saved else "POST")
    if method not in BODY_METHODS:
        raise ValidationError("Unsupported HTTP method")
    if args.json is not None:
        return PostBody(args.json, is_json=True, method=method)
    if args.data is not None:
        return PostBody(args.data, method=method)
    # A different verb must not silently forward the previous verb's payload.
    if saved is not None and saved.method == method:
        return saved
    return PostBody(method=method) if args.method else None


def save_request(args: Request, store: Store, name: str, replace: bool) -> None:
    websocket = args.method == "WS" or (args.method is None and args.url.lower().startswith(("ws://", "wss://")))
    validate(args.url, websocket=websocket)
    outgoing = parse_headers(args.header)
    if websocket:
        if args.data is not None or args.json is not None or args.capture_header or args.capture_json:
            raise ValidationError("WebSocket connections cannot include HTTP bodies or captures")
        validate_ws_headers(outgoing)
        store.save(name, args.url, replace=replace, request_headers=args.header, ws_messages=args.messages)
        return
    if args.messages:
        raise ValidationError("Linked messages require a WebSocket connection")
    validate_captures(args.capture_header, args.capture_json)
    body = _select_body(args)
    if body is not None and body.template is not None:
        _ = body_keys(body.template, is_json=body.is_json)
    store.save(name, args.url, replace=replace,
               headers=args.capture_header, paths=args.capture_json,
               request_headers=args.header, post_body=body)


def parse_overrides(assignments: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for assignment in assignments:
        name, sep, value = assignment.partition("=")
        if not name or not sep:
            raise ValidationError("Expected --var NAME=VALUE")
        validate_key(name)
        if name in values:
            raise ValidationError(f"Duplicate variable: {name}")
        values[name] = value
    return values


def prepare(args: Request, store: Store, *, websocket: bool = False) -> Prepared:
    validate_timeout(args.timeout)
    values = parse_overrides(args.var)
    template = args.url
    outgoing = parse_headers(args.header)
    headers, paths = args.capture_header, args.capture_json
    saved_body = None
    messages: list[str] = []
    if args.saved is not None:
        if websocket:
            item = store.load_template(args.saved)
            if item.messages is None:
                raise ValidationError("This is an HTTP request. Use run --saved NAME.")
            template, saved_headers, saved_paths, specs, saved_body, _ = item
            messages = item.messages
        else:
            template, saved_headers, saved_paths, specs, saved_body = store.load_http(args.saved)
        # Discard overridden templates before looking up their variables.
        overridden = {name.lower() for name in outgoing}
        for name, value in parse_headers(specs).items():
            if name.lower() not in overridden:
                outgoing[name] = value
        headers = saved_headers + headers
        paths = saved_paths + paths
    validate_captures(headers, paths)
    url_keys = placeholders(template, websocket=websocket)
    body = None if websocket else _select_body(args, saved_body)
    other_keys = header_keys(outgoing)
    if body is not None and body.template is not None:
        other_keys.update(body_keys(body.template, is_json=body.is_json))
    missing = (url_keys | other_keys) - values.keys()
    if args.env is not None or missing:
        defaults = store.defaults(args.env)
        values.update({key: defaults[key] for key in missing if key in defaults})
    # WebSocket overrides may be intended only for messages sent after opening.
    # Keep rejecting unused overrides on HTTP requests.
    url_values = {k: v for k, v in values.items() if k in url_keys or (not websocket and k not in other_keys)}
    url = resolve(template, url_values, websocket=websocket)
    resolved_headers = resolve_headers(outgoing, values)
    if websocket:
        _ = protocols(resolved_headers)
    payload = b""
    if body is not None and body.template is not None:
        payload = resolve_body(body.template, values, is_json=body.is_json)
        if not any(name.lower() == "content-type" for name in resolved_headers):
            resolved_headers["Content-Type"] = (
                "application/json" if body.is_json else "text/plain; charset=utf-8"
            )
    method = "WS" if websocket else ("GET" if body is None else body.method)
    return Prepared(method, url, resolved_headers, payload if body is not None else None, headers, paths, messages)
