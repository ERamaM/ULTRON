"""Phenom job pages decide "open" by their embedded record, and ``inspect --check`` reads only what it is given."""

import json

import httpx
import pytest
from toolkit_helpers import DEAD_AGGREGATOR, EMPLOYER, POSTING, offline

from ultron.core.extractors.phenom import job_detail, phenom_job
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import inspect

SLUG = profiles.EXAMPLE_SLUG
LIVE = "https://jobs.example.com/global/en/job/20181"
REMOVED = "https://jobs.example.com/global/en/job/99999"
NOTICE = "<p>We're sorry, the job you are trying to apply for has been filled.</p>"
RECORD = {"title": "Supply Planner", "company": "Example Forwarding", "companyName": "", "location": "Monterrey, Mexico",
          "multi_location": [{"location": "Monterrey, Mexico"}, {"location": "Puebla, Mexico"}, "x"],
          "description": "<p>Plan supply for the region.</p>", "postedDate": "2026-12-16T00:00:00.000+0000",
          "remote": "On-site", "applyUrl": "https://jobs.example.com/apply"}


def _page(detail) -> str:
    return f'<html><body>{NOTICE}<script>phApp.ddo = {{"jobDetail": {json.dumps(detail)}, "x": 1}};</script></body></html>'


def _found(record) -> dict:
    return {"status": 200, "hits": 1, "data": {"job": record}}


@pytest.fixture
def requests(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    seen = []

    def respond(request):
        seen.append(str(request.url))
        if str(request.url) == LIVE:
            return httpx.Response(200, text=_page(_found(RECORD)))
        if str(request.url) == REMOVED:
            return httpx.Response(200, text=_page({"status": 200, "hits": 0, "data": {}}))
        from toolkit_helpers import handler
        return handler(request)

    http_factory.set_test_overrides(transport=httpx.MockTransport(respond), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    return seen


def test_the_hidden_filled_notice_does_not_close_a_live_posting(requests):
    result = inspect.inspect_jobs(SLUG, [LIVE, REMOVED], show_all=True)
    found = {d["url"]: d for d in result["dossiers"]}
    assert found[LIVE]["status"] == "open" and found[REMOVED]["status"] == "closed"
    assert (found[LIVE]["title"], found[LIVE]["company"]) == ("Supply Planner", "Example Forwarding")
    assert found[LIVE]["location"] == "Monterrey, Mexico | Puebla, Mexico" and found[LIVE]["posted"] == "2026-12-16"
    assert "filled" not in found[LIVE]["role_excerpt"]


@pytest.mark.parametrize("html", ["<html>no platform</html>", 'phApp "jobDetail": {broken', 'phApp "jobDetail": {"status": 500}'])
def test_other_pages_are_left_to_the_generic_reader(html):
    assert job_detail(html) is None


@pytest.mark.parametrize("detail", [_found({"title": "Planner"}), _found({"description": "x"}), _found("x"), {"data": []}])
def test_a_record_without_title_or_text_is_not_used(detail):
    assert phenom_job(detail, LIVE) is None


def test_a_check_lists_no_board_and_returns_no_excerpts(requests):
    result = inspect.inspect_jobs(SLUG, [POSTING, EMPLOYER, REMOVED], check=True)
    assert result["status"] == {"open": 2, "closed": 1}
    assert not any("via" in d or "role_excerpt" in d for d in result["dossiers"])
    assert not [url for url in requests if url.rstrip("/").endswith("/boards/acme/jobs")]


def test_a_check_does_not_look_for_the_company_of_an_unresolved_listing(requests):
    result = inspect.inspect_jobs(SLUG, [{"url": DEAD_AGGREGATOR, "company": "Acme"}], check=True)
    assert result["status"] == {"unresolved_aggregator": 1}
    assert not [url for url in requests if "greenhouse" in url]


def test_an_unreadable_page_keeps_the_facts_its_listing_gave():
    listed = {"identity_key": "a", "status": "listed", "job": {"title": "Planner"}}
    unread = {"identity_key": "a", "status": "unusable", "job": {"title": ""}}
    assert inspect.merge_cached_posting(unread, listed)["job"]["title"] == "Planner"
    assert inspect.merge_cached_posting({**unread, "status": "closed"}, listed)["status"] == "closed"


@pytest.mark.parametrize(("url", "text", "status"), [
    ("https://apply.workable.com/acme-care/j/ADCC98B15D", "Registered Nurse", "unusable"),
    ("https://apply.workable.com/acme-care/j/ADCC98B15D", "This job is no longer available.", "closed"),
    (LIVE, ("Job Details | Jobs. Skip to Content. Sign In. All Rights Reserved. Privacy Policy. Cookie Preferences. "
           "A site footer that is longer than the empty-page limit."), "unusable"),
])
def test_a_page_without_its_posting_is_not_reported_open(tmp_path, monkeypatch, url, text, status):
    offline(tmp_path, monkeypatch)
    page = f"<html><head><title>{text.split(' |')[0]}</title></head><body>{text}</body></html>"
    http_factory.set_test_overrides(transport=httpx.MockTransport(lambda _r: httpx.Response(200, text=page)),
                                    resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None,
                                    min_interval_per_host=0.0)
    assert inspect.inspect_jobs(SLUG, [url], check=True)["status"] == {status: 1}
