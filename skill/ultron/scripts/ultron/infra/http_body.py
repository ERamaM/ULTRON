"""Bounded decoding of HTTP response bodies; decompressed output never grows past the caller's byte cap."""

from __future__ import annotations

import zlib

from ultron.infra.http_errors import HttpError

# Encodings the client advertises and decodes itself, so a compressed body cannot expand without limit in memory.
ACCEPT_ENCODING = "gzip, deflate"
_GZIP_WBITS = zlib.MAX_WBITS | 16
_RAW_DEFLATE_WBITS = -zlib.MAX_WBITS
_MAX_ENCODING_LAYERS = 4
# A layer that is itself compressed can be larger than the final body (headers, trailers, framing).
_INTERMEDIATE_OVERHEAD = 64 * 1024


def is_pdf_response(body: bytes, content_type: str) -> bool:
    """Identify a PDF before decoding, including a file served with a generic or incorrect media type."""
    media = content_type.partition(";")[0].strip().casefold()
    return media == "application/pdf" or body[:1024].removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"%PDF-")


def require_text(body: str | bytes, status: int) -> str:
    """Reject binary documents on the text path while preserving HTTP error status for the caller."""
    if isinstance(body, str):
        return body
    if status >= 300:
        return ""
    raise HttpError("PDF response where text was expected", status_code=status)


class _BodyLayer:
    def __init__(self, content_encoding: str) -> None:
        """Prepare a decoder for one ``Content-Encoding`` value; unsupported encodings raise ``HttpError``."""
        encoding = content_encoding.strip().lower()
        if encoding == "x-gzip":
            encoding = "gzip"
        if encoding not in {"", "identity", "gzip", "deflate"}:
            raise HttpError(f"unsupported content encoding: {encoding[:40]}")
        self._encoding = encoding
        self._started = False
        self._inner = None
        if encoding in {"gzip", "deflate"}:
            self._inner = zlib.decompressobj(_GZIP_WBITS if encoding == "gzip" else zlib.MAX_WBITS)

    def decode(self, data: bytes, room: int) -> tuple[bytes, bool]:
        """Return at most ``room`` decoded bytes of ``data`` and whether the chunk held more than that."""
        room = max(room, 0)
        if self._inner is None:
            return data[:room], len(data) > room
        try:
            output = self._inner.decompress(data, room + 1)
        except zlib.error:
            if self._encoding != "deflate" or self._started:
                raise HttpError("response body could not be decompressed") from None
            # "deflate" is often sent as a raw stream without the zlib header.
            self._inner = zlib.decompressobj(_RAW_DEFLATE_WBITS)
            self._started = True
            return self.decode(data, room)
        self._started = True
        return output[:room], len(output) > room or bool(self._inner.unconsumed_tail)


class BoundedBodyDecoder:
    """Decode a response's content encodings in reverse order under bounded output limits."""

    def __init__(self, content_encoding: str) -> None:
        """Initialize the codecs listed in the response's Content-Encoding header."""
        encodings = content_encoding.split(",", _MAX_ENCODING_LAYERS)
        if len(encodings) > _MAX_ENCODING_LAYERS:
            raise HttpError("too many response content encodings")
        self._layers = tuple(_BodyLayer(value) for value in reversed(encodings))

    def decode(self, data: bytes, room: int) -> tuple[bytes, bool]:
        """Return at most room bytes, or raise if a nested stream exceeds its intermediate budget."""
        for layer in self._layers[:-1]:
            data, truncated = layer.decode(data, max(room, 0) + _INTERMEDIATE_OVERHEAD)
            if truncated:
                raise HttpError("response body exceeded the intermediate content encoding byte limit")
        return self._layers[-1].decode(data, room)
