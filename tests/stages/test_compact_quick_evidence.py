import json

import httpx
import pytest
from toolkit_helpers import GH_BOARD, cli, offline

from ultron.core.extractors.text import evidence_sentences
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit.compact_evidence import project_evidence, select_evidence_response
from ultron.toolkit.mcp_output import compact_gather, encode_inline
from ultron.toolkit.mcp_server import call_tool

SLUG = profiles.EXAMPLE_SLUG
QUOTE = "Visa sponsorship is not available."
LONG_ROLE = " ".join(
    f"Build production machine learning subsystem {i} and apply evaluation to RAG retrieval."
    for i in range(25)
)


@pytest.fixture
def public_board(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)

    def serve(_request):
        board = json.loads(GH_BOARD)
        for job in board["jobs"]:
            job["content"] = f"<p>{LONG_ROLE}</p><p>Visa sponsorship is <strong>not available</strong>.</p>"
        return httpx.Response(200, json=board)

    http_factory.set_test_overrides(transport=httpx.MockTransport(serve),
                                    resolver=lambda _host, _port: ["93.184.216.34"],
                                    sleep=lambda _seconds: None, min_interval_per_host=0)
    seed = AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme")
    monkeypatch.setattr("ultron.toolkit.search.search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr("ultron.toolkit.search.SOURCES", [])
    monkeypatch.setattr("ultron.toolkit.search.local_feeds", list)


def test_cli_gather_compact_preserves_ids_and_cached_inspection(public_board, capsys):
    args = ("gather", "--profile", SLUG, "--web-provider", "none", "--new-search")
    stock = cli(capsys, *args)
    smaller = cli(capsys, *args, "--compact")
    assert "evidence_mode" not in stock
    assert smaller["evidence_mode"] == "compact"
    assert [(d["id"], d["url"]) for d in smaller["dossiers"]] == [(d["id"], d["url"]) for d in stock["dossiers"]]
    row = smaller["dossiers"][0]
    assert row["eligibility_quotes"] == [QUOTE]
    assert len(encode_inline(smaller)) < len(encode_inline(stock))
    details = cli(capsys, "inspect", "--profile", SLUG, "--url", row["url"], "--compact")
    assert details["cache_hits"] == 1
    assert details["requests"] == 0
    assert details["dossiers"][0]["eligibility_quotes"] == [QUOTE]


def test_mcp_gather_and_inspect_deliver_the_optional_view(public_board):
    result = call_tool("gather_candidates", {"profile": SLUG, "web_provider": "none", "compact": True})
    payload = json.loads(result["content"][0]["text"])
    assert payload["evidence_mode"] == "compact"
    row = payload["dossiers"][0]
    assert row["eligibility_quotes"] == [QUOTE]
    result = call_tool("inspect_jobs", {"profile": SLUG, "urls": [row["url"]], "compact": True})
    payload = json.loads(result["content"][0]["text"])
    assert payload["evidence_mode"] == "compact"
    assert payload["requests"] == 0
    assert payload["dossiers"][0]["eligibility_quotes"] == [QUOTE]
    assert call_tool("inspect_jobs", {"profile": SLUG, "urls": [row["url"]], "compact": "false"})["isError"]


def test_compact_never_uses_another_postings_body_or_changes_geo():
    row = {"id": "p", "url": "https://example.test/one", "status": "open", "geo_excerpt": "Spain",
           "role_excerpt": LONG_ROLE}
    different = {"identity_key": "p", "url": "https://example.test/two", "status": "open",
                 "job": {"body_text": QUOTE}}
    payload = {"dossiers": [row]}
    result = project_evidence(payload, [different], {})
    assert "eligibility_quotes" not in result["dossiers"][0]
    assert result["dossiers"][0]["geo_excerpt"] == row["geo_excerpt"]
    assert row["role_excerpt"] == LONG_ROLE


def test_mcp_falls_back_if_extra_quotes_would_displace_candidate(monkeypatch):
    row = {"id": "p", "url": "https://example.test/one", "status": "open", "role_excerpt": "Role"}
    cache = [{"identity_key": "p", "url": row["url"], "status": "open", "job": {"body_text": QUOTE}}]
    payload = {"returned": 1, "dossiers": [row]}
    monkeypatch.setattr("ultron.toolkit.mcp_output.MAX_INLINE_BYTES", len(encode_inline(payload)))
    result = select_evidence_response(payload, cache, {}, compact=True, select_response=compact_gather)
    assert result == payload


def test_transport_does_not_add_candidates_that_stock_does_not_show():
    rows = [{"id": str(i), "url": f"https://example.test/role/{i}", "status": "open", "role_excerpt": LONG_ROLE}
            for i in range(3)]
    payload = {"returned": 3, "dossiers": rows}

    def selector(data):
        if data.get("evidence_mode") == "compact":
            return data
        return {**data, "dossiers": [data["dossiers"][2], data["dossiers"][0]], "returned": 2,
                "dossiers_omitted": 1, "truncated": True}

    result = select_evidence_response(payload, [], {}, compact=True, select_response=selector)
    assert [row["id"] for row in result["dossiers"]] == ["2", "0"]
    assert result["returned"] == 2 and result["dossiers_omitted"] == 1


def test_wrapped_exception_stays_with_eligibility_quote():
    body = "Applicants must be based in Spain\nunless they already hold Irish work authorization."
    assert evidence_sentences(body) == [
        "Applicants must be based in Spain unless they already hold Irish work authorization."
    ]
    assert evidence_sentences("Remote work is permitted only from Spain. Except for current employees.") == [
        "Remote work is permitted only from Spain. Except for current employees."
    ]


def test_wrapped_inline_elements_rejoin_without_merging_unrelated_bullets():
    body = "Responsibilities.\nVisa sponsorship is\nNOT available\n.\nCandidates must reside in Spain."
    assert evidence_sentences(body) == ["Responsibilities.", QUOTE.replace("not", "NOT"), "Candidates must reside in Spain."]
    assert evidence_sentences("Visa sponsorship is available.\n\nflexible working hours") == [
        "Visa sponsorship is available.", "flexible working hours",
    ]


def test_compact_role_selects_full_passages_and_marks_unscanned_tail():
    url = "https://example.test/one"
    line = "You will own production LLM evaluation with RAG."
    quote = "Candidates must reside in Spain."
    row = {"id": "p", "url": url, "status": "open", "role_excerpt": f"{LONG_ROLE} {line}"}
    body = f"{line}\n{quote}\n" + "Introduction. " * 7_000
    cache = [{"identity_key": "p", "url": url, "status": "open", "job": {"body_text": body}}]
    profile = {"criteria": {"role_signal_terms": ["LLM evaluation", "RAG", "production"]}}
    result = project_evidence({"dossiers": [row]}, cache, profile)
    rendered = result["dossiers"][0]
    assert line in rendered["role_excerpt"]
    assert rendered["eligibility_quotes"] == [quote]
    assert rendered["eligibility_quotes_omitted"] is True
