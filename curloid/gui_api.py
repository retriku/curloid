"""Operations available to the authenticated local browser session."""

from collections import Counter
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import cast
from weakref import WeakKeyDictionary

from .capture import extract
from .http_client import get, send, validate_timeout
from .models import BODY_METHODS, CurloidError, ValidationError
from .projects import DEFAULT_PROJECT, Projects, project_id
from .requests import Request, prepare, save_request
from .store import Store

Data = dict[str, object]


def _text(data: Data, key: str, default: str | None = None) -> str:
    value = data.get(key, default)
    if not isinstance(value, str):
        raise ValidationError(f"Expected text for {key}")
    return value


def _strings(data: Data, key: str) -> list[str]:
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(v, str) for v in cast(list[object], value)):
        raise ValidationError(f"Expected a list of strings for {key}")
    return cast(list[str], value)


def _environment(data: Data) -> str | None:
    return None if data.get("env") is None else _text(data, "env")


def _request(data: Data) -> Request:
    method = _text(data, "method", "GET")
    kind = _text(data, "bodyType", "none")
    if method not in ("GET", "WS", *BODY_METHODS) or kind not in ("none", "text", "json"):
        raise ValidationError("Unsupported method or body type")
    if method not in BODY_METHODS and kind != "none":
        raise ValidationError(f"{method} cannot include a request body")
    timeout = data.get("timeout", 10)
    if not isinstance(timeout, (float, int)) or isinstance(timeout, bool):
        raise ValidationError("Expected a numeric timeout")
    validate_timeout(timeout)
    request = Request(
        url=_text(data, "url"), method=method, env=_environment(data), timeout=timeout,
        header=_strings(data, "headers"), var=_strings(data, "vars"), messages=_strings(data, "messages"),
        data=_text(data, "body") if kind == "text" else None,
        json=_text(data, "body") if kind == "json" else None,
        capture_header=_strings(data, "captureHeaders"), capture_json=_strings(data, "captureJson"),
    )
    if method == "WS" and (request.capture_header or request.capture_json):
        raise ValidationError("Response captures require HTTP")
    return request


def _run(action: str, request: Request, store: Store) -> Data:
    websocket = request.method == "WS"
    prepared = prepare(request, store, websocket=websocket)
    if action == "preview":
        return {"url": prepared.url}
    if websocket != (action == "ws_open"):
        raise ValidationError("Method does not match the selected action")
    if websocket:
        from .gui_ws import sessions
        return sessions.open(prepared.url, prepared.headers, request.timeout, store.path,
                             env=request.env, overrides=request.var)

    start = perf_counter()
    if prepared.payload is None:
        response = get(prepared.url, timeout=request.timeout, headers=prepared.headers)
    else:
        response = send(prepared.method, prepared.url, prepared.payload,
                        timeout=request.timeout, headers=prepared.headers)
    elapsed = (perf_counter() - start) * 1000
    result: Data = {
        "status": response.status, "headers": response.headers,
        "body": response.body_bytes.decode("utf-8", errors="replace"),
        "elapsed_ms": round(elapsed, 2), "size": len(response.body_bytes),
        "compressed_size": response.compressed_size,
    }
    if 200 <= response.status < 300 and (prepared.capture_headers or prepared.capture_paths):
        try:
            captures = extract(response, prepared.capture_headers, prepared.capture_paths)
            store.set_vars(captures, request.env)
        except CurloidError as error:
            result["capture_error"] = str(error)
    return result


# Hold the lock only while choosing or changing a project. Network operations
# run concurrently, retaining a lease until any response captures are saved.
_lock = RLock()
_launchers: WeakKeyDictionary[Store, Projects] = WeakKeyDictionary()
_active: Counter[Path] = Counter()
_syncing: set[Path] = set()


def launch_context(store: Store, project: str) -> Projects:
    with _lock:
        if store not in _launchers:
            _launchers[store] = Projects(store, project)
        return _launchers[store]


def _state(store: Store, project: str | None, projects: Projects | None) -> Data:
    names = store.names()
    if projects and store.project_id is None:
        store = Store(store.path, project_id=project_id(store, initialize=True))
    return {
        "project": project, "projects": projects.names() if projects else [],
        "projectId": store.project_id,
        "requests": names, "environments": store.environments(),
        "messages": store.message_names(),
        "methods": {n: store.load_template(n).method for n in names},
    }


