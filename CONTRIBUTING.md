# Curloid development

Use Python 3.11 or newer. Install optional Brotli decoding with `python -m pip install -r requirements-br.txt` to include Brotli tests. Install the optional WebSocket dependency with `python -m pip install -r requirements-ws.txt` for live sessions and their tests. Run these commands from the repository root.

```sh
python -m curloid --help
python -m unittest discover
```

Issue #1 provides help and interface stubs. The CLI reports an error for unfinished commands. Each module owner adds unit tests alongside the implementation.

| Owner | Issues | Responsibility |
| --- | --- | --- |
| A | #1, #5 | CLI entry point, shared models, smoke tests and command dispatch |
| B | #2 | URL templates in `curloid/templates.py` |
| C | #3 | GET requests in `curloid/http_client.py` |
| D | #4 | SQLite persistence in `curloid/store.py` |
| E | #6 | End-to-end tests and README quickstart |

## Shared interfaces

- `templates.validate(template)` checks an HTTP(S) template offline. It returns None on success. `templates.resolve(template, values)` validates and encodes substitutions in path segments and query values. Both raise `ValidationError` on invalid input.
- `http_client.get(url, timeout=10, *, headers=None)` takes a resolved URL, a timeout in seconds and optional resolved request headers. Return `Response(status, body_bytes, headers)` even for HTTP errors. Reject unsupported schemes with `ValidationError` and report network failures with `TransportError`.
- `http_client.post(url, body, timeout=10, *, headers=None)` sends UTF-8 bytes from `body.resolve_body`. `Store.load_http(name)` includes the optional POST body alongside the URL, captures and request headers. A missing POST rule selects GET.
- `Store(path)` takes a database filename. `save(name, template, replace=False)` stores the original template. `load(name)` returns it, `names()` returns sorted names and `delete(name)` removes one entry. Report blank names, unintended overwrites, missing entries and database failures with `StorageError`.
- `capture.validate_captures(headers, paths)` checks rules before sending. `capture.extract(response, headers, paths)` returns a variable dictionary or raises `CaptureError`. The CLI calls `Store.set_vars(values, env)` once per successful capture group. `Store.load_with_rules(name)` returns the URL and both rule lists.
- `Store.load_request(name)` also returns outgoing header templates. Parse them with `headers.parse_headers` and resolve them at run time with `headers.resolve_headers`.
- These errors inherit from `CurloidError` in `curloid/models.py`. The CLI handles these failures and presents their messages on stderr.

## Browser interface

Run `python3 -m curloid --db "$(mktemp -d)/demo.db" gui` for an isolated workspace. The browser assets in `curloid/web` need no build step. Keep all remote response content as text and all variable resolution in Python. Use `curloid.requests` for shared CLI and GUI preparation. Run the suite with the optional WebSocket dependency installed to include the loopback session tests.
