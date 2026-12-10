from __future__ import annotations

import httpx
import pytest

from ultron.infra import net, urlpolicy
from ultron.infra.http_errors import HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HostGate, HttpClient, URLRejected
from ultron.infra.vendor_budget import VendorBudget


def public_resolver(hostname: str, port: int) -> list[str]:
    return ["93.184.216.34"]


def make_client(handler, **kwargs) -> HttpClient:
    options = {
        "max_requests": 50,
        "max_requests_per_host": 50,
        "min_interval_per_host": 0.0,
        "transport": httpx.MockTransport(handler),
        "resolver": public_resolver,
        "sleep": lambda seconds: None,
    }
    options.update(kwargs)
    return HttpClient(**options)


class FakeClock:
    """Monotonic clock that only advances when the client sleeps, so tests never wait."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def sleep(self, record: list[float]):
        def _sleep(seconds: float) -> None:
            record.append(seconds)
            self.now += seconds

        return _sleep


def test_urlrejected_is_policy_class():
    assert net.URLRejected is urlpolicy.URLRejected


def test_rate_limit_strike_survives_stream_timeout():
    sent = []

    class Interrupted(httpx.SyncByteStream):
        def __iter__(self):
            raise httpx.ReadTimeout("synthetic body interruption")

    def handler(request):
        sent.append(request.url.host)
        return httpx.Response(429, stream=Interrupted())

    with make_client(handler, block_threshold=1) as client:
        with pytest.raises(net.HostBlocked):
            client.get_text("https://example.org/jobs")
        assert client.block_streak("example.org") == 1
        assert client.host_delay("example.org") == 5.0
    assert sent == ["example.org"]


def test_rejects_private_ip():
    client = make_client(lambda r: httpx.Response(200, text="x"), resolver=lambda h, p: ["10.0.0.5"])
    with pytest.raises(URLRejected):
        client.get_text("https://x.test/")
    assert client.requests_made == 0


def test_rejects_redirect_to_localhost():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "http://127.0.0.1/"})

    client = make_client(handler)
    with pytest.raises(URLRejected):
        client.get_text("https://x.test/")


def test_follows_public_redirect_and_reports_final_url():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(301, headers={"Location": "/b"})
        return httpx.Response(200, text="ok")

    status, final_url, text = make_client(handler).get_text("https://x.test/a")
    assert (status, final_url, text) == (200, "https://x.test/b", "ok")


def test_too_many_redirects():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/loop"})

    with pytest.raises(HttpError):
        make_client(handler).get_text("https://x.test/loop")


def test_retries_429_then_succeeds():
    calls = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429) if len(calls) < 3 else httpx.Response(200, text="done")

    clock = FakeClock()
    client = make_client(handler, sleep=clock.sleep(waits), clock=clock)
    status, _, text = client.get_text("https://x.test/")
    assert (status, text) == (200, "done")
    assert client.requests_made == 3
    # Retry backoff (0.5, 1.0) plus the adaptive host delay a 429 sets (5s, then 10s) before the next attempt.
    assert waits == [0.5, 4.5, 1.0, 9.0]


def test_retry_after_respected_when_small():
    calls = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "3"})
        return httpx.Response(200, text="ok")

    make_client(handler, sleep=waits.append).get_text("https://x.test/")
    assert waits == [3.0]


def test_budget_exceeded():
    client = make_client(lambda r: httpx.Response(200, text="x"), max_requests=2)
    client.get_text("https://x.test/1")
    client.get_text("https://x.test/2")
    with pytest.raises(RequestBudgetExceeded):
        client.get_text("https://x.test/3")


def test_per_host_budget_exceeded():
    client = make_client(lambda r: httpx.Response(200, text="x"), max_requests_per_host=1)
    client.get_text("https://a.test/")
    client.get_text("https://b.test/")
    with pytest.raises(RequestBudgetExceeded):
        client.get_text("https://a.test/again")


def test_truncates_at_max_bytes():
    client = make_client(lambda r: httpx.Response(200, content=b"a" * 10_000), max_bytes=1000)
    _, _, text = client.get_text("https://x.test/")
    assert len(text) <= 1000


def test_404_raises_http_error_with_status():
    client = make_client(lambda r: httpx.Response(404, text="nope"))
    with pytest.raises(HttpError) as info:
        client.request_text("https://x.test/")
    assert info.value.status_code == 404


def test_request_json_get_and_post():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["body"] = request.content
        seen["ua"] = request.headers["user-agent"]
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    assert client.request_json("https://x.test/api", timeout=5) == {"ok": True}
    assert seen["method"] == "GET"
    from ultron import __version__

    assert seen["ua"] == f"ULTRON/{__version__}"  # R4: from the package version, no placeholder URL
    assert client.request_json("https://x.test/api", method="POST", timeout=5, json_body={"q": 1}) == {"ok": True}
    assert seen["method"] == "POST"
    assert b'"q"' in seen["body"]


def test_request_json_invalid_json_raises_http_error():
    client = make_client(lambda r: httpx.Response(200, text="<html>"))
    with pytest.raises(HttpError):
        client.request_json("https://x.test/")


def test_min_interval_per_host_waits():
    waits: list[float] = []
    now = [100.0]
    client = make_client(
        lambda r: httpx.Response(200, text="x"),
        min_interval_per_host=0.5,
        sleep=waits.append,
        clock=lambda: now[0],
    )
    client.get_text("https://x.test/1")
    client.get_text("https://x.test/2")
    assert waits == [0.5]


def test_required_host_interval_raises_the_default_for_one_exact_host():
    waits: list[float] = []
    clock = FakeClock()
    with make_client(
        lambda _: httpx.Response(200, text="ok"),
        min_interval_per_host=0.5,
        sleep=clock.sleep(waits),
        clock=clock,
    ) as client:
        client.request_text("https://x.test/robots.txt")
        client.require_host_interval("X.TEST.", 2.0)
        client.require_host_interval("x.test", 1.0)

        assert client.request_text("https://x.test/sitemap.xml") == "ok"
        assert client.host_delay("x.test") == 2.0
        assert client.host_delay("sub.x.test") == 0.5
        assert waits == [2.0]


@pytest.mark.parametrize("interval", [-1.0, float("inf"), float("nan")])
def test_required_host_interval_rejects_invalid_values(interval):
    with make_client(lambda _: httpx.Response(200)) as client, pytest.raises(ValueError, match="host interval"):
        client.require_host_interval("x.test", interval)


def test_gated_clients_share_the_exact_host_floor_and_actual_send_time():
    clock = FakeClock()
    waits: list[float] = []
    sends: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sends.append((request.url.host, clock()))
        return httpx.Response(200, text="ok")

    shared = {
        "gate": HostGate(), "vendor_budget": VendorBudget(max_requests=10),
        "clock": clock, "sleep": clock.sleep(waits),
    }
    with (
        make_client(handler, min_interval_per_vendor=10.0, **shared) as first,
        make_client(handler, **shared) as second,
    ):
        first.register_scoped_vendor("first.test", "custom")
        first.register_scoped_vendor("second.test", "custom")
        first.request_text("https://first.test/robots.txt", exact_host="first.test")
        first.require_host_interval("first.test", 5.0)
        second.require_host_interval("FIRST.TEST.", 1.0)
        first.request_text("https://second.test/robots.txt", exact_host="second.test")
        first.request_text("https://first.test/sitemap.xml", exact_host="first.test")

        assert second.host_delay("first.test") == 5.0
        assert second.host_delay("sub.first.test") == 0.0
        assert second.requires_scoped_host("FIRST.TEST.")
        assert second.request_text("https://first.test/job", exact_host="first.test") == "ok"

    assert sends == [("first.test", 100.0), ("second.test", 110.0), ("first.test", 120.0), ("first.test", 125.0)]


def test_scoped_vendor_registration_charges_vendor_and_host_budgets_across_clients():
    budget = VendorBudget(max_requests=1, max_requests_per_host=3)
    shared = {"gate": HostGate(), "vendor_budget": budget}

    with (
        make_client(lambda _: httpx.Response(200, text="ok"), **shared) as first,
        make_client(lambda _: pytest.fail("exhausted vendor reached the transport"), **shared) as second,
    ):
        first.register_scoped_vendor("FIRST.test.", "custom")
        first.register_scoped_vendor("second.test", "custom")
        assert second.vendor_for("first.test") == "custom"
        assert second.vendor_for("sub.first.test") is None
        with pytest.raises(URLRejected, match="scoped_host_required"):
            second.get_text("https://first.test/job")
        assert first.request_text("https://first.test/robots.txt", exact_host="first.test") == "ok"
        with pytest.raises(RequestBudgetExceeded) as error:
            second.request_text("https://second.test/robots.txt", exact_host="second.test")
        assert (error.value.scope, error.value.vendor) == ("vendor", "custom")
        assert first.requests_by_vendor() == {"custom": 1}
        assert budget.host_requests == {"first.test": 1}


def test_scoped_vendor_breaker_blocks_another_registered_host():
    budget = VendorBudget(max_requests=10, block_threshold=1)
    shared = {"gate": HostGate(), "vendor_budget": budget}

    with (
        make_client(lambda _: httpx.Response(429), **shared) as first,
        make_client(lambda _: pytest.fail("blocked vendor reached the transport"), **shared) as second,
    ):
        first.register_scoped_vendor("first.test", "custom")
        second.register_scoped_vendor("second.test", "custom")
        with pytest.raises(HttpError, match="HTTP 429"):
            first.request_text("https://first.test/robots.txt", exact_host="first.test")
        with pytest.raises(VendorBlocked) as error:
            second.request_text("https://second.test/robots.txt", exact_host="second.test")
        assert (error.value.vendor, error.value.host) == ("custom", "second.test")
        assert budget.requests == {"custom": 1}


def test_context_manager():
    with make_client(lambda r: httpx.Response(200, text="x")) as client:
        assert client.get_text("https://x.test/")[0] == 200


def test_ignores_proxy_env(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:8080")
    monkeypatch.setenv("HTTP_PROXY", "http://proxy.invalid:8080")
    client = make_client(lambda r: httpx.Response(200, text="x"))
    assert client._client.trust_env is False
    assert client.get_text("https://x.test/")[0] == 200


def test_bogus_charset_falls_back_to_utf8():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content="café".encode(), headers={"Content-Type": "text/html; charset=foo"})

    _, _, text = make_client(handler).get_text("https://x.test/")
    assert text == "café"


def test_redirect_without_location_is_error_for_request_helpers():
    client = make_client(lambda r: httpx.Response(302))
    assert client.get_text("https://x.test/")[0] == 302
    with pytest.raises(HttpError) as info:
        client.request_text("https://x.test/")
    assert info.value.status_code == 302
    with pytest.raises(HttpError) as info:
        client.request_json("https://x.test/")
    assert info.value.status_code == 302


def test_request_text_can_reject_a_redirect_before_contacting_the_target():
    paths = []

    def handler(request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/from":
            return httpx.Response(302, headers={"Location": "/target"})
        return httpx.Response(200, text="ok")

    with make_client(handler) as client:
        with pytest.raises(HttpError) as info:
            client.request_text("https://x.test/from", follow_redirects=False)
        assert info.value.status_code == 302
        assert paths == ["/from"]
        assert client.requests_made == 1

        assert client.request_text("https://x.test/from") == "ok"
        assert paths == ["/from", "/from", "/target"]


def test_request_text_byte_limit_is_per_request():
    with make_client(lambda _: httpx.Response(200, content=b"abcdefghijk"), max_bytes=8) as client:
        assert client.request_text("https://x.test/", max_bytes=4) == "abcd"
        assert client.request_text("https://x.test/") == "abcdefgh"


def test_request_text_complete_mode_checks_eof_at_exact_byte_limit():
    class Body(httpx.SyncByteStream):
        def __init__(self, extra: bytes):
            self.extra = extra

        def __iter__(self):
            yield b"abcd"
            if self.extra:
                yield self.extra

    def handler(request: httpx.Request) -> httpx.Response:
        extra = b"\xe2\x82\xac" if request.url.path == "/overflow" else b""
        return httpx.Response(200, stream=Body(extra))

    with make_client(handler, max_bytes=4) as client:
        assert client.request_text("https://x.test/exact", require_complete=True) == "abcd"
        assert client.request_text("https://x.test/overflow") == "abcd"
        with pytest.raises(HttpError, match="exceeds byte limit"):
            client.request_text("https://x.test/overflow", require_complete=True)
        with pytest.raises(HttpError, match="exceeds byte limit"):
            client.request_text("https://x.test/overflow", max_bytes=6, require_complete=True)
        assert client.requests_made == 4


def test_registered_hosts_require_an_exact_scope_before_dns_or_http():
    requests = []
    resolutions = []

    def resolve(host: str, port: int) -> list[str]:
        resolutions.append(host)
        return public_resolver(host, port)

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.host)
        if request.url.host == "public.test":
            return httpx.Response(302, headers={"Location": "https://scoped.test/jobs"})
        return httpx.Response(200, text="ok")

    with make_client(handler, resolver=resolve) as client:
        client.require_scoped_hosts(["SCOPED.test."])
        with pytest.raises(URLRejected, match="scoped_host_required"):
            client.request_text("https://scoped.test/jobs")
        assert requests == resolutions == []

        with pytest.raises(URLRejected, match="scoped_host_required"):
            client.get_text("https://public.test/jobs")
        assert requests == resolutions == ["public.test"]

        assert client.request_text("https://scoped.test/jobs", exact_host="SCOPED.test.") == "ok"
        assert requests == resolutions == ["public.test", "scoped.test"]
        assert client.requests_made == 2


def test_exact_scope_rejects_redirects_to_other_even_unregistered_hosts():
    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.host)
        return httpx.Response(302, headers={"Location": "https://public.test/jobs"})

    with make_client(handler) as client, pytest.raises(URLRejected, match="scoped_host_required"):
        client.request_text("https://scoped.test/jobs", exact_host="scoped.test")
    assert sent == ["scoped.test"]


def test_redirect_hops_charged_to_budget():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/a":
            return httpx.Response(302, headers={"Location": "/b"})
        return httpx.Response(200, text="ok")

    client = make_client(handler, max_requests=1)
    with pytest.raises(RequestBudgetExceeded):
        client.get_text("https://x.test/a")
    assert client.requests_made == 1


def test_budget_exception_scope():
    client = make_client(lambda r: httpx.Response(200, text="ok"), max_requests=5, max_requests_per_host=1)
    client.request_text("https://a.example/x")
    with pytest.raises(RequestBudgetExceeded) as host_exc:
        client.request_text("https://a.example/y")
    assert host_exc.value.scope == "host" and host_exc.value.host == "a.example"
    client2 = make_client(lambda r: httpx.Response(200, text="ok"), max_requests=1)
    client2.request_text("https://a.example/x")
    with pytest.raises(RequestBudgetExceeded) as glob_exc:
        client2.request_text("https://b.example/x")
    assert glob_exc.value.scope == "global"


def test_undeclared_charset_utf8_bytes_decode_cleanly():
    handler = lambda r: httpx.Response(200, content="España – Ñ".encode(), headers={"Content-Type": "text/html"})
    assert make_client(handler).get_text("https://x.test/")[2] == "España – Ñ"


def test_wrong_latin1_charset_with_utf8_bytes_is_not_mojibake():
    handler = lambda r: httpx.Response(
        200, content="España".encode(), headers={"Content-Type": "text/html; charset=iso-8859-1"})
    assert make_client(handler).get_text("https://x.test/")[2] == "España"


def test_genuine_latin1_bytes_use_declared_charset():
    handler = lambda r: httpx.Response(
        200, content="España".encode("latin-1"), headers={"Content-Type": "text/html; charset=iso-8859-1"})
    assert make_client(handler).get_text("https://x.test/")[2] == "España"


def test_undeclared_non_utf8_falls_back_to_cp1252():
    handler = lambda r: httpx.Response(
        200, content="Engineer’s".encode("cp1252"), headers={"Content-Type": "text/html"})
    assert make_client(handler).get_text("https://x.test/")[2] == "Engineer’s"


def test_host_delay_grows_on_429_and_decays_on_success():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429) if request.url.path == "/busy" else httpx.Response(200, text="ok")

    waits: list[float] = []
    clock = FakeClock()
    client = make_client(handler, min_interval_per_host=0.5, sleep=clock.sleep(waits), clock=clock)
    assert client.get_text("https://x.test/busy")[0] == 429  # three attempts: 5s, 10s, 15s (capped)
    assert client.host_delay("x.test") == 15.0
    client.get_text("https://x.test/ok")
    assert client.host_delay("x.test") == 14.5
    assert client.host_delay("other.test") == 0.5  # per host
    client.get_text("https://x.test/busy")
    assert client.host_delay("x.test") == 15.0
    assert max(waits) <= 15.0


def test_host_delay_never_decays_below_min_interval():
    clock = FakeClock()
    client = make_client(lambda r: httpx.Response(200, text="ok"), min_interval_per_host=0.5,
                         sleep=clock.sleep([]), clock=clock)
    client.get_text("https://x.test/1")
    client.get_text("https://x.test/2")
    assert client.host_delay("x.test") == 0.5


def test_retry_after_http_date_form():
    now = 1_445_412_480.0  # Wed, 21 Oct 2015 07:28:00 GMT
    response = httpx.Response(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:04 GMT"})
    assert net._retry_after(response, now) == 4.0
    past = httpx.Response(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:27:00 GMT"})
    assert net._retry_after(past, now) == 0.0
    far = httpx.Response(503, headers={"Retry-After": "Thu, 22 Oct 2015 07:28:00 GMT"})
    assert net._retry_after(far, now) == net.MAX_RETRY_AFTER
    assert net._retry_after(httpx.Response(503, headers={"Retry-After": "soon"}), now) is None


def test_retry_after_http_date_is_slept():
    calls = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:03 GMT"})
        return httpx.Response(200, text="ok")

    make_client(handler, sleep=waits.append, wall_clock=lambda: 1_445_412_480.0).get_text("https://x.test/")
    assert waits == [3.0]


def test_large_numeric_retry_after_is_capped():
    calls = []
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503, headers={"Retry-After": "3600"}) if len(calls) == 1 else httpx.Response(200)

    make_client(handler, sleep=waits.append).get_text("https://x.test/")
    assert waits == [net.MAX_RETRY_AFTER]


def _flaky(exc_type, failures=1):
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.method)
        if len(calls) <= failures:
            raise exc_type("transient", request=request)
        return httpx.Response(200, json={"ok": True})

    return handler, calls


@pytest.mark.parametrize("exc_type", [httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout])
def test_get_retries_transient_transport_errors(exc_type):
    handler, calls = _flaky(exc_type)
    waits: list[float] = []
    client = make_client(handler, sleep=waits.append)
    assert client.request_json("https://x.test/api") == {"ok": True}
    assert len(calls) == 2 and client.requests_made == 2  # every attempt is charged to the budget
    assert waits == [0.5]


def test_transient_errors_stop_after_max_attempts():
    handler, calls = _flaky(httpx.ConnectError, failures=10)
    client = make_client(handler)
    with pytest.raises(HttpError):
        client.get_text("https://x.test/")
    assert len(calls) == net.MAX_ATTEMPTS and client.requests_made == net.MAX_ATTEMPTS


def test_post_not_retried_after_read_timeout():
    handler, calls = _flaky(httpx.ReadTimeout)
    client = make_client(handler)
    with pytest.raises(HttpError):
        client.request_json("https://x.test/api", method="POST", json_body={"q": 1})
    assert calls == ["POST"] and client.requests_made == 1


def test_post_retried_after_connect_error():
    handler, calls = _flaky(httpx.ConnectError)
    client = make_client(handler)
    assert client.request_json("https://x.test/api", method="POST", json_body={"q": 1}) == {"ok": True}
    assert calls == ["POST", "POST"]


def test_other_transport_errors_are_not_retried():
    handler, calls = _flaky(httpx.RemoteProtocolError)
    client = make_client(handler)
    with pytest.raises(HttpError):
        client.get_text("https://x.test/")
    assert len(calls) == 1


def test_invalid_idna_hostname_is_rejected_not_raised():
    # Python's IDNA2003 codec accepts this host, but httpx (IDNA2008) refuses to build the request.
    client = make_client(lambda r: httpx.Response(200, text="x"))
    with pytest.raises(URLRejected) as info:
        client.get_text("https://☃.net/")
    assert info.value.reason == "invalid_url"


def test_redirect_to_invalid_idna_hostname_is_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers=[(b"Location", "https://☃.net/".encode())])

    # httpx already reports a bad Location as a protocol error; either way it must be a handled error type.
    with pytest.raises((HttpError, URLRejected)):
        make_client(handler).get_text("https://x.test/")


def test_block_streak_counts_every_403_429_attempt_and_resets():
    statuses = iter([429, 429, 429, 200, 403])
    client = make_client(lambda r: httpx.Response(next(statuses)), min_interval_per_host=0.0)
    assert client.get_text("https://x.test/a")[0] == 429  # three attempts
    assert client.block_streak("x.test") == 3
    client.get_text("https://x.test/b")
    assert client.block_streak("x.test") == 0
    client.get_text("https://x.test/c")
    assert client.block_streak("x.test") == 1
    assert client.block_streak("other.test") == 0


def test_block_threshold_stops_requests_redirects_and_retries_to_a_blocked_host():
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(f"{request.url.host}{request.url.path}")
        if request.url.host == "blocked.test":
            return httpx.Response(403)
        return httpx.Response(302, headers={"Location": "https://blocked.test/r"})

    client = make_client(handler, block_threshold=2)
    assert client.get_text("https://blocked.test/1")[0] == 403
    assert client.get_text("https://blocked.test/2")[0] == 403
    with pytest.raises(net.HostBlocked):
        client.get_text("https://blocked.test/3")
    with pytest.raises(net.HostBlocked):  # a redirect hop to the blocked host is not followed
        client.get_text("https://open.test/x")
    assert hits == ["blocked.test/1", "blocked.test/2", "open.test/x"]
    assert make_client(handler).block_threshold is None  # off by default


def test_unicode_host_resolves_the_ascii_name_httpx_connects_to():
    asked: list[str] = []

    def resolver(hostname: str, port: int) -> list[str]:
        asked.append(hostname)
        # The two IDNA encodings of "faß.de" point at different servers.
        return ["93.184.216.34"] if hostname == "xn--fa-hia.de" else ["198.51.100.7"]

    client = make_client(lambda r: httpx.Response(200, text="ok"), resolver=resolver)
    assert client.get_text("https://faß.de/")[0] == 200
    assert asked == ["xn--fa-hia.de"]
    assert client._validated["xn--fa-hia.de"] == ("93.184.216.34",)


def test_request_headers_never_follow_a_redirect_to_another_host():
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers.get("authorization")))
        if request.url.host == "api.example.com" and request.url.path == "/jobs":
            return httpx.Response(302, headers={"Location": "https://other.example.org/jobs"})
        if request.url.host == "api.example.com":
            return httpx.Response(302, headers={"Location": "/jobs"})
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler)
    assert client.request_json("https://api.example.com/start", headers={"Authorization": "Basic abc"}) == {"ok": True}
    assert seen == [("api.example.com", "Basic abc"), ("api.example.com", "Basic abc"), ("other.example.org", None)]


def test_request_headers_are_never_sent_over_a_downgrade_to_http():
    seen = []

    def handler(request):
        seen.append((request.url.scheme, request.headers.get("authorization")))
        if request.url.scheme == "https":
            return httpx.Response(302, headers={"Location": "http://api.example.com/jobs"})
        return httpx.Response(200, json={"ok": True})

    make_client(handler).request_json("https://api.example.com/start", headers={"Authorization": "Basic abc"})
    assert seen == [("https", "Basic abc"), ("http", None)]
