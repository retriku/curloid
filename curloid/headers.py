"""Parse request header templates separately from URL encoding."""

import re

from .models import ValidationError

_FIELD_NAME = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z_0-9-]*)\}")
_RESERVED = {"host", "content-length", "transfer-encoding"}


def _check_name(name: str, seen: set[str]) -> None:
    if not _FIELD_NAME.fullmatch(name):
        raise ValidationError("Invalid request header name")
    normalized = name.lower()
    if normalized in _RESERVED:
        raise ValidationError("Cannot override Host, Content-Length or Transfer-Encoding")
    if normalized in seen:
        raise ValidationError("Duplicate request header name")
    seen.add(normalized)


def _check_value(value: str) -> None:
    # http.client sends strings as Latin-1. Reject controls before opening a socket.
    if re.search(r"[^\x20-\x7e\xa0-\xff]", value):
        raise ValidationError("Request header values require Latin-1 text without controls")


def validate_resolved_headers(headers: dict[str, str]) -> None:
    """Check outgoing fields, treating any substituted braces as literal data."""
    seen: set[str] = set()
    for name, value in headers.items():
        _check_name(name, seen)
        _check_value(value)


def parse_headers(specs: list[str]) -> dict[str, str]:
    """Parse one source of Name: value assignments, retaining name spelling."""
    headers: dict[str, str] = {}
    seen: set[str] = set()
    for spec in specs:
        name, sep, value = spec.partition(":")
        if not sep:
            raise ValidationError("Expected a request header in Name: value format")
        _check_name(name, seen)
        headers[name] = value.lstrip(" ")
    _ = header_keys(headers)
    return headers


def header_keys(headers: dict[str, str]) -> set[str]:
    """Validate all templates, including ones loaded from saved requests."""
    validate_resolved_headers(headers)
    keys: set[str] = set()
    for template in headers.values():
        if re.search(r"[{}]", _PLACEHOLDER.sub("", template)):
            raise ValidationError("Invalid request header placeholder")
        keys.update(_PLACEHOLDER.findall(template))
    return keys


def resolve_headers(headers: dict[str, str], values: dict[str, str]) -> dict[str, str]:
    """Expand once. Values used only by the URL may be present too."""
    missing = header_keys(headers) - values.keys()
    if missing:
        raise ValidationError("Missing variables: " + ", ".join(sorted(missing)))
    result = {
        name: _PLACEHOLDER.sub(lambda match: values[match[1]], template)
        for name, template in headers.items()
    }
    validate_resolved_headers(result)
    return result
