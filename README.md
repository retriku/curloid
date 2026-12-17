# Curloid

A command-line tool for sending HTTP requests and reusing saved URL templates.

## Preview a request

From the repository root, use Python 3.11 or newer. The preview prints the resolved URL without sending a request.

```sh
python3 -m curloid run 'https://example.com/users/{id}?q={term}' --var id=a/b --var 'term=tea & cake' --dry-run
```

Expected output is `https://example.com/users/a%2Fb?q=tea%20%26%20cake`.

Use placeholders in paths and query values. Names start with an ASCII letter or underscore and may also contain digits and hyphens. Supply each name once, even if it appears several times. Pass raw values so Curloid can encode them. Existing percent escapes in the template stay intact.

The preview and your shell history can show variable values. Avoid secrets in examples. Saved requests are still under development.

## Send a GET request

Remove `--dry-run` to send the request. For example, with a local server listening on port 8000, run the following command.

```sh
python3 -m curloid run 'http://127.0.0.1:8000/?q={term}' --var 'term=tea & cake' --timeout 5
```

Curloid writes the response body to stdout and the HTTP status to stderr. HTTP errors (400 and above) preserve the body and exit with status 1. Connection failures also exit with status 1. Invalid input exits with status 2. Curloid verifies HTTPS certificates and returns redirects without following them. The default socket timeout is 10 seconds per blocking operation.
