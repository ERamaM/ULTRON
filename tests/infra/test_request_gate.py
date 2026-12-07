"""The HTTP client asks its request gate before every attempt it sends: retries and redirect hops included."""

import httpx
import pytest

from ultron.infra.net import HttpClient


class Refused(RuntimeError):
    pass


def _client(handler, gate):
    return HttpClient(
        max_requests=10, max_requests_per_host=10, min_interval_per_host=0, sleep=lambda s: None,
        resolver=lambda *_: ["93.184.216.34"], transport=httpx.MockTransport(handler), request_gate=gate,
    )


def test_every_retry_and_redirect_hop_passes_the_gate():
    gated: list[str] = []
    answers = iter([httpx.Response(503), httpx.Response(302, headers={"Location": "https://example.com/b"}),
                    httpx.Response(200, text="ok")])
    with _client(lambda request: next(answers), gated.append) as client:
        assert client.request_text("https://example.com/a") == "ok"
    assert gated == ["https://example.com/a", "https://example.com/a", "https://example.com/b"]


def test_a_refused_attempt_is_not_sent_nor_retried():
    sent: list[str] = []

    def gate(url: str) -> None:
        raise Refused(url)

    def handler(request):
        sent.append(str(request.url))
        return httpx.Response(200)

    with _client(handler, gate) as client, pytest.raises(Refused):
        client.request_text("https://example.com/a")
    assert sent == [] and client.requests_made == 0


def test_the_gate_sees_the_ascii_host_httpx_contacts():
    gated: list[str] = []
    sent: list[str] = []

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(200, text="ok")

    with _client(handler, gated.append) as client:
        assert client.request_text("https://Remotive．Com/api/remote-jobs") == "ok"
    assert gated == ["https://remotive.com/api/remote-jobs"] and sent == ["remotive.com"]


def test_an_invalid_idna_host_is_rejected_before_the_gate():
    from ultron.infra.urlpolicy import URLRejected

    gated: list[str] = []
    with _client(lambda request: httpx.Response(200), gated.append) as client, pytest.raises(URLRejected):
        client.request_text("https://Ａcme.com/a")
    assert gated == []
