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


def validate(template: str) -> None:
    """Raise ValidationError for an invalid HTTP(S) URL template."""
    if re.search(r"[\s\x00-\x1f\x7f\\]", template):
        raise ValidationError("URL contains whitespace, control characters or backslashes")
    if re.search(r"%(?![0-9A-Fa-f]{2})", template):
        raise ValidationError("Invalid percent escape in URL")
    try:
        parts = urlsplit(template)
        # urllib checks port syntax and range only when the property is read.
        port = parts.port
    except ValueError:
        raise ValidationError("Invalid URL host or port") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError("Expected an absolute HTTP or HTTPS URL with a host")
    if parts.username is not None:
        raise ValidationError("Embedded credentials are not allowed")
    if parts.netloc.endswith(":"):
        raise ValidationError("Missing port number")

    # netloc preserves variable case, whereas hostname lowercases it.
    host = parts.netloc.rsplit(":", 1)[0] if port is not None else parts.netloc
    _validate_literal_host(_PLACEHOLDER.sub("x", host))

    forbidden = [parts.fragment]
    for field in parts.query.split("&"):
        key, _, _ = field.partition("=")
        forbidden.append(key)
    if any("{" in part or "}" in part for part in forbidden):
        raise ValidationError("Placeholders are allowed only in hosts, paths and query values")
    if re.search(r"[{}]", _PLACEHOLDER.sub("", template)):
        raise ValidationError("Invalid braces or placeholder name in URL")


def placeholders(template: str) -> set[str]:
    """Return the names required by a valid template."""
    validate(template)
    return set(_PLACEHOLDER.findall(template))


def resolve(template: str, values: Mapping[str, str]) -> str:
    """Validate the template and substitute encoded path and query values."""
    required = placeholders(template)
    missing = required - values.keys()
    unexpected = values.keys() - required
    errors: list[str] = []
    if missing:
        errors.append("Missing variables: " + ", ".join(sorted(missing)))
    if unexpected:
        errors.append("Unexpected variables: " + ", ".join(sorted(unexpected)))
    if errors:
        raise ValidationError("; ".join(errors))

    # Preserve the original scheme, port spelling, percent escapes and separators.
    authority = urlsplit(template).netloc
    prefix, _, rest = template.partition("://")
    suffix = rest[len(authority):]
    if "{" in authority:
        host, colon, port = authority.partition(":")
        authority = _resolve_host(host, values) + colon + port
    encoded = _PLACEHOLDER.sub(lambda m: quote(values[m[1]], safe=""), suffix)
    return prefix + "://" + authority + encoded
