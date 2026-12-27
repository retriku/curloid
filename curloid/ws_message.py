"""Render predefined WebSocket messages without modifying the saved template."""

from .body import body_keys, resolve_body
from .models import ValidationError
from .requests import parse_overrides
from .store import Store


def render_message(template: str, store: Store, env: str | None, overrides: list[str]) -> str:
    """Resolve the latest captured values at send time, with session overrides first."""
    values = parse_overrides(overrides)
    # Messages have no stored content type. Use JSON string escaping for valid
    # JSON and leave ordinary text (including structural braces) as text.
    try:
        keys = body_keys(template, is_json=True)
        is_json = True
    except ValidationError:
        keys = body_keys(template, is_json=False)
        is_json = False
    if not keys:
        return template
    if keys - values.keys():
        values = store.defaults(env) | values
    return resolve_body(template, values, is_json=is_json).decode("utf-8")
