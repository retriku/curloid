# Curloid

Curloid is a Python CLI for previewing and sending HTTP GET requests. Put variables in a URL once, then change their values at the command line. Curloid encodes each value so a slash in a user ID stays inside one path segment and an ampersand in a search term stays inside one query value.

## Quickstart

Use Python 3.11 or newer. Curloid uses only the standard library. Run these commands in a POSIX shell.

```sh
git clone https://github.com/retriku/curloid.git
cd curloid
python3 -m curloid run --help
```

Preview the URL locally. The `--dry-run` flag prevents any network request.

```sh
python3 -m curloid run 'https://example.com/users/{id}?q={term}' \
  --var 'id=a/b' --var 'term=tea & cake' --dry-run
```

```text
https://example.com/users/a%2Fb?q=tea%20%26%20cake
```

## Send a GET request

Try it against a disposable local server. In a separate terminal, serve an empty directory on loopback.

```sh
python3 -m http.server 8000 --bind 127.0.0.1 --directory "$(mktemp -d)"
```

From the Curloid checkout, omit `--dry-run` to send the request. You should see `HTTP 200` and an HTML directory listing. Stop the server with Ctrl+C.

```sh
python3 -m curloid run 'http://127.0.0.1:8000/?q={term}' \
  --var 'term=tea & cake' --timeout 5
```

## URL variables

- Use an absolute HTTP or HTTPS URL. Place `{name}` in a path or query value. Keep the host, scheme and query keys fixed.
- Start names with an ASCII letter or underscore. Subsequent characters may also include digits and hyphens.
- Supply each name once with `--var 'name=value'`, even if it appears more than once. Missing, duplicate and unexpected names produce errors.
- Pass raw values. Existing percent escapes in the template stay intact. Quote the template so your shell preserves braces and ampersands.
- Avoid secrets in URLs. Previews and shell history can reveal them. Embedded credentials are rejected.

## Output and exit codes

Curloid writes the response body to stdout and the HTTP status to stderr, so you can redirect the body to a file. HTTPS certificates are verified. Redirects are returned without following them. The default socket timeout is 10 seconds per blocking operation.

| Exit | Meaning |
| --- | --- |
| 0 | Preview succeeded or HTTP status was below 400 |
| 1 | Connection failed or the server returned HTTP 400 or above. HTTP error bodies are preserved. |
| 2 | Invalid input or command usage |

## Development

Saved requests are [in development](https://github.com/retriku/curloid/issues/4). The `save`, `list` and `delete` commands are placeholders.

Run `python3 -m unittest discover -v` from the repository root. Tests use local servers and require loopback access. See [CONTRIBUTING.md](CONTRIBUTING.md) for module interfaces.
