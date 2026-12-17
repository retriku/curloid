"""URL template validation and substitution."""

from collections.abc import Mapping


def validate(template: str) -> None:
    """Raise ValidationError for an invalid HTTP(S) URL template."""
    raise NotImplementedError


def resolve(template: str, values: Mapping[str, str]) -> str:
    """Validate the template and substitute encoded path and query values."""
    raise NotImplementedError
