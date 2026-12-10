"""Greenhouse and Factorial request waste found in a live balanced run (run 20261210-055111).

Greenhouse spent its 400-request cap (133 in seed and feed-company verification, 131 in discover with its
search-proposal verification, 136 in fetch) and 64 Greenhouse postings went unfetched; Factorial slug guesses spent 57
requests and got the vendor blocked.
"""

from __future__ import annotations

import json

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.core.ats.clients import factorial
from ultron.core.ats.clients.base import AtsPosting
from ultron.core.models import AtsBoardSeed
from ultron.infra.http_errors import HttpError
from ultron.infra.net import HttpClient
from ultron.infra.vendor_budget import VendorBudget
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.discover import posting_candidate
from ultron.storage import runs

TEXT = "We are hiring a Finance Manager to own FP&A, budgeting and month-end close. Remote within Europe."


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _run(handler) -> str:
    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return runs.new_run(profiles.EXAMPLE_SLUG, "balanced")


def _seed(board: str = "acme") -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"greenhouse:{board}", company="Acme", ats="greenhouse", board_identifier=board,
                        profiles=[profiles.EXAMPLE_SLUG])


def _posting(*, absolute_url: str, text: str = TEXT, job_id: int = 42) -> AtsPosting:
    raw = {"id": job_id, "absolute_url": absolute_url, "first_published": "2026-11-10T10:00:00Z"}
    return AtsPosting(title="Finance Manager", apply_url=f"https://boards.greenhouse.io/acme/jobs/{job_id}",
                      location="Remote - Europe", raw_payload=raw, description=text)


def test_vendor_requests_are_counted_by_the_stage_that_sent_them():
    run_id = _run(lambda request: httpx.Response(404))
    run = runs.load_run(run_id)
    for stage, calls in (("seeds_verify", 2), ("fetch", 1)):
        client = http_factory.client_for_run(run, stage=stage)
        for _ in range(calls):
            with pytest.raises(HttpError):
                client.request_json("https://boards-api.greenhouse.io/v1/boards/acme/jobs")
    state = json.loads((runs.run_dir(run_id) / http_factory.VENDOR_STATE_FILE).read_text(encoding="utf-8"))
    assert state["requests"] == {"greenhouse": 3}
    assert state["requests_by_stage"] == {"fetch": {"greenhouse": 1}, "seeds_verify": {"greenhouse": 2}}
    # Read back by the next stage's budget, which keeps counting on top.
    assert http_factory.load_vendor_budget(run, stage="discover").requests_by_stage["seeds_verify"] == {
        "greenhouse": 2}


def test_a_refused_request_is_not_counted_for_its_stage():
    budget = http_factory.StagedVendorBudget(stage="toolkit", max_requests=10, max_requests_per_host=1)
    budget.charge("greenhouse", host="boards-api.greenhouse.io")
    with pytest.raises(Exception, match="host budget"):
        budget.charge("greenhouse", host="boards-api.greenhouse.io")
    assert budget.to_dict()["requests_by_stage"] == {"toolkit": {"greenhouse": 1}}
    assert http_factory.StagedVendorBudget(max_requests=1).to_dict().get("requests_by_stage") is None


