"""Lever board tokens keep the case of the URL that named them (session ab-bk1: "Osmind" answers, "osmind" does not)."""

from __future__ import annotations

import httpx

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url
from ultron.infra.net import HttpClient
from ultron.seeds import Proposal, verify_proposal


def _client(handler) -> HttpClient:
    return HttpClient(max_requests=50, max_requests_per_host=50, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None)


def _case_sensitive_lever(requested: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(f"{request.url.host}{request.url.path}")
        if request.url.host in {"api.lever.co", "api.eu.lever.co"} and request.url.path == "/v0/postings/Mixedcase":
            return httpx.Response(200, json=[{"text": "Senior Backend Engineer", "categories": {"location": "Remote"},
                                              "hostedUrl": "https://jobs.lever.co/Mixedcase/1"}])
        return httpx.Response(404, json={"ok": False, "error": "Document not found"})
    return handler


def test_a_lever_url_keeps_its_board_case_while_identity_folds_it():
    seed = extract_seed_from_url("https://jobs.lever.co/Mixedcase/49c5fbef", "Mixedcase")
    assert seed is not None and seed.board_identifier == "Mixedcase"
    assert seed_identity("lever", seed.board_identifier) == ("lever", "mixedcase")
    assert extract_seed_from_url("https://mixedcase.lever.co/jobs", "").board_identifier == "mixedcase"


def test_a_lowercase_proposed_lever_board_is_requested_in_the_url_case():
    requested: list[str] = []
    proposal = Proposal("Mixedcase", ats="lever", board="mixedcase",
                        careers_url="https://jobs.lever.co/Mixedcase/49c5fbef")
    result = verify_proposal(proposal, client=_client(_case_sensitive_lever(requested)), timeout=5)
    assert result.status == "verified"
    assert result.seed.board_identifier == "Mixedcase"
    assert result.seed.seed_id == "lever:mixedcase"
    assert all("/v0/postings/mixedcase" not in url for url in requested)


def test_a_mis_cased_token_falls_back_to_lower_case_on_lever_hosts():
    from ultron.core.ats.clients.lever import fetch_lever_jobs

    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(f"{request.url.host}{request.url.path}")
        if request.url.path == "/v0/postings/lowerboard":
            return httpx.Response(200, json=[{"text": "Backend Engineer", "hostedUrl": "https://jobs.lever.co/lowerboard/1"}])
        return httpx.Response(404, json={"ok": False, "error": "Document not found"})

    jobs = fetch_lever_jobs("LowerBoard", client=_client(handler))
    assert [job.title for job in jobs] == ["Backend Engineer"]
    assert {url.split("/")[0] for url in requested} <= {"api.lever.co", "api.eu.lever.co"}
    assert requested[-1] == "api.lever.co/v0/postings/lowerboard"
