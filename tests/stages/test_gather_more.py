"""A local continuation preserves the evidence and scope of one interactive Quick search."""

from __future__ import annotations

import json
import time
from contextlib import closing

import pytest
from toolkit_helpers import EMPLOYER, cli, offline

from ultron.core.models import ExtractedJob
from ultron.profiles import store as profiles
from ultron.storage import ledger, scout_memory
from ultron.toolkit import gather, gather_more, gather_session, mcp_output, posting_cache
from ultron.toolkit.dossier import posting_dossier
from ultron.toolkit.evidence_cache import recent_gather_rows
from ultron.toolkit.gather_session import gather_metadata_path
from ultron.toolkit.inspect import cache_postings, cached_postings
from ultron.toolkit.mcp_server import call_tool
from ultron.toolkit.search import SourceDiscovery
from ultron.toolkit.shortlist import save_shortlist

SLUG = profiles.EXAMPLE_SLUG
GATHER = ("gather", "--profile", SLUG)


def source():
    rows = SourceDiscovery([], [], {}, set())
    for i in range(5):
        url = f"{EMPLOYER}-{i}"
        key = gather._identity(url)
        body = "Machine learning. " * 60
        job = ExtractedJob(title="Senior ML Engineer", company=f"Agency {i}", apply_url=url, domain="careers.example.org",
                           location="Spain", body_text=body)
        row = posting_dossier(job, key, "open")
        rows.dossiers.append({**row, "source": "web", "unverified_employer": True})
        rows.cache.append({"url": url, "identity_key": key, "source_type": "web_search",
                           "status": "open", "job": job.model_dump(mode="json"), "unverified_employer": True})
    return rows


