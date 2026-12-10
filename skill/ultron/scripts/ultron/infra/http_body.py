"""Bounded HTTP response-body decoding: decompressed output never grows past the caller's byte cap."""

from __future__ import annotations

import zlib

from ultron.infra.http_errors import HttpError

# Encodings the client advertises and decodes itself, so a compressed body cannot expand without limit in memory.
ACCEPT_ENCODING = "gzip, deflate"
_GZIP_WBITS = zlib.MAX_WBITS | 16
_RAW_DEFLATE_WBITS = -zlib.MAX_WBITS


class BoundedBodyDecoder:
    """Decode raw (still content-encoded) body chunks without producing more bytes than the caller can keep."""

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
