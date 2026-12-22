"""Static override checks for tests without a runtime dependency on Python 3.11."""

from typing import TypeVar

_T = TypeVar("_T")


def override(method: _T, /) -> _T:
    return method
