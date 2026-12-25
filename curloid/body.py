"""Validate HTTP body templates and render UTF-8 request bodies."""

import json
import re
from collections.abc import Iterator
from typing import Never, cast

from .models import ValidationError

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z_0-9-]*)\}")
# Only used on validated JSON. A string followed by a colon is an object key.
_JSON_STRING = re.compile(r'"(?:[^"\\]|\\.)*"(?P<key>\s*:)?')


def _invalid_constant(_: str) -> Never:
    raise ValidationError("Non-finite numbers are not valid JSON")


def _utf8(text: str) -> bytes:
    try:
        return text.encode("utf-8")
    except UnicodeError:
        raise ValidationError("Request body must be valid UTF-8") from None


def _strings(template: str, is_json: bool) -> Iterator[tuple[int, int, str]]:
    """Yield the original span and decoded text of each substitutable value."""
    _ = _utf8(template)
    if not is_json:
        yield 0, len(template), template
        return
    try:
        # Validate structure without converting large numbers to machine types.
        _ = cast(object, json.loads(
            template, parse_int=str, parse_float=str, parse_constant=_invalid_constant
        ))
    except (ValueError, RecursionError):
        raise ValidationError("Invalid JSON request body") from None

    for match in _JSON_STRING.finditer(template):
        token = match[0] if match["key"] is None else match[0][:-1]
        text = cast(str, json.loads(token))
        _ = _utf8(text)  # Reject unpaired Unicode escapes, including in keys.
        if match["key"] is None:
            yield match.start(), match.end(), text


def body_keys(template: str, *, is_json: bool) -> set[str]:
    """Collect body variables during preflight, before saving or sending."""
    keys: set[str] = set()
    for _, _, text in _strings(template, is_json):
        keys.update(_PLACEHOLDER.findall(text))
    return keys


def resolve_body(template: str, values: dict[str, str], *, is_json: bool) -> bytes:
    """Expand once, ignoring variables reserved for URL or header templates."""
    parts: list[str] = []
    missing: set[str] = set()
    pos = 0
    for start, end, text in _strings(template, is_json):
        names = set(_PLACEHOLDER.findall(text))
        missing.update(names - values.keys())
        if not names or missing:
            continue
        # Only rewrite affected tokens. Keep numeric spelling, keys and whitespace.
        parts.append(template[pos:start])
        expanded = _PLACEHOLDER.sub(lambda m: values[m[1]], text)
        parts.append(json.dumps(expanded, ensure_ascii=False) if is_json else expanded)
        pos = end
    if missing:
        raise ValidationError("Missing variables: " + ", ".join(sorted(missing)))
    parts.append(template[pos:])
    return _utf8("".join(parts))
