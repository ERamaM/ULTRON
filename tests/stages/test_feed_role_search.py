"""discover feeds also asks the keyless role-search APIs for the profile's own role, narrowed to its home country."""

from __future__ import annotations

import json

import httpx
import pytest

from ultron import seeds
from ultron.core.feeds.role_search import SOURCES
from ultron.core.rules.geography import profile_home_country
from ultron.profiles import store as profiles
from ultron.stages import feeds as feeds_stage
from ultron.stages import http_factory
from ultron.stages.feeds import discover_feeds
from ultron.storage import runs

GREENHOUSE_LINK = "https://job-boards.greenhouse.io/examplecorp/jobs/4948471101"
HIMALAYAS_SEARCH = {"jobs": [
    {"title": "Senior Machine Learning Engineer", "companyName": "Examplecorp", "applicationLink": GREENHOUSE_LINK,
     "locationRestrictions": ["Spain", "Portugal"], "excerpt": "Build LLM evaluation services."},
    {"title": "Account Executive", "companyName": "Salesco", "applicationLink": "https://jobs.lever.co/salesco/1",
     "locationRestrictions": ["Spain"], "excerpt": "Close deals."},
]}


@pytest.fixture(autouse=True)
def _no_feeds(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    monkeypatch.setattr("ultron.stages.feeds.load_sources", list)  # only the role-search APIs answer


def _discover(handler) -> tuple[dict, list[dict], str]:
    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep")
    out = discover_feeds(run_id)
    folder = runs.run_dir(run_id)
    errors = (folder / "feed_errors.jsonl").read_text(encoding="utf-8")
    return out, runs.read_jsonl(folder / "candidates.jsonl"), errors


def test_a_himalayas_role_search_hit_becomes_a_candidate_and_a_seed():
    asked: list[httpx.URL] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request.url)
        if request.url.host == "himalayas.app":
            return httpx.Response(200, json=HIMALAYAS_SEARCH)
        return httpx.Response(200, json={"jobs": []})

    out, candidates, _errors = _discover(handler)
    himalayas = [url for url in asked if url.host == "himalayas.app"]
    assert himalayas and all(url.params.get("country") == "spain" for url in himalayas)
    assert all("senior" not in url.params.get("q", "").lower() for url in himalayas)  # seniority is not sent
    assert [row["source_url"] for row in candidates] == [GREENHOUSE_LINK]  # the sales role fails the prefilter
    assert candidates[0]["source_type"] == "feed:role_himalayas"
    assert out["seeds_added"] == 1
    assert {"remotive.com", "jobicy.com"} <= {url.host for url in asked}  # every keyless source is asked
    assert not {"api.adzuna.com", "www.reed.co.uk"} & {url.host for url in asked}  # keyed ones need keys


def test_a_failing_role_search_is_recorded_and_does_not_stop_the_others():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "remotive.com":
            return httpx.Response(500)
        if request.url.host == "himalayas.app":
            return httpx.Response(200, json=HIMALAYAS_SEARCH)
        return httpx.Response(200, json={"jobs": []})

    out, candidates, errors = _discover(handler)
    assert [row["source_url"] for row in candidates] == [GREENHOUSE_LINK]
    assert any(json.loads(line)["source"] == "role_remotive" for line in errors.splitlines())
    assert out["sources_failed"] == 1


@pytest.mark.parametrize(("preferred", "expected"), [
    (["Spain", "Remote EU"], "spain"),
    (["Remote EU", "Germany"], "germany"),
    (["Dublin"], None),  # a city only: no country to filter by
    (["Remote LATAM"], None),
])
def test_the_home_country_is_the_first_single_country_named(preferred, expected):
    assert profile_home_country({"location_scope": {"preferred": preferred}}) == expected


def test_only_himalayas_takes_the_country_filter():
    by_name = {source.name: source for source in SOURCES}
    assert "country=spain" in by_name["himalayas"].build("ML Engineer", "spain").url
    assert "country=" not in by_name["himalayas"].build("ML Engineer", "").url
    assert "spain" not in by_name["remotive"].build("ML Engineer", "spain").url


def test_companies_a_role_search_answered_are_verified_first():
    himalayas = {"jobs": [{"title": "Senior Machine Learning Engineer", "companyName": "Rolematch",
                           "applicationLink": "https://himalayas.app/companies/rolematch/jobs/ml",
                           "locationRestrictions": ["Spain"]}]}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=himalayas if request.url.host == "himalayas.app" else {"jobs": []})

    feed_rows = [{"title": f"Senior Machine Learning Engineer {i}", "company_name": "Busyco", "location": "Remote EU",
                  "url": f"https://www.arbeitnow.com/jobs/busyco-{i}"} for i in range(3)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("ultron.stages.feeds.load_sources", lambda: [{"id": "static", "parser": "static"}])
        patch.setitem(feeds_stage.COLLECTORS, "static", lambda client, source, timeout: (feed_rows, []))
        profiles.install_example()
        http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                        sleep=lambda s: None, min_interval_per_host=0.0)
        run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep")
        discover_feeds(run_id)
    proposals = runs.read_jsonl(runs.run_dir(run_id) / "seed_proposals_from_feeds.jsonl")
    assert [row["company"] for row in proposals][:2] == ["Rolematch", "Busyco"]  # 1 role hit beats 3 feed rows
