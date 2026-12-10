import gzip
import zlib
from types import SimpleNamespace

import httpx
import pytest

from ultron.infra.http_body import BoundedBodyDecoder
from ultron.infra.http_errors import HttpError
from ultron.infra.net import HttpClient


def _client(handler, **options):
    return HttpClient(
        max_requests=10,
        max_requests_per_host=10,
        resolver=lambda *_: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
        **options,
    )


def test_slow_drip_body_stops_at_the_attempt_time_limit():
    now = [0.0]

    def drip():
        for _ in range(1000):
            now[0] += 1.0  # each chunk arrives within the read timeout, but the total keeps growing
            yield b"x"

    with (
        _client(lambda _: httpx.Response(200, content=drip()), clock=lambda: now[0], timeout=2.0) as client,
        pytest.raises(HttpError, match="longer than the request timeout"),
    ):
        client.get_text("https://example.org/jobs")
    assert now[0] < 20


def test_gzip_bomb_is_never_decompressed_past_the_byte_cap():
    bomb = gzip.compress(b"\0" * 5_000_000)
    seen = []

    def handler(request):
        seen.append(request.headers.get("accept-encoding"))
        return httpx.Response(200, content=iter([bomb]), headers={"Content-Encoding": "gzip"})

    real = zlib.decompressobj
    sizes = []

    class Spy:
        def __init__(self, *args):
            self._inner = real(*args)

        def decompress(self, data, max_length=0):
            out = self._inner.decompress(data, max_length)
            sizes.append(len(out))
            return out

        @property
        def unconsumed_tail(self):
            return self._inner.unconsumed_tail

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("ultron.infra.http_body.zlib", SimpleNamespace(decompressobj=Spy, error=zlib.error, MAX_WBITS=zlib.MAX_WBITS))
        with _client(handler) as client:
            assert len(client.request_text("https://example.org/jobs", max_bytes=1000)) == 1000
            with pytest.raises(HttpError, match="byte limit"):
                client.request_text("https://example.org/jobs", max_bytes=1000, require_complete=True)
    assert seen[0] == "gzip, deflate"
    assert max(sizes) <= 1001


@pytest.mark.parametrize("compress", [zlib.compress, lambda data: zlib.compress(data)[2:-4]])
def test_deflate_bodies_with_and_without_zlib_header_decode(compress):
    body = b"hello world " * 100
    with _client(lambda _: httpx.Response(200, content=iter([compress(body)]), headers={"Content-Encoding": "deflate"})) as c:
        assert c.request_text("https://example.org/jobs") == body.decode()


def test_gzip_body_decodes_in_full_under_the_cap():
    with _client(lambda _: httpx.Response(200, content=iter([gzip.compress(b"ok")]), headers={"Content-Encoding": "gzip"})) as c:
        assert c.get_text("https://example.org/jobs")[-1] == "ok"


def test_unsupported_or_corrupt_encodings_are_rejected():
    with pytest.raises(HttpError, match="unsupported"):
        BoundedBodyDecoder("br")
    with pytest.raises(HttpError, match="decompressed"):
        BoundedBodyDecoder("gzip").decode(b"not gzip at all", 100)
    assert BoundedBodyDecoder("identity").decode(b"abcdef", 3) == (b"abc", True)


@pytest.mark.parametrize("encoding,compress", [
    ("gzip, deflate", lambda body: zlib.compress(gzip.compress(body))),
    ("deflate, x-gzip", lambda body: gzip.compress(zlib.compress(body))),
])
def test_stacked_body_decodes_in_reverse_order_from_a_stream(encoding, compress):
    wire = compress(b"hello world")
    chunks = iter((wire[:8], wire[8:]))
    with _client(lambda _: httpx.Response(200, content=chunks, headers={"Content-Encoding": encoding})) as client:
        assert client.request_text("https://example.org/jobs", max_bytes=11, require_complete=True) == "hello world"


def test_stacked_body_bounds_intermediate_output():
    decoder = BoundedBodyDecoder("gzip, deflate")
    with pytest.raises(HttpError, match="intermediate"):
        decoder.decode(zlib.compress(b"x" * 100_000), 10)
    with pytest.raises(HttpError, match="too many"):
        BoundedBodyDecoder("gzip,gzip,gzip,gzip,gzip")
