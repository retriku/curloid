"""URL template validation and substitution."""

import re
from collections.abc import Mapping
from urllib.parse import quote, urlsplit

from .models import ValidationError

_NAME = r"[A-Za-z_][A-Za-z_0-9-]*"
_PLACEHOLDER = re.compile(r"\{(" + _NAME + r")\}")


def validate_key(key: str) -> None:
    if not re.fullmatch(_NAME, key):
        raise ValidationError("Invalid variable name")


def validate(template: str) -> None:
    """Raise ValidationError for an invalid HTTP(S) URL template."""
    if re.search(r"[\s\x00-\x1f\x7f\\]", template):
        raise ValidationError("URL contains whitespace, control characters or backslashes")
    if re.search(r"%(?![0-9A-Fa-f]{2})", template):
        raise ValidationError("Invalid percent escape in URL")
    try:
        parts = urlsplit(template)
        # urllib checks port syntax and range only when the property is read.
        _ = parts.port
    except ValueError:
        raise ValidationError("Invalid URL host or port") from None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValidationError("Expected an absolute HTTP or HTTPS URL with a host")
    if parts.username is not None:
        raise ValidationError("Embedded credentials are not allowed")
    if parts.netloc.endswith(":"):
        raise ValidationError("Missing port number")

    forbidden = [parts.netloc, parts.fragment]
    for field in parts.query.split("&"):
        key, _, _ = field.partition("=")
        forbidden.append(key)
    if any("{" in part or "}" in part for part in forbidden):
        raise ValidationError("Placeholders are allowed only in paths and query values")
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

    # Substitute in the original text so escapes and query separators stay intact.
    return _PLACEHOLDER.sub(lambda m: quote(values[m[1]], safe=""), template)
