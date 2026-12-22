import threading
import time

import httpx
import pytest

from ultron.infra.http_errors import RequestBudgetExceeded
from ultron.infra.net import HostGate, HttpClient, run_bounded


def _client(handler, **options):
    return HttpClient(
        max_requests=10,
        max_requests_per_host=10,
        resolver=lambda *_: ["93.184.216.34"],
        transport=httpx.MockTransport(handler),
        **options,
    )


def test_deadline_caps_request_timeout_and_prevents_retry():
    requests = []

    def handler(request):
        requests.append(request)
        assert max(request.extensions["timeout"].values()) == pytest.approx(0.2)
        return httpx.Response(503)

    with (
        _client(handler, deadline=1.2, clock=lambda: 1.0) as client,
        pytest.raises(RequestBudgetExceeded, match="retry") as stopped,
    ):
        client.get_text("https://example.org/jobs")
    assert stopped.value.timed_out and stopped.value.scope == "global"
    assert len(requests) == 1


def test_expired_deadline_stops_before_transport():
    with _client(lambda _: pytest.fail("expired request reached transport"), deadline=1, clock=lambda: 2) as client:
        with pytest.raises(RequestBudgetExceeded, match="time budget"):
            client.get_text("https://example.org/jobs")
        assert client.requests_made == 0


def test_gate_wait_respects_deadline():
    gate = HostGate()
    with (
        gate.lock_for("example.org"),
        _client(lambda _: pytest.fail("locked request reached transport"), deadline=time.monotonic() + 0.03,
                gate=gate) as client,
        pytest.raises(RequestBudgetExceeded, match="time budget"),
    ):
        client.get_text("https://example.org/jobs")
    assert gate.lock_for("example.org").acquire(timeout=0.01)
    gate.lock_for("example.org").release()


def test_success_before_deadline_releases_gate():
    gate = HostGate()
    with _client(lambda _: httpx.Response(200, content=b"ok"), deadline=time.monotonic() + 5, gate=gate) as client:
        assert client.get_text("https://example.org/jobs")[-1] == "ok"
    lock: threading.Lock = gate.lock_for("example.org")
    assert lock.acquire(blocking=False)
    lock.release()


def test_deadline_returns_while_resolution_is_pending():
    entered, release, returned = threading.Event(), threading.Event(), threading.Event()
    outcomes = []
    dispatched = []

    def resolve(*_):
        entered.set()
        release.wait(timeout=8)
        return ["93.184.216.34"]

    def fetch():
        try:
            with HttpClient(max_requests=1, max_requests_per_host=1, resolver=resolve,
                            transport=httpx.MockTransport(dispatched.append),
                            deadline=time.monotonic() + 0.25) as client:
                client.get_text("https://example.org/jobs")
        except RequestBudgetExceeded as error:
            outcomes.append(str(error))
        finally:
            returned.set()

    caller = threading.Thread(target=fetch, daemon=True)
    caller.start()
    try:
        assert entered.wait(timeout=4)
        assert returned.wait(timeout=2), "request waited for the blocked resolver"
        assert len(outcomes) == 1 and "time budget" in outcomes[0]
    finally:
        release.set()
        caller.join(timeout=4)
    assert not dispatched


def test_bounded_worker_signals_interrupted_operation(monkeypatch):
    def interrupted():
        raise SystemExit(1)

    monkeypatch.setattr(threading, "excepthook", lambda _: None)
    slots = threading.BoundedSemaphore(1)
    with pytest.raises(RuntimeError, match="without a result"):
        run_bounded(interrupted, slots=slots, remaining=lambda: 1, timeout_error=TimeoutError)
    assert slots.acquire(timeout=1)
    slots.release()


@pytest.mark.parametrize("constrained", ["host", "vendor"])
def test_reserve_applies_to_redirects_without_charging_the_last_request(constrained):
    from ultron.infra.vendor_budget import VendorBudget

    budget = VendorBudget(max_requests=2 if constrained == "vendor" else 10,
                          max_requests_per_host=2 if constrained == "host" else 10)
    calls, gated = [], []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == "/start":
            return httpx.Response(302, headers={"location": "/moved"})
        return httpx.Response(200, text="ok")

    shared = {"gate": HostGate(), "vendor_budget": budget, "vendor_of": lambda _: "ats",
              "min_interval_per_host": 0.0, "request_gate": gated.append}
    with (
        _client(respond, request_reserve=1, **shared) as client,
        pytest.raises(RequestBudgetExceeded) as stopped,
    ):
        client.get_text("https://example.org/start")
    assert stopped.value.reserved and not stopped.value.timed_out
    assert stopped.value.scope == constrained
    assert budget.requests == {"ats": 1} and budget.host_requests == {"example.org": 1}
    with _client(respond, **shared) as ordinary:
        assert ordinary.get_text("https://example.org/direct")[-1] == "ok"
    assert calls == ["/start", "/direct"]
    assert gated == ["https://example.org/start", "https://example.org/direct"]
