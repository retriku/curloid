# Curloid development

Run these commands from the repository root with [uv](https://docs.astral.sh/uv/getting-started/installation/).

```sh
uv sync --locked
uv run curloid --help
uv run python -m unittest discover
```

Use `uv add` or `uv remove` to change dependencies and commit both `pyproject.toml` and `uv.lock`. For Zed, open the repository root after syncing. BasedPyright uses the project's `.venv`.

## Where to start

Read the [architecture guide](ARCHITECTURE.md) for request preparation, WebSocket sessions, capture rules and project storage. The [README](README.md) covers the public CLI and browser workflows. Update both guides when a change affects those workflows or the underlying design.

## Focused checks

Run these commands from the checkout. Tests use disposable storage and local servers. Allow loopback connections and install Git to run the sharing tests.

```sh
# CLI and GUI WebSocket sessions
uv run python -m unittest tests.test_ws_cli tests.test_ws_session tests.test_gui_ws

# Request templates, HTTP transport and captures
uv run python -m unittest tests.test_templates tests.test_headers tests.test_body tests.test_http_client tests.test_capture

# Project storage and Git sharing
uv run python -m unittest tests.test_store tests.test_gui_projects tests.test_revision tests.test_sharing tests.test_git_remote
```

Before submitting, run the full suite with `uv run --locked python -W error -m unittest discover` and check the diff with `git diff --check`. If Node.js is available, `node --check curloid/web/app.js` checks browser script syntax.

## Browser interface

Run `uv run curloid --db "$(mktemp -d)/demo.db" gui` for an isolated workspace. The browser assets in `curloid/web` need no build step. Keep all remote response content as text and all variable resolution in Python. Use `curloid.requests` for shared CLI and GUI preparation.