def dispatch(data: Data, store: Store, *, project: str | None = None) -> Data:
    action = _text(data, "action")
    changing = action in ("project_rename", "project_delete")
    with _lock:
        projects = None
        if project is not None:
            projects = launch_context(store, project)
            projects.refresh_launcher()
            workspace = projects.name if data.get("workspace") is None else _text(data, "workspace")
            project, store = projects.select(workspace)
            if changing and data.get("workspace") is None:
                raise ValidationError("Select the project to change")
            if changing or "projectId" in data:
                expected = _text(data, "projectId")
                if expected != project_id(store):
                    raise ValidationError("Project changed. Reload the project list.")
                store = Store(store.path, project_id=expected)
            elif action == "send":
                # Bind captures even for clients that omit the optional tab identity.
                _ = store.names()
                store = Store(store.path, project_id=project_id(store, initialize=True))
        elif data.get("workspace") is not None or changing or data.get("projectId") is not None:
            raise ValidationError("Custom databases cannot switch or change projects")

        if action == "projects":
            return {"projects": projects.names() if projects else []}
        if action == "project_create":
            if projects is None:
                raise ValidationError("Custom databases cannot create projects")
            project, store = projects.create(_text(data, "name"))
        if changing and projects is not None and project is not None:
            from .gui_ws import sessions
            if _active[store.path] or sessions.active_for(store.path):
                raise ValidationError("Project in use. Finish requests and disconnect WebSockets first.")
            target = _text(data, "name") if action == "project_rename" else None
            if target is None and _text(data, "confirm") != project:
                raise ValidationError("Confirm deletion with the exact project name")
            if target is None:
                # Prepare the full fallback before irreversibly removing anything.
                fallback_name, fallback = projects.select(DEFAULT_PROJECT)
                _ = _state(fallback, fallback_name, projects)
            project, store = projects.change(project, store, target, _text(data, "projectId"))
        if changing or action in ("state", "project_create"):
            state = _state(store, project, projects)
            if projects is not None and project == projects.name:
                projects.initialized = True
            return state
        if store.path in _syncing:
            raise ValidationError("Git operation in progress. Try again shortly.")
        if action == "git":
            from .gui_ws import sessions
            if projects is None or store.project_id is None:
                raise ValidationError("Select a named project before sharing")
            if _active[store.path] or sessions.active_for(store.path):
                raise ValidationError("Finish requests and disconnect WebSockets before sharing.")
            _syncing.add(store.path)
        _active[store.path] += 1
    try:
        return _dispatch(action, data, store)
    finally:
        with _lock:
            if action == "git":
                _syncing.discard(store.path)
            _active[store.path] -= 1
            if not _active[store.path]:
                del _active[store.path]


def _dispatch(action: str, data: Data, store: Store) -> Data:
    if action == "git":
        from .sharing import sync
        return sync(store, _text(data, "operation"), remote=_text(data, "remote", ""),
                    message=_text(data, "message", ""), resolve=_text(data, "resolve", ""),
                    confirm=_text(data, "confirm", ""))
    if action in ("send", "preview", "ws_open"):
        return _run(action, _request(data), store)
    if action in ("ws_poll", "ws_send", "ws_close"):
        from .gui_ws import sessions
        return sessions.dispatch(data, store)
    if action in ("vars", "var_get", "var_set", "var_unset"):
        env = _environment(data)
        initial = data.get("initial", False)
        if not isinstance(initial, bool):
            raise ValidationError("Expected a boolean initial flag")
        if action in ("vars", "var_get"):
            shared, local = store.variable_layers(env)
            values = shared if initial else shared | local
            if action == "vars":
                result: Data = {"keys": sorted(values)}
                if shared:
                    result.update(shared=list(shared), overridden=sorted(shared.keys() & local.keys()))
                return result
            key = _text(data, "key")
            if key not in values:
                raise ValidationError("Variable not found in this scope")
            return {"value": values[key]}
        key = _text(data, "key")
        if action == "var_unset":
            store.unset_var(key, env, initial=initial)
        elif initial:
            store.set_initial(key, _text(data, "value"), env)
        else:
            store.set_var(key, _text(data, "value"), env)
        return {}

    name = _text(data, "name")
    replace = data.get("replace", False)
    if not isinstance(replace, bool):
        raise ValidationError("Expected a boolean replace flag")
    if action == "load":
        item = store.load_template(name)
        if item.messages is not None:
            return {"name": name, "url": item.url, "method": "WS",
                    "headers": item.headers, "messages": item.messages}
        url, captures, paths, headers, body, _ = item
        kind = "none"
        if body is not None and body.template is not None:
            kind = "json" if body.is_json else "text"
        return {
            "name": name, "url": url, "method": body.method if body else "GET",
            "headers": headers, "captureHeaders": captures, "captureJson": paths,
            "bodyType": kind, "body": body.template if body and body.template else "",
        }
    if action == "save":
        request = _request(data)
        save_request(request, store, name, replace)
    elif action == "delete":
        store.delete(name)
    elif action == "env_create":
        store.create_env(name)
    elif action == "env_delete":
        store.delete_env(name)
    elif action == "message_load":
        return {"text": store.load_message(name)}
    elif action == "message_save":
        store.save_message(name, _text(data, "text"), replace)
    elif action == "message_delete":
        store.delete_message(name)
    else:
        raise ValidationError("Unknown action")
    return {}