@pytest.fixture
def postings(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    batch = source()
    monkeypatch.setattr(gather, "discover_sources", lambda *_a, **_kw: batch)
    return batch


def mcp(budgets, *, error=False, **kwargs):
    response = call_tool("gather_candidates", {"profile": SLUG, **kwargs}, budgets=budgets)
    assert response["isError"] == error
    text = response["content"][0]["text"]
    assert len(text.encode("utf-8")) <= mcp_output.MAX_INLINE_BYTES
    return json.loads(text)


def reserve():
    return gather_metadata_path(SLUG).with_name("gather_pending.json")


def test_only_delivered_mcp_postings_enter_the_cache_even_under_compaction(postings, monkeypatch):
    budgets = {}
    monkeypatch.setattr(mcp_output, "MAX_INLINE_BYTES", 1560)
    monkeypatch.setattr(posting_cache, "COMPACT_BYTES", 32_000)
    monkeypatch.setattr(gather_more, "MAX_PENDING_BYTES", 16_000)
    cache_postings(SLUG, [{"identity_key": "old", "job": {"body_text": "x" * 27_000}}])
    page = mcp(budgets, web_provider="none")
    assert page["truncated"] and page["dossiers_omitted"]
    seen = []
    sizes = []
    while True:
        seen.extend(d["id"] for d in page["dossiers"])
        assert len(set(seen)) == len(seen)
        cache = cached_postings(SLUG)
        assert set(cache) - {"old"} == set(seen)
        assert all(cache[key]["unverified_employer"] for key in seen)
        recent = recent_gather_rows(gather_metadata_path(SLUG), cache)
        assert {r["identity_key"] for r in recent.values()} == set(seen)
        sizes.append(len(seen))
        if not page.get("pending_open", True):
            break
        assert page["returned"] and len(seen) <= 5
        page = mcp(budgets, more=True, compact=True)
        assert page["requests"] == 0
    assert sizes[-1] == 5 and len(sizes) >= 3 and "old" not in cache
    assert not reserve().exists()


def test_expiry_seen_and_rejections_are_checked_again(postings):
    budgets = {}
    for row in postings.cache:
        if row["url"].endswith("-4"):
            row["feed_valid_through"] = "2001-01-01"
    first = mcp(budgets, limit=1, new_only=True, web_provider="none")
    assert first["dossiers"][0]["url"].endswith("-0")
    with closing(ledger.connect()) as conn:
        scout_memory.record_verdicts(conn, SLUG, "other", [
            {"identity_key": postings.cache[i]["identity_key"], "verdict": verdict}
            for i, verdict in [(1, "keep"), (2, "discard")]])
    extra = mcp(budgets, more=True, detail=True)
    job, = extra["dossiers"]
    assert job["url"].endswith("-3") and job["unverified_employer"]
    assert len(job["role_excerpt"]) > len(first["dossiers"][0]["role_excerpt"])
    assert extra["pending_open"] == 0
    assert not reserve().exists()


def test_empty_bodies_and_listed_rows_are_not_recoverable(postings, monkeypatch):
    monkeypatch.setattr(gather.gather_links, "target_plan", lambda *_a, **_kw: [])
    budgets = {}
    postings.cache[2]["job"]["body_text"] = ""
    postings.cache[3]["url"] += "-other"
    postings.dossiers[4]["status"] = "listed"
    postings.cache[4]["status"] = "listed"
    first = mcp(budgets, limit=1, web_provider="none")
    assert first["inspected"]["candidate_limit_omitted"] >= 3
    more = mcp(budgets, more=True)
    expected = {EMPLOYER + "-0", EMPLOYER + "-1"} - {first["dossiers"][0]["url"]}
    assert {row["url"] for row in more["dossiers"]} == expected


def test_more_wont_turn_into_a_search_or_reuse_another_session(postings, monkeypatch):
    budgets = {}
    mcp(budgets, web_provider="none", limit=1)
    monkeypatch.setattr(gather, "prepare_search", lambda: pytest.fail("unwanted search"))
    for kwargs in ({"new_only": True}, {"query": "more"}, {"follow_up": ["new"]}, {"allow_fallback": True},
                   {"max_queries": 2}, {"web_provider": "none"}):
        assert mcp(budgets, more=True, error=True, **kwargs)["error"] == "invalid_arguments"
    assert mcp({}, more=True, error=True)["error"] == "invalid_arguments"
    assert mcp(budgets, more="yes", error=True)["error"] == "invalid_arguments"
    assert mcp(budgets, more=True)["returned"] == 4


def test_page_does_not_restart_the_evidence_clock(postings, capsys, monkeypatch):
    cli(capsys, *GATHER, "--limit", "1", "--web-provider", "none")
    before = time.time()
    path = gather_metadata_path(SLUG)
    clock = json.loads(path.read_bytes())["gathered_at"]
    monkeypatch.setattr(time, "time", lambda: before + 850)
    assert cli(capsys, *GATHER, "--more", "--limit", "1")["pending_open"] == 3
    assert json.loads(path.read_bytes())["gathered_at"] == clock
    monkeypatch.setattr(time, "time", lambda: before + 901)
    from ultron.cli import main

    assert main([*GATHER, "--more"]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_input"
    assert not recent_gather_rows(path, cached_postings(SLUG))


@pytest.mark.parametrize("damage", ["profile", "checksum", "missing", "body", "size", "link", "inspect", "search", "saved"])
def test_stale_evidence_cannot_be_promoted(postings, monkeypatch, damage):
    budgets = {}
    first = mcp(budgets, limit=1, web_provider="none")
    path = gather_metadata_path(SLUG)
    assert reserve().exists()
    if damage == "profile":
        loader = profiles.load_search_profile
        monkeypatch.setattr(profiles, "load_search_profile", lambda slug: {**loader(slug), "changed": True})
    elif damage == "checksum":
        data = json.loads(path.read_bytes())
        data["page"]["cursor"] = 1
        path.write_text(json.dumps(data), encoding="utf-8")
    elif damage == "body":
        reserve().write_bytes(reserve().read_bytes().replace(b"Agency", b"Person"))
    elif damage == "size":
        monkeypatch.setattr(gather_session, "MAX_PENDING_BYTES", 200)
    elif damage == "link":
        monkeypatch.setattr(gather_session, "is_link", lambda candidate: candidate == reserve())
    elif damage == "missing":
        reserve().unlink()
    elif damage == "saved":
        saved = save_shortlist(SLUG, [{"id": first["dossiers"][0]["id"], "verdict": "unsure"}])
        assert saved["run_id"] and not reserve().exists()
    elif damage == "inspect":
        result = call_tool("inspect_jobs", {"profile": SLUG, "urls": [EMPLOYER]}, budgets=budgets)
        assert not result["isError"] and not reserve().exists()
    elif damage == "search":
        result = call_tool("search_jobs", {"profile": SLUG}, budgets=budgets)
        assert not result["isError"] and not reserve().exists()
    assert mcp(budgets, more=True, error=True)["error"] == "invalid_arguments"


def test_exhausted_shortlist_and_private_file_are_bounded(postings, monkeypatch):
    budgets = {}
    monkeypatch.setattr(gather_more, "MAX_ROWS", 3)
    mcp(budgets, limit=2, web_provider="none")
    assert mcp(budgets, more=True)["returned"] == 1
    assert mcp(budgets, more=True)["returned"] == 0
    monkeypatch.setattr(gather_more, "MAX_PENDING_BYTES", 10)
    mcp(budgets, limit=1, web_provider="none")
    assert not reserve().exists() and mcp(budgets, more=True)["returned"] == 0


def test_transport_rejection_keeps_the_next_dossier(postings, monkeypatch):
    budgets = {}
    mcp(budgets, limit=1, web_provider="none")
    with monkeypatch.context() as tiny:
        tiny.setattr(mcp_output, "MAX_INLINE_BYTES", 200)
        assert "does not fit" in mcp(budgets, more=True, error=True)["message"]
    assert mcp(budgets, more=True)["returned"] == 4


def test_more_excludes_conflicting_bodies_closures_and_tracking_aliases(postings, monkeypatch):
    earlier = postings.cache[2]
    postings.cache.append({**earlier, "job": {**earlier["job"], "body_text": "Different post."}})
    postings.cache.append({**postings.cache[3], "status": "closed"})
    inspect = gather.InspectionSession.inspect

    def read(self, *args, **kwargs):
        result = inspect(self, *args, **kwargs)
        alias = postings.cache[4]["url"] + "?utm_medium=ads"
        result.dossiers.append({"id": "old-route", "status": "closed", "url": alias})
        return result

    monkeypatch.setattr(gather.InspectionSession, "inspect", read)
    budgets = {}
    first = mcp(budgets, limit=1, web_provider="none")
    assert first["inspected"]["closed"] == 1
    assert [r["url"] for r in mcp(budgets, more=True)["dossiers"]] == [EMPLOYER + "-1"]


def test_a_competing_inspection_blocks_late_publication(postings, monkeypatch):
    def replace(*_args, **_kwargs):
        gather_session.discard_pending(SLUG)
        return postings

    monkeypatch.setattr(gather, "discover_sources", replace)
    budgets = {}
    assert mcp(budgets, limit=1, web_provider="none", error=True)["error"] == "invalid_arguments"
    assert not reserve().exists() and not cached_postings(SLUG)
    assert mcp(budgets, more=True, error=True)["error"] == "invalid_arguments"


def test_skip_one_large_body_when_later_readings_still_fit(postings, monkeypatch):
    monkeypatch.setattr(gather_more, "MAX_PENDING_BYTES", 25_000)
    postings.cache[1]["job"]["body_text"] = "Long job description. " * 1300
    budgets = {}
    mcp(budgets, limit=1, web_provider="none")
    assert [d["url"] for d in mcp(budgets, more=True)["dossiers"]] == [f"{EMPLOYER}-{i}" for i in (2, 3, 4)]
