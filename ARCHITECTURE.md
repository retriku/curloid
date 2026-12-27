# Curloid architecture

Curloid runs locally. The CLI and the Python server behind the browser interface use the same request preparation code and project database. Python opens outbound HTTP and WebSocket connections in both modes. The browser only needs to reach the local server.

For setup and examples, see the [README](README.md). For test commands, see [Contributing](CONTRIBUTING.md).

## Components

```mermaid
flowchart TD
    CLI["CLI · __main__.py"] --> Prep["requests.py"]
    Browser["Browser · web/app.js"] -->|POST /api| GUI["gui.py and gui_api.py"]
    GUI --> Prep
    Prep -->|prepare| HTTP["HTTP · http_client.py"]
    Prep -->|prepare| WS["WebSocket · ws_session.py or gui_ws.py"]
    Prep <-->|templates and defaults| Store[("Project SQLite · store.py")]
    HTTP --> Decode["compression.py"]
    Decode -->|2xx with capture rules| Capture["capture.py"]
    Capture -->|write all targets together| Store
    WS -->|predefined message| Render["ws_message.py"]
    Store -->|current defaults| Render
    Render -->|resolved text| WS
    Store <-->|export or apply| Revision["revision.py"]
    Revision <--> Sync["sharing.py and git_remote.py"]
    Sync <-->|explicit sync| Git["Project Git repository"]
```

The arrows show data flow. The [CLI](curloid/__main__.py) and [GUI dispatcher](curloid/gui_api.py) choose the transport after preparation. Preview stops before that choice. Git sharing runs only on explicit commands.

## From editor to network

