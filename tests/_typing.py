"""Compatibility for test classes overriding standard library methods."""

try:
    from typing import override as override
except ImportError:
    from typing import TypeVar

    _T = TypeVar("_T")

    def override(method: _T, /) -> _T:
        return method
