"""A rate limit met while guessing slugs stops the guesses on that vendor without blocking it for the run."""

from __future__ import annotations

import threading

import httpx

from ultron.core.ats.registry import infer_vendor_from_host
from ultron.infra.net import HttpClient
from ultron.infra.vendor_budget import VendorBudget
from ultron.seeds import Proposal, verify_proposal


def _client(handler, budget: VendorBudget) -> HttpClient:
    return HttpClient(
        max_requests=500, max_requests_per_host=50, min_interval_per_host=0.0,
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None,
        vendor_of=infer_vendor_from_host, vendor_budget=budget,
    )


def _is_factorial(host: str) -> bool:
    return host == "factorialhr.com" or host.endswith(".factorialhr.com")


def _factorial_429(calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        return httpx.Response(429) if _is_factorial(request.url.host) else httpx.Response(404)
    return handler


def test_guess_rate_limit_stops_guesses_but_keeps_vendor_open_for_known_boards():
    calls: list[str] = []
    budget = VendorBudget(max_requests=None)
    with _client(_factorial_429(calls), budget) as client:
        verify_proposal(Proposal(company="Northwind Widgets", domain="northwindwidgets.com"), client=client, timeout=5)
        verify_proposal(Proposal(company="Contoso Gadgets", domain="contosogadgets.com"), client=client, timeout=5)
        guessed = [host for host in calls if _is_factorial(host)]
        # One guess met the 429: no retry, and the second company's guesses skip the vendor.
        assert len(guessed) == 1
        assert "factorial" not in budget.blocked and not budget.is_blocked("factorial")
        assert budget.rate_limited.get("factorial", 0) == 0
        calls.clear()
        verify_proposal(Proposal(company="Join", ats="factorial", board="join-factorial"), client=client, timeout=5)
    # A board the run already knows is still requested.
    assert calls.count("join-factorial.factorialhr.com") >= 1


def test_guess_stop_survives_reload_and_does_not_leak_to_other_threads():
    budget = VendorBudget(max_requests=None)
    with budget.guessing():
        budget.record("factorial", 429)
        assert budget.is_blocked("factorial")
    assert not budget.is_blocked("factorial")
    restored = VendorBudget(max_requests=None, state=budget.to_dict())
    seen: list[bool] = []

    def other_thread() -> None:
        seen.append(restored.is_blocked("factorial"))

    with restored.guessing():
        assert restored.is_blocked("factorial")
        worker = threading.Thread(target=other_thread)
        worker.start()
        worker.join()
    assert seen == [False]
    assert "factorial" not in restored.blocked


def test_rate_limit_outside_guessing_still_blocks_the_vendor():
    budget = VendorBudget(max_requests=None)
    budget.record("factorial", 429)
    budget.record("factorial", 429)
    assert budget.is_blocked("factorial")


def test_a_forbidden_guess_stops_the_guesses_too_and_round_trips_through_the_run_budget():
    from ultron.stages.http_factory import StagedVendorBudget

    budget = StagedVendorBudget(max_requests=None)
    with budget.guessing():
        budget.record("teamtailor", 403)
        assert budget.is_blocked("teamtailor")
    assert budget.forbidden_streak.get("teamtailor", 0) == 0 and "teamtailor" not in budget.blocked
    restored = StagedVendorBudget(max_requests=None, state=budget.to_dict())
    assert restored.guess_stopped == {"teamtailor"}
