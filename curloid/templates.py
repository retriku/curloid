"""URL template validation and substitution."""

import re
from collections.abc import Mapping
from ipaddress import IPv4Address, IPv6Address
from urllib.parse import quote, urlsplit

from .models import ValidationError

_NAME = r"[A-Za-z_][A-Za-z_0-9-]*"
_PLACEHOLDER = re.compile(r"\{(" + _NAME + r")\}")


def validate_key(key: str) -> None:
    if not re.fullmatch(_NAME, key):
        raise ValidationError("Invalid variable name")


_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def _validate_host(host: str) -> None:
    """Check the host before inserting it, without parsing it as a new authority."""
    try:
        if host.startswith("[") and host.endswith("]") and "%" not in host:
            _ = IPv6Address(host[1:-1])
            return
        if re.fullmatch(r"[0-9.]+", host):
            _ = IPv4Address(host)
            return
    except ValueError:
        raise ValidationError("Invalid IP address in host") from None
    if len(host) > 253 or not all(_LABEL.fullmatch(label) for label in host.split(".")):
        raise ValidationError("Invalid hostname")


def _validate_literal_host(host: str) -> None:
    """Check DNS labels in ASCII form while retaining the original URL text."""
    if host.startswith("["):
        _validate_host(host)
        return
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except UnicodeError:
        raise ValidationError("Invalid hostname") from None
    _validate_host(ascii_host.removesuffix("."))


def _resolve_host(host: str, values: Mapping[str, str]) -> str:
    whole = _PLACEHOLDER.fullmatch(host)
    if whole:
        resolved = values[whole[1]]
        _validate_host(resolved)
    else:
        def label(match: re.Match[str]) -> str:
            value = values[match[1]]
            if not _LABEL.fullmatch(value):
                raise ValidationError("Expected a single DNS label for a subdomain")
            return value

        resolved = _PLACEHOLDER.sub(label, host)
        _validate_literal_host(resolved)
    return resolved


def _validate_scheme(scheme: str, websocket: bool) -> None:
    allowed = ("ws", "wss") if websocket else ("http", "https")
    if not scheme.isascii() or scheme.lower() not in allowed:
        raise ValidationError(f"Expected {allowed[0]} or {allowed[1]} as the URL scheme")


def _validate_port(port: str) -> None:
    try:
        if port.isascii() and port.isdecimal() and 1 <= int(port) <= 65535:
            return
    except ValueError:
        # Python limits conversion of very long decimal strings.
        pass
    raise ValidationError("Expected a decimal port from 1 to 65535")


def _parse(template: str, websocket: bool) -> tuple[str, str, str, str]:
    """Return original scheme, host, port and suffix, preserving placeholder case."""
    if re.search(r"[\s\x00-\x1f\x7f\\]", template):
        raise ValidationError("URL contains whitespace, control characters or backslashes")
    if re.search(r"%(?![0-9A-Fa-f]{2})", template):
        raise ValidationError("Invalid percent escape in URL")
    if websocket and "#" in template:
        raise ValidationError("WebSocket URLs cannot contain fragments")
    scheme, separator, rest = template.partition("://")
    if not separator:
        raise ValidationError("Expected an absolute URL with a host")
    if not _PLACEHOLDER.fullmatch(scheme):
        _validate_scheme(scheme, websocket)
    try:
        # urlsplit requires a literal scheme. Avoid its numeric-only port accessor.
        parts = urlsplit("http://" + rest)
    except ValueError:
        raise ValidationError("Invalid URL host or port") from None
    if not parts.hostname:
        raise ValidationError("Expected an absolute URL with a host")
    if parts.username is not None:
        raise ValidationError("Embedded credentials are not allowed")

    host = parts.netloc
    port = ""
    if ":" in host and not host.endswith("]"):
        host, port = host.rsplit(":", 1)
        if not _PLACEHOLDER.fullmatch(port):
            _validate_port(port)
    _validate_literal_host(_PLACEHOLDER.sub("x", host))

    forbidden = [parts.fragment]
    for field in parts.query.split("&"):
        key, _, _ = field.partition("=")
        forbidden.append(key)
    if any("{" in part or "}" in part for part in forbidden):
        raise ValidationError("Placeholders are not allowed in query keys or fragments")
    if re.search(r"[{}]", _PLACEHOLDER.sub("", template)):
        raise ValidationError("Invalid braces or placeholder name in URL")
    return scheme, host, port, rest[len(parts.netloc):]


def _expand_base(template: str, websocket: bool, values: Mapping[str, str] | None = None) -> str:
    """Expand only a complete leading base, leaving scheme placeholders alone."""
    match = _PLACEHOLDER.match(template)
    if not match:
        return template
    suffix = template[match.end():]
    if suffix and not suffix.startswith(("/", "?")):
        return template

    if values is None:
        # Validate suffix syntax offline before a saved template has any values.
        return ("wss" if websocket else "https") + "://example.invalid" + suffix

    base = values[match[1]]
    if any(char in base for char in "?#{}"):
        raise ValidationError("Base URL cannot contain a query, fragment or placeholders")
    _ = _parse(base, websocket)
    if suffix.startswith("/"):
        return base.rstrip("/") + "/" + suffix.lstrip("/")
    return base + suffix


def validate(template: str, *, websocket: bool = False) -> None:
    """Check all URL components without requiring variable values."""
    _ = _parse(_expand_base(template, websocket), websocket)


def placeholders(template: str, *, websocket: bool = False) -> set[str]:
    """Return the names required by a valid template."""
    validate(template, websocket=websocket)
    return set(_PLACEHOLDER.findall(template))


def resolve(template: str, values: Mapping[str, str], *, websocket: bool = False) -> str:
    """Validate the template and substitute encoded path and query values."""
    required = placeholders(template, websocket=websocket)
    missing = required - values.keys()
    unexpected = values.keys() - required
    errors: list[str] = []
    if missing:
        errors.append("Missing variables: " + ", ".join(sorted(missing)))
    if unexpected:
        errors.append("Unexpected variables: " + ", ".join(sorted(unexpected)))
    if errors:
        raise ValidationError("; ".join(errors))

    scheme, host, port, suffix = _parse(_expand_base(template, websocket, values), websocket)
    if match := _PLACEHOLDER.fullmatch(scheme):
        scheme = values[match[1]]
        _validate_scheme(scheme, websocket)
    if "{" in host:
        host = _resolve_host(host, values)
    if match := _PLACEHOLDER.fullmatch(port):
        port = values[match[1]]
        if port:
            _validate_port(port)

    authority = host + (":" + port if port else "")
    encoded = _PLACEHOLDER.sub(lambda m: quote(values[m[1]], safe=""), suffix)
    return scheme + "://" + authority + encoded
