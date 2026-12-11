"""Teaching Vacancies discovery, evaluation admission and attribution use the official listing."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from ultron.cli import main
from ultron.core.feeds.attribution import OPEN_GOVERNMENT_LICENCE, TEACHING_VACANCIES_CREDIT, licence_url
from ultron.core.feeds.teaching_vacancies import HOST, SOURCE_ID
from ultron.exports.html_report import render_html
from ultron.exports.xlsx import export_run_to_excel
from ultron.profiles import store as profiles
from ultron.stages import feeds, http_factory
from ultron.stages.feed_sources import load_sources, source_matches_profile
from ultron.stages.filter import allows_outside_allowlist
from ultron.storage import runs

POSTING = f"https://{HOST}/jobs/teacher-of-mathematics"
EXPIRED = f"https://{HOST}/jobs/teacher-of-mathematics-expired"


def _source():
    return next(source for source in load_sources() if source["id"] == SOURCE_ID)


def _run(preferred, monkeypatch, handler):
    source = _source()
    monkeypatch.setattr(feeds, "load_sources", lambda: [source])
    monkeypatch.setattr(feeds, "_role_search_batches", lambda *args: iter(()))
    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda delay: None, min_interval_per_host=0.0)
    profiles.install_example()
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    profile["criteria"] = {
        "target_titles": ["Teacher of Mathematics"], "role_focus_terms": ["teacher of mathematics", "teacher"],
        "seniority": {"required": False}, "remote_policy": {"required": "any"},
        "location_scope": {"preferred": preferred},
    }
    profile.pop("vocabulary_pack", None)
    profiles.save_profile(profile, force=True)
    return runs.new_run(profiles.EXAMPLE_SLUG, "balanced")


def _posting(url, deadline):
    return {
        "@type": "JobPosting", "url": url, "title": "Teacher of Mathematics",
        "hiringOrganization": {"name": "Example Secondary School"},
        "description": "<p>Teach mathematics and help pupils develop their problem-solving skills.</p>"
                       "<p>Plan lessons, assess progress and work with the mathematics department.</p>",
        "jobLocation": {"address": {"addressLocality": "York", "addressRegion": "North Yorkshire"}},
        "datePosted": datetime.now(UTC).date().isoformat(), "validThrough": deadline,
    }


@pytest.mark.parametrize(("places", "matches"), [
    (["United Kingdom"], True), (["England"], True), (["York, UK"], True), (["Remote UK"], True),
    (["New England"], False), (["Wales"], False), (["Scotland"], False), (["Europe"], False), ([], False),
])
def test_teaching_feed_needs_an_explicit_uk_or_england_preference(places, matches):
    assert source_matches_profile(_source(), {"location_scope": {"preferred": places}}) is matches


def test_a_non_uk_run_skips_the_official_endpoint(monkeypatch):
    run = _run(["Spain"], monkeypatch, lambda _: pytest.fail("Feed made an HTTP request outside its scope"))
    result = feeds.discover_feeds(run)
    assert result["sources_skipped"] == 1 and result["candidates"] == 0


def test_the_uk_feed_reaches_filter_and_exports_with_licence_without_scraping(monkeypatch, capsys):
    requests = []

    def reply(request):
        requests.append(str(request.url))
        assert request.url.path == "/api/v1/jobs.json"
        return httpx.Response(200, json={"data": [_posting(POSTING, "2999-01-01"), _posting(EXPIRED, "2020-01-01")]})

    run = _run(["United Kingdom"], monkeypatch, reply)
    assert main(["discover", "feeds", "--run", run]) == 0
    discovered = json.loads(capsys.readouterr().out)
    assert discovered["candidates"] == 2 and discovered["company_hints"] == 0
    assert main(["fetch", "--run", run]) == 0
    capsys.readouterr()
    path = runs.run_dir(run)
    by_url = {row["job"]["apply_url"]: row for row in runs.read_jsonl(path / "postings.jsonl")}
    fresh = by_url[POSTING]
    assert fresh["job"]["location"] == "York, North Yorkshire, England"
    assert fresh["job"]["apply_available"] and fresh["job"]["posting_date_verified"]
    assert fresh["candidate"]["listing_url"] == POSTING
    assert fresh["candidate"]["source_label"] == TEACHING_VACANCIES_CREDIT
    assert "feed_valid_through" not in fresh["candidate"]
    assert not fresh["ats_fingerprint"] and allows_outside_allowlist(fresh)
    web = dict(fresh, candidate=dict(fresh["candidate"], source_type="web_search"))
    assert not allows_outside_allowlist(web)
    expired = by_url[EXPIRED]["job"]
    assert expired["valid_through_expired"] and not expired["apply_available"]
    assert main(["filter", "--run", run]) == 0
    capsys.readouterr()
    discarded = {row["apply_url"]: row["reason"] for row in runs.read_jsonl(path / "discarded.jsonl")}
    assert discarded == {EXPIRED: "expired_or_closed"}
    eligible = runs.read_jsonl(path / "kept.jsonl") + runs.read_jsonl(path / "ambiguous.jsonl")
    assert [row["job"]["apply_url"] for row in eligible] == [POSTING]
    assert main(["finalize", "--run", run]) == 0
    capsys.readouterr()
    results = json.loads((path / "results.json").read_text(encoding="utf-8"))
    assert len(results["rows"]) == 1
    assert results["rows"][0]["source_licence_url"] == licence_url(POSTING)
    markdown = (path / "results.md").read_text(encoding="utf-8")
    html = render_html(runs.load_run(run), results, [])
    for rendered in (markdown, html):
        assert TEACHING_VACANCIES_CREDIT in rendered
        assert OPEN_GOVERNMENT_LICENCE in rendered and licence_url(POSTING) in rendered
    openpyxl = pytest.importorskip("openpyxl")
    workbook = openpyxl.load_workbook(export_run_to_excel(run))
    roles = workbook["Roles (1)"]
    columns = {cell.value: cell.column for cell in roles[1]}
    assert roles.cell(2, columns["Source"]).value == TEACHING_VACANCIES_CREDIT
    assert roles.cell(2, columns["Source Licence (OGL v3.0)"]).hyperlink.target == licence_url(POSTING)
    assert requests == [_source()["url"]]
