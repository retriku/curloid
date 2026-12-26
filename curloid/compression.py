"""HTTP content negotiation and bounded response decoding."""

import gzip
import zlib
from importlib import import_module
from io import BytesIO
from typing import Protocol, cast

from .models import Response, TransportError


class _Decoder(Protocol):
    def process(self, data: bytes, *, output_buffer_limit: int) -> bytes: ...
    def is_finished(self) -> bool: ...


class _Brotli(Protocol):
    Decompressor: type[_Decoder]
    error: type[Exception]


def _load_brotli() -> _Brotli | None:
    try:
        binding = import_module("brotli")
        module = cast(_Brotli, cast(object, binding))
    except ImportError:
        return None
    # Older bindings do not support bounded output.
    return module if hasattr(module.Decompressor, "can_accept_more_data") else None


_brotli = _load_brotli()
_LIMIT = 64 * 1024 * 1024


def accept_encoding() -> str:
    return "gzip, br, deflate" if _brotli else "gzip, deflate"


def _inflate(data: bytes, bits: int) -> bytes:
    decoder = zlib.decompressobj(bits)
    result = decoder.decompress(data, _LIMIT + 1)
    if len(result) <= _LIMIT and (not decoder.eof or decoder.unused_data):
        raise TransportError("Invalid deflate response")
    return result


def _decode(data: bytes, coding: str) -> bytes:
    if coding in ("gzip", "x-gzip"):
        with gzip.GzipFile(fileobj=BytesIO(data), mode="rb") as stream:
            return stream.read(_LIMIT + 1)
    if coding == "deflate":
        try:
            return _inflate(data, zlib.MAX_WBITS)
        except zlib.error:
            # Some servers omit the zlib wrapper.
            return _inflate(data, -zlib.MAX_WBITS)
    if coding == "br":
        if _brotli is None:
            raise TransportError("Brotli response requires Brotli. Run uv sync --locked and use uv run curloid")
        try:
            decoder = _brotli.Decompressor()
            result = decoder.process(data, output_buffer_limit=_LIMIT + 1)
            if len(result) <= _LIMIT and not decoder.is_finished():
                raise TransportError("Incomplete Brotli response")
            return result
        except _brotli.error:
            raise TransportError("Invalid Brotli response") from None
    raise TransportError("Unsupported response Content-Encoding")


def decode_response(status: int, data: bytes, headers: tuple[tuple[str, str], ...]) -> Response:
    """Measure the encoded payload before decoding, independent of Content-Length."""
    if not data:
        return Response(status, data, headers)
    codings = [
        item.strip().lower()
        for name, value in headers if name.lower() == "content-encoding"
        for item in value.split(",") if item.strip().lower() not in ("", "identity")
    ]
    compressed_size = len(data) if codings else None
    if len(codings) > 5:
        raise TransportError("Too many response Content-Encoding layers")
    for coding in reversed(codings):
        try:
            data = _decode(data, coding)
        except (OSError, EOFError, zlib.error):
            raise TransportError(f"Invalid {coding} response") from None
        if len(data) > _LIMIT:
            raise TransportError("Decoded response exceeds 64 MiB")
    return Response(status, data, headers, compressed_size)
