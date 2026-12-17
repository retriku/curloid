"""Local persistence for named request templates."""

from pathlib import Path


class Store:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def save(self, name: str, template: str, replace: bool = False) -> None:
        """Save the original template, overwriting only with explicit consent."""
        raise NotImplementedError

    def load(self, name: str) -> str:
        """Return the original template for a known name."""
        raise NotImplementedError

    def names(self) -> list[str]:
        """Return saved names in sorted order."""
        raise NotImplementedError

    def delete(self, name: str) -> None:
        """Remove an existing named template."""
        raise NotImplementedError
