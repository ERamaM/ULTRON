"""Personio keeps its request budget for real boards (A/B session ab-fin2).

In all six runs Personio was ``vendor_blocked`` in fetch: the company Personio's own careers site
(``personio.com/careers/...``) answered HTTP 429 twice (a request and its retry), and since ``personio.com`` is one of
the vendor's domains those two answers blocked every Personio board for the rest of the run. Verification also sent
136-169 requests guessing Personio slugs from company names (each missed slug costs up to four requests).
"""

from __future__ import annotations

import contextlib

import httpx
import pytest

from ultron import seeds
from ultron.infra.http_errors import HttpError
from ultron.profiles import store as profiles
from ultron.seeds import Proposal, verify_proposal
from ultron.stages import http_factory
from ultron.storage import runs


@pytest.mark.parametrize("host", ["personio.com", "www.personio.com", "personio.de", "www.personio.de"])
def test_the_vendor_company_site_is_not_the_job_board_vendor(host):
    assert http_factory.vendor_for_host(host) is None


@pytest.mark.parametrize("host", ["acme.jobs.personio.de", "acme.jobs.personio.com", "jobs.personio.com"])
def test_personio_job_board_hosts_still_count_for_the_vendor(host):
    assert http_factory.vendor_for_host(host) == "personio"


def test_a_429_from_the_personio_company_site_leaves_personio_boards_reachable():
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.host)
        if request.url.host == "personio.com":
            return httpx.Response(429)
        return httpx.Response(200, text="<?xml version='1.0'?><workzag-jobs></workzag-jobs>")

    profiles.install_example()
    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    client = http_factory.client_for_run(run)
    for _ in range(2):
        with contextlib.suppress(HttpError):
            client.get_text("https://personio.com/careers/senior-finance-business-partner")
    assert asked.count("personio.com") >= 2
    client.get_text("https://1komma5grad.jobs.personio.de/xml")  # not VendorBlocked
    assert asked[-1] == "1komma5grad.jobs.personio.de"


def test_personio_rate_limits_pause_the_vendor_instead_of_blocking_it_for_the_run():
    budget = http_factory.load_vendor_budget({})
    budget.record("personio", 429)
    budget.record("personio", 429)
    assert "personio" in budget.paused_until and "personio" not in budget.blocked


def _guessed(monkeypatch, proposal: Proposal) -> list[tuple[str, str]]:
    probes: list[tuple[str, str]] = []

    def missing(ats, board, **kwargs):
        probes.append((ats, board))
        raise HttpError("HTTP 404", status_code=404)

    monkeypatch.setattr(seeds.verify, "fetch_vendor_jobs", missing)
    monkeypatch.setattr(seeds.verify, "fetch_page_links", lambda *a, **k: [])
    verify_proposal(proposal, client=object(), timeout=5)
    return probes


def test_personio_is_guessed_only_with_the_company_domain_slug(monkeypatch):
    probes = _guessed(monkeypatch, Proposal("Wire Swiss GmbH", domain="wire.com"))
    assert [board for ats, board in probes if ats == "personio"] == ["wire"]
    assert {board for ats, board in probes if ats == "greenhouse"} >= {"wireswissgmbh", "wire"}  # others unchanged


def test_personio_is_not_guessed_without_a_company_domain(monkeypatch):
    probes = _guessed(monkeypatch, Proposal("Veta Virtual"))
    assert probes and not [board for ats, board in probes if ats == "personio"]


def test_an_explicit_personio_board_is_still_checked(monkeypatch):
    probes = _guessed(monkeypatch, Proposal("Wire", ats="personio", board="wire-1"))
    assert ("personio", "wire-1") in probes