def test_fetch_builds_a_company_site_board_posting_from_its_listing_without_any_request(capsys):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(500)

    run_id = _run(handler)
    candidate = posting_candidate(_seed(), _posting(absolute_url="https://acme.com/careers/jobs?gh_jid=42"))
    assert candidate is not None
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [candidate.model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    assert main(["fetch", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert requests == [] and out["fetched"] == 1
    [posting] = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")
    assert posting["job"]["body_text"] == TEXT
    assert posting["job"]["apply_url"] == "https://boards.greenhouse.io/acme/jobs/42"


def test_an_eu_posting_without_listing_text_is_read_from_the_one_greenhouse_api_host(capsys):
    """boards-api.eu.greenhouse.io does not resolve; the main API host serves EU boards' jobs too."""
    requests: list[str] = []
    eu_url = "https://job-boards.eu.greenhouse.io/acme/jobs/42"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if str(request.url) == "https://boards-api.greenhouse.io/v1/boards/acme/jobs/42":
            return httpx.Response(200, json={"id": 42, "title": "Finance Manager", "absolute_url": eu_url,
                                             "content": f"<p>{TEXT}</p>", "location": {"name": "Remote - Europe"}})
        return httpx.Response(404)

    run_id = _run(handler)
    candidate = posting_candidate(_seed(), _posting(absolute_url=eu_url, text=""))
    assert candidate is not None
    candidate = candidate.model_copy(update={"source_url": eu_url, "normalized_url": eu_url,
                                             "domain": "job-boards.eu.greenhouse.io"})
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [candidate.model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    assert main(["fetch", "--run", run_id]) == 0
    assert json.loads(capsys.readouterr().out)["fetched"] == 1
    assert requests == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/42"]


class _Pages:
    def __init__(self, status: int):
        self.status = status
        self.calls: list[str] = []

    def request_text(self, url, timeout=None):
        self.calls.append(url)
        raise HttpError(f"HTTP {self.status}", status_code=self.status)

    request_json = request_text


@pytest.mark.parametrize("status", [404, 410])
def test_a_factorial_slug_with_no_careers_site_costs_one_request(status):
    client = _Pages(status)
    with pytest.raises(HttpError):
        factorial.fetch_factorial_jobs("nosuchco", client=client)
    assert client.calls == ["https://nosuchco.factorialhr.com/"]  # the dead legacy endpoints are not asked


def test_a_factorial_careers_site_that_fails_otherwise_still_tries_the_legacy_board():
    client = _Pages(500)
    with pytest.raises(HttpError):
        factorial.fetch_factorial_jobs("acme", client=client)
    assert len(client.calls) == 3


class _NoPageHops:
    def take(self, host):
        return False


def _verify_with_spent(requests: dict[str, int], blocked: tuple[str, ...] = ()) -> tuple[str, VendorBudget]:
    """Verify a company known only by its domain, every board missing, its careers page budget spent."""
    budget = VendorBudget(max_requests=400, state={"requests": dict(requests), "blocked": list(blocked)})
    client = HttpClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(404)), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0, vendor_of=http_factory.vendor_for_host,
        vendor_budget=budget, vendor_share=0.5, max_requests=1000, max_requests_per_host=100,
    )
    result = seeds.verify_proposal(seeds.Proposal(company="Automattic", domain="automattic.com"), client=client,
                                   timeout=5, verify_only=True, page_hops=_NoPageHops())
    return result.reason, budget


def test_a_low_yield_vendor_past_its_guess_share_leaves_the_company_checked():
    """Live balanced run: once one low-yield vendor's 15% guess share was spent, seven companies whose other vendors
    had all answered 404 were reported ``vendor_budget_exhausted``, as if never checked."""
    reason, budget = _verify_with_spent({"jobvite": 60})
    assert reason == "page_budget_exhausted"  # what was really left unchecked: the careers page
    assert budget.requests["jobvite"] == 60


def test_a_main_vendor_past_its_guess_share_still_leaves_the_company_unchecked():
    reason, budget = _verify_with_spent({"greenhouse": 120})
    assert reason == "vendor_budget_exhausted"
    assert budget.requests["greenhouse"] == 120


def test_a_blocked_factorial_is_not_reported_as_a_spent_vendor_budget():
    reason, budget = _verify_with_spent({}, blocked=("factorial",))
    assert reason == "page_budget_exhausted"
    assert "factorial" not in budget.requests


def test_board_recovery_lists_the_board_it_hands_to_discover_with_its_postings_text(monkeypatch):
    from ultron.seeds import recovery

    asked: dict = {}

    def verify(proposal, **kwargs):
        asked.update(kwargs)
        return seeds.VerifyResult(proposal, "unresolved", None, 0, "no_board_found")

    monkeypatch.setattr(recovery, "verify_proposal", verify)
    board_recovery = recovery.BoardRecovery(profiles.EXAMPLE_SLUG, "EU")
    board_recovery.pending.append((_seed(), "pack", "acme.com"))
    assert board_recovery.resolve(client=None, timeout=5, known_ids=set()) is None
    assert asked["include_content"] is True
