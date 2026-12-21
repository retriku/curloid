"""Resolve a project or a custom database without creating files."""

import os
import re
from pathlib import Path

from .models import ValidationError

DEFAULT_PROJECT = "curloid_project"


def select_project(project: str | None, db: Path | None) -> tuple[str | None, Path]:
    """Return the canonical project and database path, or None for a custom path."""
    if project is None:
        custom = db or os.getenv("CURLOID_DB")
        if custom:
            return None, Path(custom)
        project = DEFAULT_PROJECT

    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}", project):
        raise ValidationError(
            "Invalid project name. Use 1–64 ASCII letters, digits, underscores or hyphens, "
            + "with no leading hyphen."
        )
    name = project.lower()
    root = Path.home() / ".curloid"
    if name == DEFAULT_PROJECT:
        return name, root / "requests.sqlite3"
    return name, root / "projects" / f"{name}.sqlite3"
