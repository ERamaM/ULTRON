"""The Department for Education's official teaching job list has a bounded reader."""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from ultron.core.feeds.teaching_vacancies import HOST, SOURCE_ID, collect_teaching_vacancies
from ultron.infra.http_errors import RequestBudgetExceeded
from ultron.infra.net import HttpClient

API = f"https://{HOST}/api/v1/jobs.json"
SOURCE = {"url": API, "max_pages": 100}


def _job(number):
    return {
        "@type": "JobPosting", "url": f"https://{HOST}/jobs/job-{number}", "title": "Teacher of English",
        "description": "<p>Teach English and <strong>support learning.</strong></p>",
        "datePosted": "2026-03-04T11:00:00Z", "validThrough": "2026-04-04T10:00:00Z",
        "hiringOrganization": {"name": "Example School"},
        "jobLocation": [{"address": {"addressLocality": "York", "addressRegion": "North Yorkshire",
                                     "streetAddress": "School Road", "addressCountry": "GB"}}],
    }


def _client(handler, *, request_cap=20):
    return HttpClient(max_requests=request_cap, max_requests_per_host=20, transport=httpx.MockTransport(handler), resolver=lambda _host, _port: ["93.184.216.34"],
                      min_interval_per_host=0.0, sleep=lambda _delay: None)


def test_pagination_and_job_mapping_are_bounded():
    asked = []

    def reply(request):
        asked.append(str(request.url))
        page = int(parse_qs(urlsplit(str(request.url)).query).get("page", ["1"])[0])
        return httpx.Response(200, json={"data": [None, _job(page)], "links": {"next": f"{API}?page={page + 1}"}})

    rows, errors = collect_teaching_vacancies(_client(reply), SOURCE, 3)

    assert asked == [API, *(f"{API}?page={n}" for n in range(2, 21))]
    assert len(rows) == 20 and not errors
    first = rows[0]
    assert first["source"] == SOURCE_ID
    assert first["company_name"] == "Example School"
    assert first["description"] == "Teach English and support learning."
    assert first["location"] == "York, North Yorkshire, England"
    assert first["posted"] == "2026-03-04" and first["valid_through"] == "2026-04-04T10:00:00Z"


@pytest.mark.parametrize("next_page", [
    "https://example.test/api/v1/jobs.json?page=2", f"https://{HOST}/jobs/example?page=2",
    f"{API}?page=1", f"{API}?page=2&page=3",
])
def test_pagination_rejects_unexpected_urls_and_keeps_prior_rows(next_page):
    def reply(request):
        assert str(request.url) == API
        return httpx.Response(200, json={"data": [_job(1)], "links": {"next": next_page}})

    rows, errors = collect_teaching_vacancies(_client(reply), SOURCE, 3)
    assert len(rows) == 1
    assert errors == [{"url": API, "reason": "teaching_vacancies_invalid_paging"}]


def test_api_redirect_does_not_read_an_html_page():
    def reply(request):
        assert str(request.url) == API
        return httpx.Response(302, headers={"Location": f"https://{HOST}/jobs/example"})

    rows, errors = collect_teaching_vacancies(_client(reply), SOURCE, 3)
    assert not rows and errors == [{"url": API, "reason": "teaching_vacancies_api_error"}]


def test_bad_later_payload_leaves_completed_rows():
    def reply(request):
        if str(request.url) == API:
            return httpx.Response(200, json={"data": [_job(1)], "links": {"next": f"{API}?page=2"}})
        return httpx.Response(200, json={"data": "invalid"})

    rows, errors = collect_teaching_vacancies(_client(reply), SOURCE, 3)
    assert len(rows) == 1 and errors[0]["url"] == f"{API}?page=2"


def test_unusable_listings_do_not_become_rows():
    data = [_job(1) | {"url": "https://example.test/jobs/other"}, _job(2) | {"description": {}},
            _job(3) | {"title": None}, _job(4) | {"@type": "Organization"}, _job(5) | {"jobLocation": None}]
    rows, errors = collect_teaching_vacancies(_client(lambda _: httpx.Response(200, json={"data": data})), SOURCE, 3)
    assert len(rows) == 1 and not errors
    assert rows[0]["location"] == "England"


def test_budget_exhaustion_remains_visible_to_the_stage():
    client = _client(lambda _: pytest.fail("No request is admitted"), request_cap=0)
    with pytest.raises(RequestBudgetExceeded):
        collect_teaching_vacancies(client, SOURCE, 3)
