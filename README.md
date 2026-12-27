# Curloid

Curloid is a local HTTP and WebSocket client. Save a request once, switch between development and production, and reuse a value from one response in another request or a WebSocket message. The CLI and browser interface use the same project database.

- **Get started** with the [browser interface](#browser-interface) or [CLI examples](#cli-examples).
- **Send HTTP requests** with [GET](#send-a-get-request), [POST](#send-a-post-request), [PUT, PATCH or DELETE](#send-put-patch-and-delete-requests).
- **Reuse a login** in an [HTTP header](#send-a-captured-token-in-a-request-header) or a [WebSocket message](#use-an-http-token-in-a-websocket-message).
- **Organize your work** with [projects](#projects), [environments](#use-global-and-environment-defaults) and [Git sharing](#share-a-project-with-git).
- **Explore the code** in the [architecture guide](ARCHITECTURE.md) and [contributor guide](CONTRIBUTING.md).

## Quickstart

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Git. From a POSIX shell, run

```sh
git clone https://github.com/retriku/curloid.git
cd curloid
uv sync --locked
uv run curloid --help
uv run curloid run 'https://example.com/users/{id}' --var 'id=a/b' --dry-run
```

The last command prints `https://example.com/users/a%2Fb` without contacting the server. To open the same project in a browser, run `uv run curloid gui`. Leave the terminal running until you finish.

uv manages Python 3.11 or newer and installs Curloid, WebSockets and Brotli in `.venv`. Run commands from the checkout without activating the environment. The existing `uv run python -m curloid` entry point also works. Project data stays in `~/.curloid`.

## Projects

Put `--project NAME` before the command to select a project for that invocation. Each project has its own SQLite database for saved requests, environments, global and environment variables, captured values and WebSocket messages. The CLI and GUI share data when they use the same project.

```sh
uv run curloid --project billing save users 'https://example.com/users'
uv run curloid --project billing list
uv run curloid --project billing gui
```

### Switch projects in the GUI

Use **Project** in the header to open an existing project. Choose **＋ New project…**, enter a name and click **Create project** to open an empty database. Choose **Refresh projects** to discover projects created in another tab or from the CLI.

Each tab remembers its selection across reloads. Opening the launch URL in a fresh tab starts with the project selected on the command line. Switching clears the editor, response, search and temporary values, and selects **Global** in the destination. Save edits first or cancel the discard prompt to keep working. Wait for running requests to finish and disconnect live WebSockets before switching.

Sessions opened with a custom database file stay on that file. To use the dropdown, start with `uv run curloid --project curloid_project gui` or another project name.

- The default project is `curloid_project`. It uses the existing `~/.curloid/requests.sqlite3`, so no migration is needed.
- Other projects use `~/.curloid/projects/<name>.sqlite3`. Curloid creates the database on first access. Names are case-insensitive and stored in lowercase. Use 1–64 ASCII letters, digits, underscores or hyphens. The first character cannot be a hyphen.
- An explicit `--project` takes precedence over `CURLOID_DB`. Choose either `--db` or `--project` on the command line. With neither flag, `CURLOID_DB` still overrides the default database. The GUI labels file overrides **Custom database**.

### Rename or delete a project

Open the project you want to manage and use the **Project** dropdown. Finish any requests and disconnect live WebSockets first.

- **Rename project…** keeps the saved data, selected environment and current draft. Enter an unused name, then click **Rename project**. Use the new name with `--project` in the CLI.
- **Delete project…** opens a confirmation showing the project name. Choose **Cancel** to keep everything. Choosing **Delete project** permanently removes the database, clears the editor and opens `curloid_project`. Back up the database first if you may need it again.

The default `curloid_project` and custom database files are protected from both actions. Reload any other tabs that were using the old name.

### Share a project with Git

Use one **dedicated, initially empty repository** per project. Create it without a README, license or other files. Give collaborators access through GitHub, GitLab or your Git host. Contributors need permission to push to `main`. Git is optional for local projects.

When joining an existing Curloid repository, the root of `main` must contain `curloid.json`. Curloid also accepts regular, non-executable `.gitignore` and `.gitlab-ci.yml` files at the root. It leaves them out of the local project and preserves them unchanged on push. Other unrelated files still block sync. Review the GitLab pipeline before pushing, since a push can trigger CI.

Install Git 2.29 or newer and configure your Git author name and email globally. Use an SSH key available to your agent with the host already trusted, or an HTTPS credential helper that works without prompting. Never put passwords or access tokens in the URL. You can also use an absolute path to a **trusted** local bare Git repository. Its server hooks may run as your user.

1. In **Project → Git sharing…**, choose **Share this project**, enter the remote and review the outgoing files. Confirm to create the first commit.
2. On another machine create an empty named project. Choose **Git sharing… → Join a shared project**, enter the same URL and review before importing.
3. Set private values on each machine. Save edits locally, then use **Review push** to commit and push. Others can **Review pull** to see changes before applying them. Reopen the dialog or refresh to see status, differences and recent commits.

The CLI works the same way. Each change prints a preview. Review it, then repeat **that command** with the printed `--confirm TOKEN` before proceeding. A changed preview needs a new confirmation.

```sh
uv run curloid --project billing git share git@github.com:team/billing.git -m "Share billing"
# On another machine, using the same repository
uv run curloid --project team git join git@github.com:team/billing.git
uv run curloid --project team git status
uv run curloid --project team git history
uv run curloid --project team git diff
# After saving local changes
uv run curloid --project team git push -m "Update billing requests"
# Back on the first machine
uv run curloid --project billing git pull
```

**Privacy.** Git stores canonical JSON in `curloid.json`, `requests/`, `messages/`, `environments/` and `variables/global.json`. Use Curloid to edit these files. Git includes environment names and [shared initial values](#share-initial-values). SQLite, local overrides and response captures stay on each machine. Placeholders and capture rules travel with templates. Replace hardcoded credentials with variables. Curloid rejects common literal authentication headers and credential query parameters. Review all literals including bodies, messages and commit text for secrets before publishing. Check incoming destinations and headers before running requests that use local credentials. Imports never run requests. An environment with private values cannot be removed by a pull until you move or unset those values.

**Conflicts.** If both sides changed, compare local to remote with `git diff` through Curloid. Choose one entire version. Use `git push --resolve local` to publish local files as a new commit, retaining earlier history. Use `git pull --resolve remote` to replace local edits. Curloid keeps one local conflict backup. Run `uv run curloid --project billing git restore` to preview swapping it with the current saved templates. There is no automatic merge.

**Offline use.** Continue saving locally until you reconnect. Use `git unlink` through Curloid to disconnect even offline. Join again if your saved templates match the remote exactly. Renaming a local project preserves its link. Deleting it also deletes its local backup. Neither action changes the remote. Custom database paths do not support sharing.

## Browser interface

Use **Color theme** at the right of the header to choose **System**, **Light** or **Dark**. System follows your device’s appearance. The choice applies immediately and stays on this computer in `~/.curloid/theme` across projects and restarts.

From the checkout, run

```sh
uv run curloid gui
```

Curloid opens your browser and prints a private loopback URL. Keep the terminal running. Use `gui --no-browser` to open the printed link yourself, or `gui --port 8765` to choose a port. Keep the full URL private because it grants access to the running session. Press **Ctrl+C** in the terminal to stop the server. Closing the tab alone leaves the server running.

1. Choose **Manage variables**. Set a global `baseUrl` or create an environment and set it there. Try `https://example.com` for a preview.
2. Enter `{baseUrl}/users` and click the eye to preview the resolved URL. **Variables** supplies temporary overrides. **Headers** accepts values such as `Bearer {token}` for `Authorization`.
3. Choose **GET**, **POST**, **PUT**, **PATCH** or **DELETE**. For every method except GET, choose JSON, text or no body under **Body**. **Capture** stores a response header or JSONPath such as `$.token` in the active scope on success.
4. Click **Send** (Ctrl/Cmd+Enter) to contact the server. Inspect the status, time, size, body, raw text and response headers. **Save** (Ctrl/Cmd+S) adds an HTTP template to the searchable sidebar. The CLI and GUI share saved data. Reload the page after CLI changes.
5. For [WebSockets](#live-websocket-sessions), select **WS**, enter a URL and add handshake headers. Open **Messages** to link existing messages or create one. Click **Save → Save connection** to keep the setup under **Saved requests**.
6. Reopen the connection, choose the environment and click **Connect**. Select a saved message and click **Send** to resolve its variables. With no message selected, typed text is sent literally. Incoming binary frames appear as base64.

Both interfaces honor `CURLOID_DB` and `--db` (for example, `uv run curloid --db demo.sqlite3 gui`). Stored values and templates are plain text. In **Manage variables**, choose Global or an environment. **Show** reveals one stored value and **Hide** conceals it. **Edit** fills in the current value for that scope. Previews and responses can also expose secrets. Browser submissions are limited to 8 MiB including the JSON envelope. The GUI displays responses as UTF-8 text with replacement for invalid bytes.

## CLI examples

Preview the URL locally. The `--dry-run` flag prevents any network request.

```sh
uv run curloid run 'https://example.com/users/{id}?q={term}' \
  --var 'id=a/b' --var 'term=tea & cake' --dry-run
```

```text
https://example.com/users/a%2Fb?q=tea%20%26%20cake
```

To try a saved request, use a temporary database in a subshell. Your regular saved requests stay untouched. The example uses a placeholder host, so leave `--dry-run` in place until you substitute a real API host.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid save user 'https://api.example.com/users/{id}?lang={lang}'
  uv run curloid run --saved user --var id=42 --var lang=en --dry-run
)
```

The preview prints `https://api.example.com/users/42?lang=en`. Your shell may retain command arguments in its history, including values supplied with `--var`.

## Live WebSocket sessions

Save messages once. Predefined messages can use `{variables}` in plain text and JSON string values. Messages have their own names, separate from saved requests and connections.

```sh
uv run curloid message save subscribe '{"action":"subscribe","channel":"updates"}'
uv run curloid message save unsubscribe '{"action":"unsubscribe","channel":"updates"}'
uv run curloid message list
```

Open your server's URL. For a local demo, start the echo server below in another terminal first.

```sh
uv run curloid ws ws://127.0.0.1:8765
```

Type these lines one at a time in the open session. Each send uses the same connection. Incoming messages appear even while Curloid waits for your next command.

```text
/list
/send subscribe
hello
/send unsubscribe
/quit
```

Use `/help` for commands. Plain lines send one text message each. Incoming text goes to stdout and incoming binary messages appear as `base64:` followed by their encoded data. Status and command feedback go to stderr. Keep stdin open to continue receiving. EOF, Ctrl+C and `/quit` close the session.

To edit a message, repeat `message save` with `--replace`. Remove it with `uv run curloid message delete subscribe`. Curloid reads the latest saved text on each `/send`. Messages persist in plaintext, so avoid storing credentials in them.

### Use an HTTP token in a WebSocket message

Suppose your login returns `{"access_token":"…"}` and your GraphQL server expects a bearer token in `connection_init`. Use the same project and environment for both steps. Match the payload field name and token prefix to your server.

1. Open the HTTP login request. In **Capture**, save JSONPath `$.access_token` as `token`. Send the request and check that it returned 2xx with no capture error. A failed capture leaves the previous token in place.
2. Click **New request**, select **WS** and enter your trusted `wss://` endpoint. Under **Headers**, set `Sec-WebSocket-Protocol` to `graphql-transport-ws`.
3. Choose **Messages → New linked message**, name it `init-auth` and save the JSON below. Save the connection too.
4. Click **Connect**, select **init-auth** and click **Send**. Wait for `connection_ack` before subscribing. The editor and outgoing log show the template. The server receives the resolved message and may echo it back.

```json
{"type":"connection_init","payload":{"Authorization":"Bearer {token}"}}
```

For the CLI, start with an existing `dev` environment and replace both example URLs. Adapt the login method and headers to your API. Check the HTTP status and capture result before opening the socket.

```sh
uv run curloid run https://api.example.org/session --env dev --capture-json 'token=$.access_token' > /dev/null
```

```sh
uv run curloid message save init-auth '{"type":"connection_init","payload":{"Authorization":"Bearer {token}"}}'
uv run curloid save graphql-auth wss://api.example.org/graphql \
  -H 'Sec-WebSocket-Protocol: graphql-transport-ws' --message init-auth
uv run curloid ws --saved graphql-auth --env dev
```

Type `/send init-auth` in the session. Each send reads the latest values. Temporary overrides take priority over environment values, then globals. Missing variables block the send and leave the socket open. Curloid escapes substitutions inside valid JSON string values and leaves keys unchanged. Other messages use plain text substitution.

**When a token changes**, the next predefined message uses the updated value unless a temporary override takes precedence. Reconnect to refresh a handshake header. If your server permits only one `connection_init` per connection, reconnect before sending another one.

Curloid also expands placeholders in existing saved messages. In GraphQL queries, write `subscription { status }` with spaces because `{status}` denotes a variable. Edits to a selected GUI message also use substitution. For literal text, clear the selection before typing or type directly in the CLI.

### Save and reopen a WebSocket connection

Select **WS**, enter a URL and add handshake headers in **Headers**. In **Messages**, select existing messages or choose **New linked message**. Click **Save**, name the connection and choose **Save connection**. It appears under **Saved requests** with a **WS** badge. Open it, select an environment and click **Connect**. Choose a saved message and click **Send**. Opening or connecting never sends a message automatically.

```sh
uv run curloid message save init '{"type":"connection_init"}'
uv run curloid var set wsBase=wss://example.org
uv run curloid save graph -X WS '{wsBase}/graphql' \
  -H 'Sec-WebSocket-Protocol: graphql-transport-ws' \
  -H 'Authorization: Bearer {token}' --message init
uv run curloid ws --saved graph --var token=example --dry-run
```

Set your own endpoint and token before connecting with `uv run curloid ws --saved graph`. Type `/list` to see linked messages and `/send init` to send the latest saved text. Repeat `--message NAME` to link more messages. With no links, the picker and `/list` show all project messages. A literal `ws://` or `wss://` URL implies WS on save. Use `-X WS` for a variable base URL. Use `--replace` to overwrite a template, `list` to find it and `delete NAME` to remove it.

Message edits affect every connection that links to that name. Deleting a message unlinks it everywhere. Deleting a connection keeps the messages. Git sharing includes connection templates and message text. Keep credentials in local variables and use placeholders in headers. Update older clients before sharing saved WebSocket connections.

### Local echo server

From the repository root, run this example and leave it open. It sends a welcome message and echoes each payload. Stop it with Ctrl+C.

```sh
uv run python - <<'PYTHON'
from websockets.sync.server import serve

def echo(connection):
    connection.send("Welcome")
    for message in connection:
        connection.send(message)

with serve(echo, "127.0.0.1", 8765) as server:
    server.serve_forever()
PYTHON
```

In a second terminal, try a saved message in an isolated database. Use sample values only because this server echoes the whole message.

```sh
(
  export CURLOID_DB="$(mktemp -d)/demo.sqlite3"
  uv run curloid message save greet 'Hello, {name}!'
  uv run curloid save echo ws://127.0.0.1:8765 --message greet
  uv run curloid ws --saved echo --var name=Curloid
)
```

After `Welcome`, type `/send greet`. Expect `Hello, Curloid!`. Type `/quit` to close the session.

### Authenticated WebSocket connections

For an existing `dev` environment with a captured `token`, set a WebSocket base URL and use the token in a handshake header. Replace the example host with a trusted endpoint. Use `wss://` for real credentials.

```sh
uv run curloid var set wsBase=wss://example.org --env dev
uv run curloid ws '{wsBase}/events' --env dev -H 'Authorization: Bearer {token}' --dry-run
```

Remove `--dry-run` to connect. URL and header variables use the same precedence as HTTP requests. The preview shows only the URL. Opening and closing the connection use a 10-second timeout by default, configurable with `--timeout`. The open session can stay idle. Connections are direct, verify TLS for `wss://` and reject redirects. Curloid manages `Connection`, `Upgrade` and all `Sec-WebSocket-*` headers except `Sec-WebSocket-Protocol`.

### WebSocket subprotocols and automatic headers

In the GUI select **WS** and open **Headers**. Enter `Sec-WebSocket-Protocol` in the name field and `graphql-transport-ws` in the value field. Click **Connect**. The response bar shows the negotiated protocol or **none**. Expand **Automatic WebSocket headers** to inspect the generated request headers for this connection.

```sh
uv run curloid ws 'wss://example.org/graphql' -H 'Sec-WebSocket-Protocol: graphql-transport-ws'
```

Replace the example URL with your endpoint. Type `/headers` during the CLI session to see the automatic headers and selected protocol on stderr. Custom headers such as Authorization are omitted. Use a single comma-separated header to offer multiple protocols in preference order. Variables work in the header value. For GraphQL, send `{"type":"connection_init"}` after negotiation and wait for `connection_ack` before subscribing.

## Send a GET request

Try it against a disposable local server. In a separate terminal, serve an empty directory on loopback.

```sh
uv run python -m http.server 8000 --bind 127.0.0.1 --directory "$(mktemp -d)"
```

From the Curloid checkout, omit `--dry-run` to send the request. You should see `HTTP 200` and an HTML directory listing. Stop the server with Ctrl+C.

```sh
uv run curloid run 'http://127.0.0.1:8000/?q={term}' \
  --var 'term=tea & cake' --timeout 5
```

## Send a POST request

Use `--json` for JSON, `--data` (or `-d`) for UTF-8 text, or `-X POST` for an empty POST. A body selects POST automatically. Replace the example URL with your API endpoint before sending.

```sh
uv run curloid run 'https://api.example.com/users' --json '{"name":"Ada"}'
uv run curloid run 'https://api.example.com/notes' -d 'Hello from Curloid'
uv run curloid run 'https://api.example.com/refresh' -X POST
```

Save a POST with placeholders and reuse it across environments. This example assumes `baseUrl` is set in `dev` and your server returns a JSON object with an `id` field.

```sh
uv run curloid save createUser '{baseUrl}/users' \
  --json '{"name":"{name}","active":true}' \
  --capture-json 'userId=$.id'
uv run curloid run --saved createUser --env dev --var 'name=Ada' --dry-run
```

The preview validates the body and prints only the URL. Remove `--dry-run` to send the request and capture `userId` in `dev`. Add `-H 'Authorization: Bearer {token}'` to use a captured token.

- `--json` requires valid JSON and sets `Content-Type: application/json`. Place variables inside **string values**. Curloid escapes quotes and line breaks and keeps the result a string. Keys stay literal. Write numbers and booleans directly for native JSON types.
- `--data` substitutes variables directly and defaults to `text/plain; charset=utf-8`. An explicit `-H 'Content-Type: ...'` overrides either default. Curloid does not form-encode text.
- A body supplied to `run --saved` replaces the saved body for that run only. `--method GET` skips the saved body. Combining an explicit GET with a body flag is an error. Existing requests without a method or body use GET.
- Saved body templates persist in plaintext. Keep secrets out of literal bodies and shell history. Curloid sends the request once and does not follow redirects.

## Send PUT, PATCH and DELETE requests

Use the method dropdown beside the URL or pass `-X` (also `--method`) to `run` or `save`. These examples preview the request without contacting a server. Replace the URL and remove `--dry-run` when you intend to send it.

```sh
uv run curloid run -X PUT 'https://api.example.com/users/42' --json '{"name":"Ada","active":true}' --dry-run
uv run curloid save rename 'https://api.example.com/users/{id}' -X PATCH --json '{"name":"{name}"}'
uv run curloid run --saved rename --var id=42 --var name=Grace --dry-run
uv run curloid run -X DELETE 'https://api.example.com/users/42' --dry-run
```

All three methods support headers, variables, response captures and optional text or JSON bodies. Leave DELETE bodyless unless the API requires a payload. Sending HTTP DELETE contacts the server. The trash button and `curloid delete NAME` only remove a saved template locally.

A body override on a saved PUT, PATCH or DELETE keeps its method. Switching to a different method with `-X` skips the old body. Supply a new body explicitly if needed. These overrides leave the saved request unchanged. Upgrade Curloid on each machine before using the new methods in shared projects.

## Save and reuse a request

Save the template once and supply new values each time. Saving validates the template offline. Remove `--dry-run` when you want to send it. This example uses a separate database because it replaces and deletes the sample request.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid save user 'https://example.com/users/{id}?q={term}'
  uv run curloid list
  uv run curloid run --saved user --var id=42 --var 'term=tea & cake' --dry-run
  uv run curloid save user 'https://example.com/users/{id}' --replace
  uv run curloid run --saved user --var id=73 --dry-run
  uv run curloid delete user
)
```

Names must be nonblank and fit on one line. The list is sorted by name. Reusing an existing name requires `--replace`.

Curloid stores names and original templates in the [selected project database](#projects). Literal values in templates and values saved with `var set` persist in plain text. Curloid stores explicitly captured values in plain text. It does not archive response bodies or one-run `--var` arguments. Set `CURLOID_DB` to a separate SQLite file for testing, or pass `--db PATH` before the command to override both the environment and default path.

## Use global and environment defaults

A global default applies to every run that needs that variable. Select an environment with `--env NAME` for one invocation of a saved request or a direct URL. For each placeholder, Curloid checks the following sources in order.

1. An explicit `--var KEY=VALUE` for this run
2. A value saved in the selected environment
3. A global value

Within each scope, local edits and response captures take priority over shared initial values.

An empty value counts as an override. For example, `--var lang=` sends an empty language value. An unknown environment or a missing value stops the request before it reaches the server.

Try this in an isolated database. Each preview uses the same saved URL.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid env create dev
  uv run curloid env create stage
  uv run curloid var set lang=en
  uv run curloid var set lang=fr --env dev
  uv run curloid save search 'https://example.com/search?lang={lang}'
  uv run curloid run --saved search --env stage --dry-run
  uv run curloid run --saved search --env dev --dry-run
  uv run curloid run --saved search --env dev --var lang=de --dry-run
  uv run curloid run --saved search --env dev --dry-run
  uv run curloid var unset lang --env dev
  uv run curloid run --saved search --env dev --dry-run
  uv run curloid env delete dev
)
```

The five previews end in `lang=en`, `lang=fr`, `lang=de`, `lang=fr` and `lang=en`. Removing the scoped value reveals the global default again.

Use `env list` to see environments. Use `var list` for global names or `var list --env dev` for names stored in dev. Listings omit values. Setting a key again updates only that scope. Deleting an environment removes its variables and keeps other environments, globals and saved requests. To remove the global default, use `var unset lang`.

Avoid storing secrets. The database is plaintext and your shell history may retain arguments to both `var set` and `--var`.

### Share initial values

In **Manage variables**, choose **Global** or an environment, switch to **Shared initial values**, enter a name and a safe starting value, then click **Set**. Push through **Git sharing**. Update collaborators’ clients first so they can read the new fields.

For example, with an existing `dev` environment, share a global language, a development URL and an empty token.

```sh
uv run curloid var set lang=en --initial
uv run curloid var set 'baseUrl=http://localhost:8080' --env dev --initial
uv run curloid var set 'token=' --env dev --initial
uv run curloid var list --env dev --initial
```

**Git stores initial values in plain text.** Keep secrets out of them. Existing variables, ordinary `var set` edits and values captured from headers or JSON stay local. A collaborator joining the project gets the empty token. Each person's login updates only their own current token. Pulling a new initial value preserves any local override.

In **Current values**, click **Reset** or run `uv run curloid var unset token --env dev` to use the latest initial value again. To remove only the shared default, use `uv run curloid var unset token --env dev --initial` and push.

## Switch base URLs by environment

Use a single leading variable when the scheme, host, port or path prefix changes together. Save one template and preview it in both environments using an isolated database.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid env create dev
  uv run curloid env create prod
  uv run curloid var set baseUrl=http://localhost:8080 --env dev
  uv run curloid var set baseUrl=https://api.example.com --env prod
  uv run curloid save users '{baseUrl}/users'
  uv run curloid run --saved users --env dev --dry-run
  uv run curloid run --saved users --env prod --dry-run
)
```

The two previews print the following URLs.

```text
http://localhost:8080/users
https://api.example.com/users
```

Any valid variable name works. For example, the following direct preview prints `https://example.org/v1/users/a%2Fb`. Curloid keeps the path prefix and joins the paths with one slash.

```sh
uv run curloid run '{root}/users/{id}' --var root=https://example.org/v1/ --var 'id=a/b' --dry-run
```

Use the base alone (`{root}`) or follow it with a path or query (`{root}?q={term}`). Set the base to an absolute HTTP or HTTPS URL with an optional port and path prefix. Leave credentials, queries, fragments and nested placeholders out of the base value. The usual precedence applies to the base and to every other variable.

## Switch hosts with one saved request

Put `{Host}` in the URL and store a host for each environment. These previews use a disposable database and send no traffic.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid env create dev
  uv run curloid env create prod
  uv run curloid var set Host=example.org
  uv run curloid var set Host=localhost --env dev
  uv run curloid var set Host=api.example.org --env prod
  uv run curloid save user 'https://{Host}:8443/users/{id}'
  uv run curloid run --saved user --var id=42 --dry-run
  uv run curloid run --saved user --var id=42 --env dev --dry-run
  uv run curloid run --saved user --var id=42 --env prod --dry-run
  uv run curloid run --saved user --var id=42 --env prod --var 'Host=[::1]' --dry-run
  uv run curloid run --saved user --var id=42 --env prod --dry-run
)
```

The host changes from `example.org` to `localhost`, then `api.example.org`, then `[::1]`, and back to `api.example.org`. The port stays at 8443. Check the preview before sending a request to a new host.

Use an ASCII DNS name, `localhost`, an IPv4 address or a bracketed IPv6 address for the whole host. A subdomain variable such as `{region}` in `https://{region}.example.org/` takes a single DNS label such as `us-east`. Labels may contain letters, digits and interior hyphens. Variable names are case-sensitive, so `Host` and `host` are distinct.

Host values cannot include a scheme, credentials, port, path, query or fragment. An empty host is invalid even when it overrides a valid default.

## Switch scheme, host and port together

Save one base URL and choose all three parts with `--env`. These commands use a separate database and preview both environments offline.

```sh
(
  export CURLOID_DB="$(mktemp -d)/requests.sqlite3"
  uv run curloid save base '{scheme}://{host}:{port}'
  uv run curloid env create dev
  uv run curloid var set scheme=http --env dev
  uv run curloid var set host=localhost --env dev
  uv run curloid var set port=8080 --env dev
  uv run curloid env create prod
  uv run curloid var set scheme=https --env prod
  uv run curloid var set host=api.example.com --env prod
  uv run curloid var set port= --env prod
  uv run curloid run --saved base --env dev --dry-run
  uv run curloid run --saved base --env prod --dry-run
)
```

The two previews print the following URLs.

```text
http://localhost:8080
https://api.example.com
```

An explicit `port=` removes the colon and port, even when a global port exists. HTTP then uses port 80 and HTTPS uses port 443. A missing port variable with no fallback is an error.

You can also vary just the scheme in `{scheme}://example.org` or just the port in `http://[::1]:{port}/`. Each placeholder must occupy its entire component. Use `http` or `https` for the scheme and ASCII decimal digits from 1 to 65535 for a nonempty port. Remove `--dry-run` to send a request after replacing example hosts with your endpoints.

## URL variables

- Use an absolute URL with `http://` or `https://` for HTTP and `ws://` or `wss://` for WebSockets. Use placeholders for the scheme, host, port, path or query values. Keep query keys and HTTP fragments fixed. WebSocket URLs cannot contain fragments.
- Start names with an ASCII letter or underscore. Subsequent characters may also include digits and hyphens.
- Supply each override once with `--var 'name=value'`, even for repeated placeholders. Duplicate overrides produce errors. HTTP rejects unused overrides. WebSockets allow overrides used only by predefined messages. Unrelated stored values are ignored.
- Pass raw values. Existing percent escapes in the template stay intact. Quote the template so your shell preserves braces and ampersands.
- Avoid secrets in URLs. Previews and shell history can reveal them. Embedded credentials are rejected.

## Update variables from a response

Suppose your development API returns an `X-Request-ID` header and a JSON body like `{"users":[{"id":42}]}`. With `baseUrl` configured in `dev`, save the extraction rules with your request, then reuse the results.

```sh
uv run curloid save lookup '{baseUrl}/users' \
  --capture-header requestId=X-Request-ID \
  --capture-json 'userId=$.users[0].id'

uv run curloid run --saved lookup --env dev
uv run curloid run '{baseUrl}/users/{userId}?ref={requestId}' --env dev --dry-run
```

With a request ID of `abc` and a base URL of `http://localhost:8080`, the preview prints `http://localhost:8080/users/42?ref=abc`. Running `lookup` again refreshes both values. To capture just once, pass the flags to `run` instead.

```sh
uv run curloid run '{baseUrl}/users' --env dev --capture-json 'firstId=$.users[0].id'
```

- Repeat either flag to capture multiple variables. Rules on `run --saved` supplement the saved rules for that run. Each target name must be unique. Using `save --replace` replaces the URL and all rules. Deleting a request removes its rules. Previously captured variables remain until changed or unset.
- Header names are case-insensitive. The first matching header wins, even when empty.
- The supported JSONPath subset includes the root `$`, fields like `$.user.id`, zero-based array indices like `$[0]` and quoted keys like `$["user.id"]`. Quote the assignment in your shell. Wildcards, filters and recursive descent are unsupported. Select one string, number or boolean. Booleans become `true` or `false`.
- After a 2xx response, Curloid creates or updates all targets together in the selected environment, or globally when you omit `--env`. Missing headers or paths, invalid JSON, nulls, objects and arrays cause the capture to fail without changing any target. Dry runs, redirects and HTTP errors leave values unchanged.
- Captures are stored in plaintext. Avoid capturing secrets. The response body still goes to stdout, and previews can expose captured values in URLs.

## Send a captured token in a request header

If `token` is already set in `dev`, use it directly in an outgoing header.

```sh
uv run curloid run '{baseUrl}/users' --env dev -H 'Authorization: Bearer {token}'
```

For a reusable workflow, suppose your development API returns a 2xx response with an `access_token` field from a GET to `/session` without redirecting. Adjust the endpoint and JSONPath to match your API. These commands assume you have already set `baseUrl` in `dev`.

```sh
uv run curloid save session '{baseUrl}/session' --capture-json 'token=$.access_token'
uv run curloid save privateUsers '{baseUrl}/users' \
  --header 'Authorization: Bearer {token}' \
  --header 'Accept: application/json'

uv run curloid run --saved session --env dev > /dev/null &&
  uv run curloid run --saved privateUsers --env dev
```

If the server returns the raw token in a response header, use `--capture-header token=X-Access-Token` in place of `--capture-json`. Run the session request again to refresh the token. A failed capture leaves the previous value in place. A redirect also skips capture but exits with status 0, so `&&` can still send an older token. If the endpoint may redirect, run the commands separately and confirm a 2xx status and a successful exit before sending the second request.

- `--header` and `-H` accept a literal header name and a value with zero or more placeholders. Values are substituted once without URL encoding. A one-run `--var` takes precedence over environment and global values.
- A header on `run --saved` overrides the same saved name for that run, ignoring case. Duplicate names within a single command are rejected. Saving with `--replace` replaces all header templates and capture rules along with the URL.
- Header values must be Latin-1 text without control characters. Curloid manages `Host`, `Content-Length` and `Transfer-Encoding`. A dry run validates headers and prints only the resolved URL.
- Captures and literal saved headers are stored in plaintext. Keep tokens out of URLs and command arguments, use environment-specific values and verify the destination before sending. Use HTTPS for real tokens. Redirecting the session response to `/dev/null` keeps the response body out of the terminal.

## Compressed HTTP responses

With Brotli installed, Curloid sends `Accept-Encoding: gzip, br, deflate` by default. Otherwise it sends `gzip, deflate`. A saved or explicit header overrides the default. For example, use `-H 'Accept-Encoding: identity'` to request an uncompressed response.

Curloid decodes responses such as `Content-Encoding: gzip` before display, CLI output and JSON capture. For compressed responses, the GUI and CLI show the compressed and uncompressed body sizes in bytes, excluding headers and transfer framing. The CLI writes these counts to stderr and keeps stdout for the decoded body. The GUI retains the original response headers. Decoding allows up to five layers and 64 MiB per decoded layer. Invalid or unsupported encodings stop the request without updating captures.

## Output and exit codes

Curloid writes the response body to stdout and the HTTP status to stderr, so you can redirect the body to a file. HTTPS certificates are verified. Redirects are returned without following them. The default socket timeout is 10 seconds per blocking operation.

| Exit | Meaning |
| --- | --- |
| 0 | Storage operation or preview succeeded or HTTP status was below 400 and any applicable captures succeeded |
| 1 | Storage, connection or response capture failed, or the server returned HTTP 400 or above. HTTP error bodies are preserved. |
| 2 | Invalid input or command usage |

## Development

Run `uv run python -m unittest discover -v` from the repository root. Tests use local servers and require loopback access. See the [request and session flows](ARCHITECTURE.md) and [focused test commands](CONTRIBUTING.md).
