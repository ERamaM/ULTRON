"""Quick can collect a small batch of additional web leads without rerunning the first sweep."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from toolkit_helpers import EMPLOYER, EMPLOYER_PAGE, offline

from ultron.cli import main
from ultron.core.web_search import searxng
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import gather
from ultron.toolkit.gather_session import gather_metadata_path
from ultron.toolkit.mcp_server import call_tool
from ultron.toolkit.search import SourceDiscovery

SLUG = profiles.EXAMPLE_SLUG
GATHER = ["gather", "--profile", SLUG]
TITLE = "Senior ML Engineer"
EXTRA = "https://labs.example.org/jobs/predictive-systems-132"
QUERY = "ingeniería de modelos predictivos Madrid"
VARIANT = '"language modelling" Barcelona flexible'
FLAGS = ["--follow-up", QUERY]
FIRST = 'original research vacancy'


@pytest.fixture
def environment(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    calls = {"sources": 0, "queries": [], "requests": [], "ready": True, "extra_status": 200}

    def sources(*args, **kwargs):
        calls["sources"] += 1
        return SourceDiscovery([], [], {"boards": {"queried": 9}, "feed": {"status": "ok", "results": 2}}, set())

    def provider(base, path, **kwargs):
        query = parse_qs(urlsplit(path).query)["q"][0]
        calls["queries"].append(query)
        urls = calls.get("urls", [EMPLOYER, EXTRA] if query == QUERY else [EMPLOYER])
        if query == VARIANT:
            urls = []
        return {"results": [{"url": url, "title": TITLE} for url in urls]}

    def page(request):
        url = str(request.url)
        calls["requests"].append(url)
        page = calls.get("pages", {}).get(url, EMPLOYER_PAGE)
        return httpx.Response(calls["extra_status"] if url == EXTRA else 200, text=page)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(page), resolver=lambda _h, _p: ["93.184.216.34"],
        sleep=lambda _s: None, min_interval_per_host=0.0,
    )
    monkeypatch.setattr(gather, "prepare_search", lambda: {"json_healthy": calls["ready"]})
    monkeypatch.setattr(gather, "discover_sources", sources)
    monkeypatch.setattr(searxng, "read_json", provider)
    monkeypatch.setattr(searxng, "default_url", lambda: "http://localhost:8888")
    monkeypatch.setattr(gather, "build_queries", lambda _p, n, **kw: [FIRST])
    monkeypatch.setattr(gather, "_lookup_targets", lambda *args: {})
    return calls


def invoke(capsys, args, *, success=True):
    status = main(args)
    output = capsys.readouterr().out
    assert (status == 0) is success, output[:240]
    return json.loads(output)


def test_second_batch_only_visits_new_pages_and_preserves_first_coverage(environment, capsys, tmp_path):
    a = invoke(capsys, [*GATHER, "--new-search", "--new-only"])
    b = invoke(capsys, [*GATHER, *FLAGS, "--follow-up", VARIANT])
    assert [r["url"] for r in a["dossiers"]] == [EMPLOYER]
    assert [r["url"] for r in b["dossiers"]] == [EXTRA]
    assert environment["sources"] == 1 and environment["requests"] == [EMPLOYER, EXTRA]
    assert environment["queries"] == [FIRST, QUERY, VARIANT]
    assert b["sources"] == {} and b["web_search"]["queries_run"] == 2
    assert b["web_search"]["follow_up"] and b["web_search"]["already_delivered"] == 1
    assert b["inspected"]["attempted"] == 1
    for url in (EMPLOYER, EXTRA):
        detail = invoke(capsys, ["inspect", "--profile", SLUG, "--url", url, "--detail"])
        assert detail["dossiers"][0]["via"] == "gather_cache"
    assert environment["requests"] == [EMPLOYER, EXTRA]
    invalid = invoke(capsys, [*GATHER, "--follow-up", "distinct role in France"], success=False)
    assert invalid["error"] == "invalid_input"
    rows = tmp_path / "rows.jsonl"
    rows.write_text(json.dumps({"url": EMPLOYER, "title": TITLE, "company": "Example Org",
                               "verdict": "keep"}) + "\n", encoding="utf-8")
    result = invoke(capsys, ["shortlist", "save", "--profile", SLUG, "--from", str(rows)])
    summary = result["coverage"]
    assert summary["web_search"]["unique_urls"] == 2
    assert summary["web_search"]["queries_run"] == 3
    assert summary["web_search"]["raw_hits"] == 3
    assert summary["web_search"]["usable_candidates"] == 2
    assert summary["boards"]["queried"] == 9 and summary["feeds_matched"] == 2
    assert summary["dossiers_opened"] == 2
    saved = (Path(result["outputs"]["results_json"]).parent / "gather_meta.json").read_text(encoding="utf-8")
    assert QUERY not in saved and "identities" not in saved and "follow_up_context" not in saved
    assert not gather_metadata_path(SLUG).exists()


def mcp(args, budgets, *, success=True):
    result = call_tool("gather_candidates", {"profile": SLUG, **args}, budgets=budgets)
    assert result["isError"] is not success
    return json.loads(result["content"][0]["text"])


def test_mcp_follow_up_requires_the_same_search_and_cannot_extend_the_board_sweep(environment):
    budgets = {}
    mcp({}, budgets)
    assert mcp({"follow_up": [QUERY]}, {}, success=False)["error"] == "invalid_arguments"
    more = mcp({"follow_up": [QUERY]}, budgets)
    assert more["returned"] == 1 and more["dossiers"][0]["url"] == EXTRA
    assert "queries" not in more and environment["sources"] == 1
    assert environment["requests"] == [EMPLOYER, EXTRA]


@pytest.mark.parametrize("extra", [
    {"follow_up": None}, {"follow_up": []}, {"follow_up": "role"}, {"follow_up": [123]},
    {"follow_up": ["word", "WORD "]}, {"follow_up": ["role\nnotify"]},
    {"follow_up": [QUERY, VARIANT], "max_queries": 1},
    {"follow_up": ["one", "two", "three", "four"]},
    {"follow_up": [" "]}, {"follow_up": ["a" * 301]}, {"follow_up": [FIRST.upper()]},
    {"follow_up": [QUERY], "query": "other role"}, {"follow_up": [QUERY], "web_provider": "none"},
    {"follow_up": [QUERY], "web_provider": "multi"},
    {"follow_up": ["site:example.org private"]}, {"follow_up": ["!web role"]},
    {"follow_up": ["https://example.org"]}, {"follow_up": ["agent@example.org"]},
])
def test_unusable_queries_fail_before_web_or_posting_requests(environment, extra):
    budgets = {}
    mcp({}, budgets)
    assert mcp(extra, budgets, success=False)["error"] == "invalid_arguments"
    assert environment["queries"] == [FIRST] and environment["requests"] == [EMPLOYER]
    assert mcp({"follow_up": [QUERY]}, budgets)["returned"] == 1


def test_rejected_new_search_and_provider_gate_preserve_follow_up(environment, capsys):
    invoke(capsys, GATHER)
    before = gather_metadata_path(SLUG).read_bytes()
    invoke(capsys, [*GATHER, *FLAGS, "--new-search"], success=False)
    environment["ready"] = False
    gated = invoke(capsys, [*GATHER, *FLAGS], success=False)
    assert gated["user_confirmation_required"] and before == gather_metadata_path(SLUG).read_bytes()
    environment["ready"] = True
    assert invoke(capsys, [*GATHER, *FLAGS])["returned"] == 1


@pytest.mark.parametrize("damage", ["missing", "stale", "broken", "profile", "budget", "oversize"])
def test_follow_up_is_bound_to_a_fresh_search(environment, capsys, damage, monkeypatch):
    invoke(capsys, GATHER)
    path = gather_metadata_path(SLUG)
    if damage == "missing":
        path.unlink()
    elif damage == "stale":
        os.utime(path, (time.time() - 1500,) * 2)
    elif damage == "broken":
        path.write_text("{", encoding="utf-8")
    elif damage == "oversize":
        path.write_text(" " * 1_000_001 + path.read_text(encoding="utf-8"), encoding="utf-8")
    elif damage == "profile":
        loader = profiles.load_search_profile
        monkeypatch.setattr(profiles, "load_search_profile", lambda slug: {**loader(slug), "changed": True})
    elif damage == "budget":
        (path.parent / "request_budget.json").unlink()
    assert invoke(capsys, [*GATHER, *FLAGS], success=False)["error"] == "invalid_input"
    assert environment["queries"] == [FIRST] and environment["sources"] == 1


def test_prior_host_quarantine_and_excluded_sources_stay_in_force(environment, capsys):
    environment.update(urls=[EXTRA], extra_status=403)
    invoke(capsys, GATHER)
    environment.update(urls=[EXTRA, EXTRA + "22", "https://www.linkedin.com/jobs/92340"], extra_status=200)
    result = invoke(capsys, [*GATHER, *FLAGS])
    assert environment["requests"] == [EXTRA] and result["returned"] == 0
    assert result["web_search"]["fallback_to_agent_web_search"]


def test_missing_first_hits_can_be_followed_up_once(environment, capsys):
    environment["urls"] = []
    first = invoke(capsys, GATHER)
    assert first["returned"] == 0
    environment["urls"] = [EXTRA]
    assert invoke(capsys, [*GATHER, *FLAGS])["returned"] == 1
    assert environment["sources"] == 1


def test_professional_punctuation_is_not_a_site_directive():
    from ultron.core.web_search.query_builder import follow_up_queries

    searches = ["R&D Materials Europe", "Desarrollo Node.js Barcelona", "Projektleitung (m/w/d) Wien"]
    assert follow_up_queries(searches, 3) == searches
    for control in ("jobs www.example.org", "//example.org", "site：blocked.example jobs", "job !images"):
        with pytest.raises(ValueError):
            follow_up_queries([control], 1)


def test_invalid_session_cannot_trigger_provider_preparation(environment, capsys, monkeypatch):
    monkeypatch.setattr(gather, "prepare_search", lambda: pytest.fail("unexpected provider preparation"))
    assert invoke(capsys, [*GATHER, *FLAGS], success=False)["error"] == "invalid_input"


def test_repeating_an_automatic_variant_does_not_consume_the_follow_up(environment, capsys, monkeypatch):
    original = '"merchant engineer" jobs Lima'
    relaxed = original.replace('"', "")
    monkeypatch.setattr(gather, "build_queries", lambda *a, **k: [original])
    environment["urls"] = []
    first = invoke(capsys, GATHER)
    assert environment["queries"] == [original, relaxed]
    assert first["web_search"]["queries_run"] == 2
    invoke(capsys, [*GATHER, "--follow-up", relaxed], success=False)
    assert environment["queries"] == [original, relaxed]
    environment["urls"] = [EXTRA]
    assert invoke(capsys, [*GATHER, *FLAGS])["returned"] == 1


def test_each_batch_keeps_its_own_evidence_clock(environment, capsys, monkeypatch):
    from ultron.toolkit.evidence_cache import recent_gather_rows
    from ultron.toolkit.inspect import cached_postings

    before = time.time() - 880
    with monkeypatch.context() as shifted:
        shifted.setattr(time, "time", lambda: before)
        invoke(capsys, GATHER)
    path = gather_metadata_path(SLUG)
    invoke(capsys, [*GATHER, *FLAGS])
    after = time.time() + 40
    with monkeypatch.context() as shifted:
        shifted.setattr(time, "time", lambda: after)
        assert set(recent_gather_rows(path, cached_postings(SLUG))) == {EXTRA}


def test_closed_redirect_invalidates_first_evidence(environment, capsys, monkeypatch):
    from ultron.core.models import ExtractedJob
    from ultron.stages.fetch import PostingFetch
    from ultron.toolkit import inspect

    first = invoke(capsys, GATHER)
    identity = first["dossiers"][0]["id"]
    job = ExtractedJob(title=TITLE, apply_url=EMPLOYER, domain="careers.example.org",
                       body_text="This position has been filled.", valid_through_expired=True)
    monkeypatch.setattr(inspect, "fetch_posting", lambda *a, **kw: PostingFetch(job=job, final_url=EMPLOYER))
    result = invoke(capsys, [*GATHER, *FLAGS])
    assert result["inspected"]["closed"] == 1 and not result["dossiers"]
    assert inspect.cached_postings(SLUG)[identity]["status"] == "closed"


def test_previously_delivered_redirect_target_needs_no_alias_request(environment, capsys, monkeypatch):
    from toolkit_helpers import AGGREGATOR

    from ultron.core.models import ExtractedJob
    from ultron.stages.fetch import PostingFetch
    from ultron.toolkit import inspect

    job = ExtractedJob(title=TITLE, apply_url=EMPLOYER, domain="careers.example.org",
                       body_text="Apply now. " * 60, apply_available=True)
    saved = []
    environment["urls"] = [EXTRA]

    def read(candidate, *_args, **_kwargs):
        saved.append(candidate.normalized_url)
        return PostingFetch(job=job, final_url=EMPLOYER)

    monkeypatch.setattr(inspect, "fetch_posting", read)
    assert invoke(capsys, GATHER)["dossiers"][0]["url"] == EMPLOYER
    monkeypatch.setattr(gather, "known_resolutions", lambda: {AGGREGATOR: EXTRA})
    environment["urls"] = [AGGREGATOR]
    assert invoke(capsys, [*GATHER, *FLAGS])["returned"] == 0
    assert saved == [EXTRA]


def test_company_discovery_provenance_is_not_an_identity_alias(environment, capsys, monkeypatch):
    from toolkit_helpers import AGGREGATOR

    source = {"id": "test-initial", "url": EMPLOYER, "company": "Museum", "location": "Spain", "status": "open", "source": "web",
              "title": TITLE, "via": "company_of_listing", "found_at": AGGREGATOR}
    environment["urls"] = []
    local = SourceDiscovery([source], [], {}, set())
    monkeypatch.setattr(gather, "discover_sources", lambda *_a, **_kw: local)
    assert invoke(capsys, GATHER)["returned"] == 1
    environment["urls"] = [AGGREGATOR]
    monkeypatch.setattr(gather, "known_resolutions", lambda: {AGGREGATOR: EXTRA})
    assert [r["url"] for r in invoke(capsys, [*GATHER, *FLAGS])["dossiers"]] == [EXTRA]


def test_first_gather_reports_remaining_phrases_and_rejects_overspend(environment, capsys, monkeypatch):
    many = [f"first query {i}" for i in range(39)]
    monkeypatch.setattr(gather, "build_queries", lambda *a, **k: many)
    first = invoke(capsys, [*GATHER, "--max-queries", "39"])
    assert first["web_search"]["follow_up_capacity"] == 1
    invoke(capsys, [*GATHER, *FLAGS, "--follow-up", VARIANT], success=False)
    assert len(environment["queries"]) == 39
    second = invoke(capsys, [*GATHER, *FLAGS])
    assert second["web_search"]["follow_up_capacity"] == 0
    assert len(environment["queries"]) == 40


def test_a_search_without_web_cannot_silently_enable_web(environment, capsys, monkeypatch):
    first = invoke(capsys, [*GATHER, "--web-provider", "none"])
    assert first["web_search"]["follow_up_capacity"] == 0
    monkeypatch.setattr(gather, "prepare_search", lambda: pytest.fail("unexpected provider preparation"))
    assert invoke(capsys, [*GATHER, *FLAGS], success=False)["error"] == "invalid_input"
    assert not environment["queries"]


def test_invalid_saved_state_is_rejected_before_provider_start(environment, capsys, monkeypatch):
    invoke(capsys, GATHER)
    path = gather_metadata_path(SLUG)
    before = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setattr(gather, "prepare_search", lambda: pytest.fail("unexpected provider preparation"))
    for name in ("delivered", "new_only", "usable", "urls", "queries"):
        damaged = {**before, "follow_up_context": {**before["follow_up_context"], name: {}}}
        path.write_text(json.dumps(damaged), encoding="utf-8")
        assert invoke(capsys, [*GATHER, *FLAGS], success=False)["error"] == "invalid_input"
    for name in ("inspected", "sources", "identities", "open_identities", "web_search", "returned"):
        path.write_text(json.dumps({**before, name: None}), encoding="utf-8")
        assert invoke(capsys, [*GATHER, *FLAGS], success=False)["error"] == "invalid_input"
    assert environment["queries"] == [FIRST]


def test_follow_up_preserves_new_only_even_if_omitted(environment, capsys):
    from contextlib import closing

    from ultron.storage import ledger, scout_memory

    with closing(ledger.connect()) as conn:
        scout_memory.record_verdicts(conn, SLUG, "past", [{"identity_key": gather._identity(EXTRA), "verdict": "keep"}])
    invoke(capsys, [*GATHER, "--new-only"])
    more = invoke(capsys, [*GATHER, *FLAGS])
    assert not more["dossiers"] and more["inspected"]["skipped_memory"] == 1
    assert environment["requests"] == [EMPLOYER]


def test_follow_up_skips_boards_including_resolved_aliases(environment, capsys, monkeypatch):
    from toolkit_helpers import AGGREGATOR, POSTING

    invoke(capsys, GATHER)
    board = "https://boards.greenhouse.io/acme"
    environment["urls"] = [board, POSTING, AGGREGATOR]
    monkeypatch.setattr(gather, "known_resolutions", lambda: {AGGREGATOR: board + "other"})
    more = invoke(capsys, [*GATHER, *FLAGS])
    assert environment["requests"] == [EMPLOYER, POSTING]
    assert [row["url"] for row in more["dossiers"]] == [POSTING]


@pytest.mark.parametrize(("mode", "available", "provider"), [
    ("ddg_html", True, "ddg_html"), ("ddg", True, "ddg"), ("ddg", False, "ddg_html"),
])
def test_follow_up_never_repeats_a_phrase_on_a_second_provider(monkeypatch, mode, available, provider):
    from ultron.core.web_search import cascade

    calls = []

    def search(phrases, *, deadline):
        calls.append((phrases, deadline))
        return [], len(phrases)

    monkeypatch.setattr(cascade.ddgs_client, "available", lambda: available)
    monkeypatch.setattr(cascade.ddgs_client, "search", search)
    monkeypatch.setattr(cascade.ddg_html, "search", search)
    result = cascade.search_phrases([QUERY, VARIANT], mode, deadline=123)
    assert result.status == "unavailable" and result.provider_used == provider
    assert result.queries_run == 2 and calls == [([QUERY, VARIANT], 123)]
    with pytest.raises(ValueError):
        cascade.search_phrases([QUERY], "multi", deadline=123)


def test_local_pages_preserve_web_allowance_and_prevent_repeated_reads(environment, capsys):
    environment["urls"] = [EMPLOYER, EXTRA]
    environment["pages"] = {EXTRA: EMPLOYER_PAGE.replace("Example Org", "Cedar")}
    a = invoke(capsys, [*GATHER, "--limit", "1"])
    assert a["returned"] == 1 and a["inspected"]["ranked"] == 2
    before = environment["requests"].copy()
    environment["ready"] = False
    b = invoke(capsys, [*GATHER, "--more"])
    assert b["returned"] == 1 and b["requests"] == b["pending_open"] == 0
    assert {a["dossiers"][0]["url"], b["dossiers"][0]["url"]} == {EMPLOYER, EXTRA}
    assert environment["requests"] == before and environment["queries"] == [FIRST]
    environment["ready"] = True
    c = invoke(capsys, [*GATHER, *FLAGS])
    assert c["web_search"]["already_delivered"] == 2
    assert environment["requests"] == before and environment["queries"] == [FIRST, QUERY]
    assert invoke(capsys, [*GATHER, "--more"])["returned"] == 0
    invoke(capsys, [*GATHER, *FLAGS], success=False)


def test_follow_up_can_be_paged_once_and_respects_the_shortlist_cap(environment, capsys, monkeypatch):
    from ultron.toolkit import gather_more

    monkeypatch.setattr(gather_more, "MAX_ROWS", 3)
    invoke(capsys, GATHER)
    environment["urls"] = [EXTRA, EXTRA + "1", EXTRA + "2"]
    environment["pages"] = {url: EMPLOYER_PAGE.replace("Example Org", f"Other {n}")
                            for n, url in enumerate(environment["urls"])}
    early = invoke(capsys, [*GATHER, *FLAGS, "--limit", "1"])
    assert early["returned"] == 1 and early["inspected"]["ranked"] == 3
    more = invoke(capsys, [*GATHER, "--more"])
    assert more["returned"] == 1 and more["pending_open"] == 0
    assert early["dossiers"][0]["id"] != more["dossiers"][0]["id"]
    invoke(capsys, [*GATHER, *FLAGS], success=False)
    assert environment["queries"] == [FIRST, QUERY]
    assert len(environment["requests"]) == 4


def test_local_page_can_fill_the_shortlist_before_a_web_follow_up(environment, capsys, monkeypatch):
    from ultron.toolkit import gather_more

    monkeypatch.setattr(gather_more, "MAX_ROWS", 1)
    invoke(capsys, GATHER)
    assert invoke(capsys, [*GATHER, "--more", "--new-search"], success=False)["error"] == "invalid_input"
    assert "save" in invoke(capsys, [*GATHER, *FLAGS], success=False)["detail"]
    assert environment["queries"] == [FIRST]
