"""Vendor-level request budget, pacing and breaker shared by every tenant host of one ATS vendor.

Session 3 got HTTP 429 from Workday after many runs spread their requests over a dozen ``*.myworkdayjobs.com``
tenants: every per-host cap and breaker counted each tenant separately, so nothing bounded the vendor as a whole.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from ultron.infra.http_errors import HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HostGate, HttpClient
from ultron.infra.vendor_budget import VendorBudget
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.storage import runs


def _vendor_of(host: str) -> str | None:
    return "workday" if host.endswith(".myworkdayjobs.com") else None


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def make_client(handler, *, budget: VendorBudget, share: float = 1.0, clock: FakeClock | None = None, **extra):
    clock = clock or FakeClock()
    options = {
        "max_requests": 500, "max_requests_per_host": 500, "min_interval_per_host": 0.0,
        "transport": httpx.MockTransport(handler), "resolver": lambda h, p: ["93.184.216.34"],
        "sleep": clock.sleep, "clock": clock, "vendor_of": _vendor_of, "vendor_budget": budget,
        "vendor_share": share,
    }
    options.update(extra)
    return HttpClient(**options)


def tenant(i: int) -> str:
    return f"https://tenant{i}.wd{1 + i % 5}.myworkdayjobs.com/x"


def test_vendor_backoff_is_shared_between_clients():
    clock = FakeClock()
    budget = VendorBudget(max_requests=10)
    options = {"budget": budget, "clock": clock, "gate": HostGate(), "min_interval_per_vendor": 1}
    with (
        make_client(lambda _: httpx.Response(429), **options) as first,
        make_client(lambda _: httpx.Response(200), **options) as second,
    ):
        assert first.get_text(tenant(1), retry_rate_limited=False)[0] == 429
        assert budget.strikes("workday") == 1
        assert second.get_text(tenant(2))[0] == 200
        assert clock.slept == [5.0]


def test_vendor_cap_counts_requests_across_tenant_hosts():
    budget = VendorBudget(max_requests=5)
    client = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget)
    for i in range(5):
        client.get_text(tenant(i))  # five different hosts, each far below its own per-host cap
    with pytest.raises(RequestBudgetExceeded) as caught:
        client.get_text(tenant(9))
    assert caught.value.scope == "vendor" and caught.value.vendor == "workday"
    assert budget.requests == {"workday": 5}
    # A host of no vendor is not limited by it.
    assert client.get_text("https://employer.example.org/")[0] == 200


def test_two_429_attempts_block_the_vendor_for_all_clients_sharing_the_gate():
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.host)
        return httpx.Response(429)

    budget = VendorBudget(max_requests=100)
    gate = HostGate()

    def fetch(index):
        with make_client(handler, budget=budget, gate=gate) as client:
            try:
                return client.get_text(tenant(index))[0]
            except VendorBlocked:
                return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fetch, range(8)))

    assert len(hits) == 2
    assert budget.blocked == {"workday"} and budget.strikes("workday") == 2


def test_429_strikes_are_cumulative_but_403_strikes_reset_on_success():
    statuses = iter([429, 200, 200, 403, 200, 403])

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), text="ok")

    budget = VendorBudget(max_requests=100, block_threshold=2)
    client = make_client(handler, budget=budget, sleep=lambda s: None)
    client.get_text(tenant(0))  # 429 then 200 on the retry: one strike, kept
    client.get_text(tenant(1))  # 200 from another tenant does not clear the 429
    assert budget.strikes("workday") == 1
    client.get_text(tenant(2))  # 403: strike 2 -> blocked
    assert budget.is_blocked("workday")


def test_two_403_in_a_row_block_but_a_success_between_them_does_not():
    budget = VendorBudget(max_requests=100, block_threshold=2)
    answers = iter([403, 200, 403, 200])
    client = make_client(lambda r: httpx.Response(next(answers), text="ok"), budget=budget)
    for i in range(4):
        client.get_text(tenant(i))
    assert not budget.is_blocked("workday")
    blocked = VendorBudget(max_requests=100, block_threshold=2)
    client = make_client(lambda r: httpx.Response(403), budget=blocked)
    client.get_text(tenant(0))
    client.get_text(tenant(1))
    assert blocked.is_blocked("workday")


def test_vendor_pacing_spaces_requests_to_different_tenants():
    clock = FakeClock()
    budget = VendorBudget(max_requests=100)
    client = make_client(
        lambda r: httpx.Response(200, text="ok"), budget=budget, clock=clock, vendor_intervals={"workday": 1.0},
    )
    client.get_text(tenant(0))
    client.get_text(tenant(1))
    client.get_text(tenant(2))
    assert clock.slept == [1.0, 1.0]
    client.get_text("https://employer.example.org/")  # not a vendor host: no vendor wait
    assert clock.slept == [1.0, 1.0]


def test_client_share_limits_one_client_but_not_the_run():
    budget = VendorBudget(max_requests=10)
    first = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget, share=0.5)
    assert first.vendor_allowance("workday") == 5
    for i in range(5):
        first.get_text(tenant(i))
    assert first.vendor_allowance("workday") == 0
    with pytest.raises(RequestBudgetExceeded):
        first.get_text(tenant(6))
    second = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget)
    assert second.vendor_allowance("workday") == 5  # what the run has left


def test_vendor_state_survives_into_the_next_client_of_the_same_run():
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "fast")
    run = runs.load_run(run_id)
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.host)
        return httpx.Response(429)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None,
    )
    first = http_factory.client_for_run(run)
    for host in ("acme.wd3", "beta.wd5"):
        with pytest.raises(HttpError):
            first.request_text(f"https://{host}.myworkdayjobs.com/en-US/External")
    assert len(hits) == 2
    state = json.loads((runs.run_dir(run_id) / http_factory.VENDOR_STATE_FILE).read_text(encoding="utf-8"))
    # Workday is paused rather than blocked (VENDOR_COOLDOWNS); the pause is saved with the run's state.
    assert state["blocked"] == [] and "workday" in state["paused_until"] and state["requests"] == {"workday": 2}
    # A later stage (or another `seeds verify --round` process) builds a new client: the vendor stays paused.
    second = http_factory.client_for_run(runs.load_run(run_id))
    with pytest.raises(VendorBlocked):
        second.get_text("https://other.wd1.myworkdayjobs.com/en-US/Careers")
    assert len(hits) == 2


def test_client_for_run_maps_every_tenant_host_to_its_vendor():
    assert http_factory.vendor_for_host("jj.wd5.myworkdayjobs.com") == "workday"
    assert http_factory.vendor_for_host("careers-acme.icims.com") == "icims"
    assert http_factory.vendor_for_host("acme.hirehive.com") == "hirehive"
    assert http_factory.vendor_for_host("api.occupop.com") == "occupop"
    assert http_factory.vendor_for_host("www.candidatemanager.net") == "candidatemanager"
    assert http_factory.vendor_for_host("acme.jobs.personio.de") == "personio"
    assert http_factory.vendor_for_host("boards-api.greenhouse.io") == "greenhouse"
    assert http_factory.vendor_for_host("job-boards.greenhouse.io") == "greenhouse"
    assert http_factory.vendor_for_host("www.example.org") is None


def test_corrupt_or_missing_state_starts_a_fresh_budget():
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "fast")
    (runs.run_dir(run_id) / http_factory.VENDOR_STATE_FILE).write_text("{not json", encoding="utf-8")
    client = http_factory.client_for_run(runs.load_run(run_id))
    assert client.vendor_allowance("workday") == runs.load_run(run_id)["settings"]["max_requests_per_vendor"]
    # A run created before the setting existed still gets a cap from its preset.
    legacy = runs.load_run(run_id)
    del legacy["settings"]["max_requests_per_vendor"]
    assert http_factory.client_for_run(legacy).vendor_allowance("workday") > 0


def test_a_success_clears_forbidden_but_keeps_prior_429_responses():
    budget = VendorBudget(max_requests=100, block_threshold=3)
    budget.record("workday", 403)
    budget.record("workday", 429)
    budget.record("workday", 200)
    assert budget.forbidden_streak.get("workday", 0) == 0 and budget.strikes("workday") == 1
    assert not budget.is_blocked("workday")


def test_vendor_blocked_is_a_host_blocked_with_both_names():
    exc = VendorBlocked("workday", "acme.wd1.myworkdayjobs.com")
    assert exc.host == "acme.wd1.myworkdayjobs.com" and exc.vendor == "workday"
    assert str(exc) == "vendor_blocked: workday" and exc.status_code is None


def test_a_429_strike_is_kept_when_the_budget_interrupts_its_retries():
    # Codex review round 2: the 429 on the last allowed request, whose retry hit the vendor cap, was never recorded.
    budget = VendorBudget(max_requests=1, block_threshold=2)
    client = make_client(lambda r: httpx.Response(429), budget=budget)
    with pytest.raises(RequestBudgetExceeded):
        client.get_text(tenant(0))
    assert budget.rate_limited == {"workday": 1}


def test_a_429_strike_is_kept_when_the_global_budget_interrupts_its_retries():
    budget = VendorBudget(max_requests=100, block_threshold=2)
    client = make_client(lambda r: httpx.Response(429), budget=budget, max_requests=1)
    with pytest.raises(RequestBudgetExceeded):
        client.get_text(tenant(0))
    assert budget.rate_limited == {"workday": 1}


def test_vendor_spacing_counts_from_the_actual_send_after_a_host_wait():
    # Codex review round 2: the vendor timestamp was taken before the host wait, so the next tenant went at once.
    clock = FakeClock()
    sends: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sends.append((request.url.host, clock.now))
        return httpx.Response(200, text="ok")

    budget = VendorBudget(max_requests=100)
    client = make_client(handler, budget=budget, clock=clock, vendor_intervals={"workday": 1.0},
                         min_interval_per_host=5.0)
    client.get_text(tenant(0))
    client.get_text(tenant(0))  # same host: waits 5 s (the host interval)
    client.get_text(tenant(1))  # other tenant: must still wait the vendor's 1 s after the previous send
    times = [t for _host, t in sends]
    assert times[1] - times[0] >= 5.0
    assert times[2] - times[1] >= 1.0
    assert clock.slept == [5.0, 1.0]  # one combined wait per request


class _WallClock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


def test_a_vendor_with_a_cooldown_is_paused_then_gets_a_fresh_breaker():
    wall = _WallClock()
    budget = VendorBudget(max_requests=100, cooldowns={"workable": 60.0}, clock=wall)
    budget.record("workable", 429)
    budget.record("workable", 429)
    assert budget.is_blocked("workable") and budget.blocked_vendors() == ["workable"]
    assert "workable" not in budget.blocked  # paused, not blocked for the run
    wall.now += 59
    assert budget.is_blocked("workable")
    wall.now += 2
    assert not budget.is_blocked("workable")
    assert budget.strikes("workable") == 0 and budget.blocked_vendors() == []


def test_each_further_pause_doubles_up_to_the_cap_and_never_blocks_for_the_run():
    # Campaign C16: Workable was blocked for the rest of the run after its third pause, and fetch lost a valid
    # employer's pages. Pauses now double (10, 20, 40, then the 50 s cap) and always lift.
    wall = _WallClock()
    budget = VendorBudget(max_requests=100, cooldowns={"workable": 10.0}, max_pause=50.0, clock=wall)
    for length in (10, 20, 40, 50, 50):
        budget.record("workable", 429)
        budget.record("workable", 429)
        assert budget.pause_remaining("workable") == length
        wall.now += length - 1
        assert budget.is_blocked("workable")
        wall.now += 2
        assert not budget.is_blocked("workable") and budget.pause_remaining("workable") is None
    assert "workable" not in budget.blocked and budget.pauses == {"workable": 5}


def test_pause_remaining_is_none_for_a_vendor_blocked_for_the_run():
    budget = VendorBudget(max_requests=100, cooldowns={"workable": 60.0}, clock=_WallClock())
    budget.record("workday", 429)
    budget.record("workday", 429)
    assert budget.is_blocked("workday") and budget.pause_remaining("workday") is None


def test_vendors_without_a_cooldown_stay_blocked_for_the_run():
    wall = _WallClock()
    budget = VendorBudget(max_requests=100, cooldowns={"workable": 60.0}, clock=wall)
    budget.record("workday", 429)
    budget.record("workday", 429)
    wall.now += 10_000
    assert budget.is_blocked("workday")


def test_a_pause_survives_the_state_round_trip_between_stage_processes():
    wall = _WallClock()
    first = VendorBudget(max_requests=100, cooldowns={"workable": 60.0}, clock=wall)
    first.record("workable", 429)
    first.record("workable", 429)
    state = json.loads(json.dumps(first.to_dict()))
    second = VendorBudget(max_requests=100, cooldowns={"workable": 60.0}, clock=wall, state=state)
    assert second.is_blocked("workable") and second.pauses == {"workable": 1}
    wall.now += 61
    assert not second.is_blocked("workable")


def test_the_run_vendor_budget_pauses_workable():
    assert http_factory.VENDOR_COOLDOWNS["workable"] > 30


def test_the_host_breaker_does_not_outlast_a_vendor_pause():
    wall = _WallClock()
    budget = VendorBudget(max_requests=100, cooldowns={"workday": 90.0}, clock=wall)
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(429)

    client = make_client(handler, budget=budget, block_threshold=3)
    url = "https://acme.wd5.myworkdayjobs.com/x"
    for _cycle in range(3):  # three pauses, each after two 429s, on a single host
        assert client.get_text(url, retry_rate_limited=False)[0] == 429
        assert client.get_text(url, retry_rate_limited=False)[0] == 429
        assert budget.is_blocked("workday")
        with pytest.raises(VendorBlocked):
            client.get_text(url, retry_rate_limited=False)
        wall.now += budget.pause_remaining("workday") + 1  # 90 s, then twice as long each time
    assert len(sent) == 6 and client.block_streak("acme.wd5.myworkdayjobs.com") == 0


def test_workday_rate_limits_pause_the_vendor_instead_of_blocking_it():
    from ultron.stages.http_factory import VENDOR_COOLDOWNS

    # A materials sweep lost 37 verified Workday boards to two 429s from one tenant.
    wall = _WallClock()
    budget = VendorBudget(max_requests=100, cooldowns=VENDOR_COOLDOWNS, clock=wall)
    client = make_client(lambda request: httpx.Response(429), budget=budget, block_threshold=99)
    url = "https://acme.wd5.myworkdayjobs.com/x"
    assert client.get_text(url, retry_rate_limited=False)[0] == 429
    assert client.get_text(url, retry_rate_limited=False)[0] == 429
    assert budget.is_blocked("workday")
    wall.now += VENDOR_COOLDOWNS["workday"] + 1
    assert not budget.is_blocked("workday") and budget.blocked_vendors() == []


def test_a_base_relative_share_counts_from_the_spend_the_client_started_with():
    # Campaign C22: verification spent the run's whole first half of the Jobvite cap on guessed slugs, and
    # discover, capped at the same half of the run total, skipped two verified boards.
    budget = VendorBudget(max_requests=100, state={"requests": {"workday": 50}})
    client = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget, share=0.5,
                         vendor_base=dict(budget.requests), vendor_limit=0.75)
    assert client.vendor_allowance("workday") == 25  # stops at 75 of 100, so fetch keeps a quarter
    assert client.vendor_allowance("lever") == 50  # an untouched vendor keeps the usual half
    plain = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget, share=0.5)
    assert plain.vendor_allowance("workday") == 0  # the old ceiling on the run total


def test_a_base_relative_share_is_still_bounded_by_its_own_spend():
    budget = VendorBudget(max_requests=100, state={"requests": {"workday": 10}})
    client = make_client(lambda r: httpx.Response(200, text="ok"), budget=budget, share=0.5,
                         vendor_base=dict(budget.requests), vendor_limit=0.75)
    assert client.vendor_allowance("workday") == 50  # 10 + 50, under the 75 limit
    for i in range(50):
        client.get_text(tenant(i))
    with pytest.raises(RequestBudgetExceeded):
        client.get_text(tenant(51))


def test_client_for_run_snapshots_the_spend_only_with_a_vendor_limit():
    profiles.install_example()
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_requests_per_vendor": 40})
    run = runs.load_run(run_id)
    spent = http_factory.load_vendor_budget(run)
    for _ in range(20):
        spent.charge("jobvite")  # saved to the run folder, as a `seeds verify` process would
    relative = http_factory.client_for_run(run, vendor_share=0.5, vendor_limit=0.75)
    assert relative.vendor_allowance("jobvite") == 10  # 20 spent, stops at 30 of 40
    plain = http_factory.client_for_run(run, vendor_share=0.5)
    assert plain.vendor_allowance("jobvite") == 0