1. **Select storage.** [projects.py](curloid/projects.py) resolves `--project` or `--db`. Without either, `CURLOID_DB` takes precedence over the default project. Each named project has its own SQLite file. See [project paths and switching](README.md#projects).
2. **Build a request.** CLI arguments and GUI fields feed the `Request` model in [requests.py](curloid/requests.py). The CLI can pass a saved name to `prepare`. The GUI loads a template into editable fields first, so an unsaved change can be sent without overwriting the saved version.
3. **Save or prepare.** `save_request` validates and stores the original template offline. `prepare` resolves values for one execution and returns `Prepared` with the method, URL, headers, optional payload, capture rules and message links. A CLI header override replaces a saved header by case-insensitive name before variable lookup.
4. **Preview or execute.** CLI `--dry-run` and GUI preview return only the resolved URL. They validate the request or WebSocket handshake inputs locally. Only a live connection can verify server acceptance. Predefined messages are evaluated later, so a successful preview says nothing about missing message variables.

### Variable resolution

Temporary overrides win over values in the selected environment, which win over global values. Within a scope a local edit or capture wins over the shared initial value. An empty string is a value. An explicit override can be used solely by a later WebSocket message. HTTP rejects unused overrides.

| Destination | Resolver | Behavior |
| --- | --- | --- |
| URL | [templates.py](curloid/templates.py) | Validates scheme, host, port and base URL. Encodes path segments and query values separately. |
| Header | [headers.py](curloid/headers.py) | Validates names and values and substitutes without URL encoding. |
| HTTP body | [body.py](curloid/body.py) | Renders UTF-8 bytes. JSON mode escapes substitutions inside string values and preserves keys. |
| Predefined WebSocket message | [ws_message.py](curloid/ws_message.py) | Uses the body renderer for valid JSON or plain text and returns a text frame payload. |

Substitution runs once. A captured value containing `{anotherName}` remains data. In saved GraphQL queries, use `{ status }` for a field selection because `{status}` is a placeholder.

## HTTP response and capture

[http_client.py](curloid/http_client.py) sends GET, POST, PUT, PATCH and DELETE. GET has no payload. For other methods an empty payload still carries the selected verb. Switching verbs does not silently reuse the previous body. The client returns redirects and HTTP error responses to the caller.

[compression.py](curloid/compression.py) decodes supported content encodings before display or capture. The response retains the original headers and, for compressed responses, the encoded byte count. The decoded size is the length of `body_bytes`. CLI stdout receives bytes. The GUI decodes them as UTF-8 with replacement for display.

For 2xx responses, [capture.py](curloid/capture.py) extracts the requested headers and JSONPath scalar values. The caller passes the complete set to `Store.set_vars` in one write. If extraction fails, previous values remain. The GUI reports a capture error alongside the response. The CLI preserves the response body and exits with an error.

## WebSocket lifecycle

[ws_headers.py](curloid/ws_headers.py) separates `Sec-WebSocket-Protocol` offers from custom headers for negotiation by the WebSocket library. Only selected generated headers appear in the automatic header view. A connection uses the URL and handshake headers resolved when it opens.

- **CLI.** [ws_session.py](curloid/ws_session.py) runs asynchronous input and receive tasks. `/list` shows linked names or the whole message library when no links exist. `/send NAME` loads the latest saved text. Plain input lines are literal.
- **GUI.** [gui_ws.py](curloid/gui_ws.py) maps a session ID to a socket, database path, environment and temporary overrides. `ws_open` creates the session. The browser polls with `ws_poll` and sends drafts with `ws_send`. A selected message marks the draft for rendering even after edits. Clearing the selection enables literal input. `ws_close` releases the socket. A timer removes abandoned sessions after more than two minutes without API activity.

### Trace a captured token

Suppose an HTTP response supplies `$.access_token` and a saved `connection_init` message contains `"Authorization":"Bearer {token}"`.

1. The HTTP capture writes `token` to the selected scope. The saved message still contains `{token}`.
2. Opening the WebSocket negotiates the subprotocol. Curloid waits for an explicit send.
3. On send, `render_message` reads current defaults for the session environment as needed and applies temporary overrides. A missing variable stops that frame and leaves the socket available for another attempt.
4. The server receives the escaped payload. The GUI records the outgoing template. A server echo can still reveal the resolved value.
5. A later capture can change the next message on the same socket. Refreshing a handshake header requires a new connection.

See the [CLI and browser walkthrough](README.md#use-an-http-token-in-a-websocket-message).

## Persistence and sharing

[store.py](curloid/store.py) owns SQLite access. Tables are created as needed. A saved request and its associated rules are replaced together.

| Data | Local representation | Git representation |
| --- | --- | --- |
| HTTP templates and WS connections | `requests` plus ordered `capture_rules` rows for method, body, headers, captures or message links | `requests/` |
| Predefined messages | `messages`, referenced by name | `messages/` with original text |
| Environments | `environments` | `environments/` with names and optional `initial` maps |
| Shared initial values | `initial_variables` | `variables/global.json` for globals and the corresponding environment file for scoped keys |
| Local overrides and response captures | `variables` | Excluded |
| Project identity, Git link and conflict backup | Project metadata in SQLite | Excluded |

`Store.load_template` returns a `SavedRequest`. A `messages` value of `None` identifies HTTP. An empty list identifies WS with the full project picker. A populated list defines the linked names. The explicit WS marker preserves the empty-list case. Legacy requests without a method rule default to GET. Deleting a message removes its links, while deleting a connection keeps its messages.

[revision.py](curloid/revision.py) exports canonical JSON and validates incoming files, including message references. It restores messages before their connections. [sharing.py](curloid/sharing.py) compares local and remote content against the last shared version. A confirmation binds the reviewed change to the project and revision. If both sides diverge, the user chooses a whole version. Accepting the remote version in a conflict saves one local backup. [git_remote.py](curloid/git_remote.py) handles Git operations against the project's dedicated repository.

**Privacy boundary.** SQLite stores variables in plaintext. Git exports only explicit initial values and literal text in templates and messages. Captures write only to `variables`. Older databases keep all existing values there. Pull and restore replace `initial_variables` while preserving private values. A remote environment deletion is blocked if the environment still has local overrides. Review destinations and placeholders before sending imported templates. Importing alone sends no API request to those destinations.

## Local browser boundary

[gui.py](curloid/gui.py) serves [static assets](curloid/web) on loopback. The browser reads the private URL fragment and supplies `X-Curloid-Token` to `POST /api`. The server checks the host, origin and token and limits JSON submissions to 8 MiB. This local session token is separate from application variables such as `{token}`.

The GUI dispatcher holds a project lease during network work and response capture. Project identity checks guard against delayed writes to a deleted or replaced project. WebSocket operations check the session's database path. Disconnect before switching projects.
