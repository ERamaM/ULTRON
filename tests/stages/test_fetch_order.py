"""``fetch`` reads the profile's role family first, so a ``max_pages`` cap drops the least relevant candidates."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ultron import seeds
from ultron.core.models import CandidateUrl
from ultron.core.presets import PRESETS
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.fetch import fetch
from ultron.stages.fetch_order import fetch_lane, fetch_order, listed_title, round_robin
from ultron.storage import runs

PAGE = (Path(__file__).resolve().parents[1] / "fixtures" / "pages" / "greenhouse_job.html").read_text(encoding="utf-8")


def _candidate(board: str, i: int, title: str = "", *, hit_title: str = "") -> CandidateUrl:
    url = f"https://boards.greenhouse.io/{board}/jobs/{i}"
    return CandidateUrl(query_id=f"greenhouse:{board}", query="", source_url=url, normalized_url=url,
                        domain="boards.greenhouse.io", source_type="ats_api", source_key=f"greenhouse:{board}",
                        ats_title=title, hit_title=hit_title)


def _ids(items) -> list[str]:
    return [item[1] for item in items]


def test_family_titles_come_first_and_each_tier_takes_turns_by_lane():
    items = [
        (_candidate("a", 1, "Office Manager"), "a1"), (_candidate("a", 2, "Finance Manager"), "a2"),
        (_candidate("a", 3, "Finance Analyst"), "a3"), (_candidate("b", 1, "Finance Lead"), "b1"),
        (_candidate("b", 2, "Recruiter"), "b2"), (_candidate("c", 1), "c1"),
    ]
    order = fetch_order(items, lambda title: "finance" in title.lower())
    assert _ids(order) == ["a2", "b1", "a3", "a1", "b2", "c1"]


def test_without_any_family_title_the_order_is_the_plain_round_robin():
    items = [(_candidate("a", 1, "x"), "a1"), (_candidate("a", 2, "y"), "a2"), (_candidate("b", 1, "z"), "b1")]
    assert fetch_order(items, lambda title: False) == round_robin(items) and _ids(round_robin(items)) == ["a1", "b1", "a2"]


def test_the_listed_title_falls_back_to_the_search_hit_title_and_lanes_split_web_queries():
    assert listed_title(_candidate("a", 1, hit_title=" Finance Manager ")) == "Finance Manager"
    assert listed_title(_candidate("a", 1)) == ""
    web = CandidateUrl(query_id="web:1", query="  Finance  Manager ", source_url="https://x.example/1",
                       normalized_url="https://x.example/1", domain="x.example", source_type="web_search",
                       source_key="web_search")
    assert fetch_lane(web) == "web_search:finance manager"
    assert fetch_lane(web.model_copy(update={"query": ""})) == "web_search"
    assert fetch_lane(_candidate("a", 1)) == "greenhouse:a"


def test_balanced_reads_more_pages_and_the_client_budget_still_covers_them():
    balanced = PRESETS["balanced"]
    assert balanced["max_pages"] == 1000 and PRESETS["deep"]["max_pages"] >= balanced["max_pages"]
    run = {"settings": dict(balanced)}
    client = http_factory.client_for_run(run, transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert client.max_requests == balanced["max_pages"] + balanced["max_seeds_per_run"] * 2


@pytest.fixture
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


@pytest.mark.usefixtures("_no_packs")
def test_a_capped_fetch_keeps_the_family_titles_and_caps_the_others():
    profiles.install_example()  # an ML engineering profile
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=PAGE)), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0, max_requests=10_000,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    run["settings"]["max_pages"] = 2
    runs._write_run(run_id, run)
    d = runs.run_dir(run_id)
    runs.write_jsonl(d / "candidates.jsonl", [
        _candidate("a", 1, "Office Manager"), _candidate("a", 2, "Senior Machine Learning Engineer"),
        _candidate("b", 1, "Accounts Payable Clerk"), _candidate("b", 2, "Senior ML Engineer"),
    ])
    runs.mark_stage(run_id, "discover_ats")
    assert fetch(run_id)["capped"] == 2
    capped = [row["url"] for row in runs.read_jsonl(d / "fetch_capped.jsonl")]
    assert capped == ["https://boards.greenhouse.io/a/jobs/1", "https://boards.greenhouse.io/b/jobs/1"]
