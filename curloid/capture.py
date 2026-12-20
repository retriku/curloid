"""Validate capture specifications and extract response values without persistence."""

import json
import re
from typing import Never, cast

from .models import CurloidError, Response, ValidationError
from .templates import validate_key

_HEADER = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_STEP = re.compile(
    r"""
    \.([A-Za-z_][A-Za-z0-9_]*)
    | \[
        (?:
            (0|[1-9][0-9]*)
            | ("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
        )
      \]
    """,
    re.VERBOSE,
)
_JSON = str | bool | None | list["_JSON"] | dict[str, "_JSON"]


class CaptureError(CurloidError):
    """The response does not provide a requested scalar value."""


def _quoted_key(token: str) -> str:
    if token.startswith("'"):
        # Translate single-quoted keys to JSON strings, preserving escape sequences.
        inner = re.sub(r'\\.|"', lambda m: {
            "\\'": "'", '"': '\\"',
        }.get(m[0], m[0]), token[1:-1])
        token = '"' + inner + '"'
    key = cast(str, json.loads(token))
    # json.loads accepts unpaired surrogate escapes that cannot represent a UTF-8 key.
    _ = key.encode("utf-8")
    return key


def _path(selector: str) -> list[str | int]:
    if not selector.startswith("$"):
        raise ValidationError("JSON path must start with $")
    steps: list[str | int] = []
    pos = 1
    while pos < len(selector):
        match = _STEP.match(selector, pos)
        if not match:
            raise ValidationError("Invalid JSON path")
        try:
            if match[1] is not None:
                steps.append(match[1])
            elif match[2] is not None:
                steps.append(int(match[2]))
            else:
                steps.append(_quoted_key(match[3]))
        except ValueError:
            raise ValidationError("Invalid JSON path") from None
        pos = match.end()
    return steps


def validate_captures(headers: list[str], paths: list[str]) -> None:
    seen: set[str] = set()
    for specs, is_header in ((headers, True), (paths, False)):
        for spec in specs:
            key, sep, selector = spec.partition("=")
            if not sep or not selector:
                raise ValidationError("Expected KEY=SELECTOR for capture")
            validate_key(key)
            if key in seen:
                raise ValidationError("Duplicate capture variable")
            seen.add(key)
            if is_header:
                if not _HEADER.fullmatch(selector):
                    raise ValidationError("Invalid response header name")
            else:
                _ = _path(selector)


def _reject_constant(_: str) -> Never:
    raise ValueError("Invalid JSON constant")


def _scalar(value: _JSON, selector: str) -> str:
    for step in _path(selector):
        if isinstance(step, str) and isinstance(value, dict) and step in value:
            value = value[step]
        elif isinstance(step, int) and isinstance(value, list) and step < len(value):
            value = value[step]
        else:
            raise CaptureError("Requested JSON path was not found")
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        try:
            _ = value.encode("utf-8")
        except UnicodeError:
            raise CaptureError("Invalid JSON string") from None
        return value
    raise CaptureError("JSON capture requires a string, number or boolean")


def extract(response: Response, headers: list[str], paths: list[str]) -> dict[str, str]:
    """Return all requested values or fail without exposing partial results."""
    validate_captures(headers, paths)
    result: dict[str, str] = {}
    if headers:
        first: dict[str, str] = {}
        for name, value in response.headers:
            _ = first.setdefault(name.lower(), value)
        for spec in headers:
            key, _, name = spec.partition("=")
            if name.lower() not in first:
                raise CaptureError("Requested response header was not found")
            result[key] = first[name.lower()]
    if paths:
        try:
            # Keep numeric tokens as text to preserve precision and exponent spelling.
            body = cast(_JSON, json.loads(
                response.body_bytes, parse_int=str, parse_float=str, parse_constant=_reject_constant
            ))
        except (ValueError, RecursionError):
            raise CaptureError("Response body is not valid JSON") from None
        for spec in paths:
            key, _, selector = spec.partition("=")
            result[key] = _scalar(body, selector)
    return result
