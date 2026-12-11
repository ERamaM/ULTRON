from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ultron.core.feeds import collectors, parsers, urls
from ultron.infra.http_errors import RequestBudgetExceeded

FEEDS = Path(__file__).resolve().parents[1] / "fixtures" / "feeds"
pytestmark = pytest.mark.usefixtures("fixed_hn_datetime")


def _hn_hit(item: str, *, month: int = 12, day: int = 1, title: str = "Ask HN: Who is hiring?",
            author: str = "whoishiring") -> dict:
    return {"objectID": item, "title": title, "author": author,
            "created_at_i": int(datetime(2026, month, day, 16, tzinfo=UTC).timestamp())}


class FakeClient:
    """Stands in for HttpClient: responses are served in order (dict/list for json, str for text)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requested: list[str] = []

    def _next(self, url):
        self.requested.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def request_json(self, url, method="GET", json_body=None, timeout=None):
        return self._next(url)

    def request_text(self, url, timeout=None):
        return self._next(url)


def test_collectors_parse_json_and_paginate():
    c = FakeClient(
        {"data": [{"title": "ML Engineer", "url": "https://a/jobs/1"}], "links": {"next": "next"}},
        {"data": [{"title": "Data Engineer", "url": "https://a/jobs/2"}], "links": {}},
    )
    rows, discards = collectors.collect_arbeitnow_urls(1, 2, api_url="https://a/api", request_json=c.request_json)
    assert len(rows) == 2 and not discards and c.requested == ["https://a/api", "next"]

    himalayas = FakeClient({"jobs": [{"title": "H", "company": {"name": "Acme"}, "url": "https://h/jobs"}]})
    rows, _ = collectors.collect_himalayas_urls(1, 1, api_url="u", request_json=himalayas.request_json)
    assert rows[0]["company_name"] == "Acme"
    remotive = FakeClient({"jobs": [{"title": "R", "company_name": "Beta", "url": "https://r/jobs", "description": "remote"}]})
    assert collectors.collect_remotive_urls(1, api_url="u", request_json=remotive.request_json)[0][0]["description"] == "remote"
    jobicy = FakeClient({"jobs": [{"jobTitle": "J", "companyName": "Delta", "url": "https://j/jobs"}]})
    assert collectors.collect_jobicy_api_urls(1, api_url="u", request_json=jobicy.request_json)[0][0]["source"] == "jobicy_api"
    okok = FakeClient([{"position": "R", "company": "Eps", "url": "https://o/jobs"}])
    assert collectors.collect_remoteok_urls(1, api_url="u", request_json=okok.request_json)[0][0]["source"] == "remoteok"
    muse = FakeClient(
        {"results": [{"name": "M", "company": {"name": "Zeta"}, "refs": {"landing_page": "https://m/jobs"}}], "page_count": 1}
    )
    assert collectors.collect_themuse_urls(1, 1, api_url="u", request_json=muse.request_json)[0][0]["company_name"] == "Zeta"


def test_collectors_parse_rss_markdown_hn_and_html():
    rss = "<rss><channel><item><title>Engineer at Acme</title><guid>https://acme/jobs</guid></item></channel></rss>"
    atom = (FEEDS / "atom.xml").read_text(encoding="utf-8")
    c = FakeClient(rss, atom, "| [Acme](https://acme.example/jobs) |")
    first = collectors.collect_rss_urls("https://rss", "rss", 1, max_items=5, request_text=c.request_text)
    assert first[0][0]["company_name"] == "Acme"
    second = collectors.collect_rss_urls("https://atom", "atom", 1, max_items=5, request_text=c.request_text)
    assert second[0][0]["company_name"] == "Beta"
    github = collectors.collect_github_awesome_companies(1, url="u", request_text=c.request_text)
    assert github[0][0]["company_name"] == "Acme"
    hn = FakeClient({"hits": [_hn_hit("123")]},
                    {"children": [{"text": "Beta | Engineer | Remote | https://beta.example/jobs"}]})
    rows, _ = collectors.collect_hn_who_is_hiring(
        1, max_comments=5, request_json=hn.request_json, search_url="https://hn/search", items_url="https://hn/items/"
    )
    assert rows[0]["company_name"] == "Beta" and rows[0]["url"] == "https://beta.example/jobs"
    assert hn.requested[1] == "https://hn/items/123"
    html = FakeClient("<main><li>Acme Corp</li></main>", "", "")
    top = collectors.collect_weworkremotely_top_company_hints(1, urls=("u",), max_companies=5, request_text=html.request_text)
    assert top[0][0]["company_name"] == "Acme Corp"
    assert collectors.collect_remote_es_company_hints(1, url="u", request_text=html.request_text)[0] == []
    assert collectors.collect_remotifyeurope_company_hints(1, url="u", request_text=html.request_text)[0] == []


def test_collector_failure_becomes_discard_but_budget_propagates():
    rows, discards = collectors.collect_remotive_urls(
        1, api_url="https://r/api", request_json=FakeClient(RuntimeError("boom")).request_json
    )
    assert rows == [] and discards[0]["detail"].startswith("remotive:")
    budget = FakeClient(RequestBudgetExceeded("x", scope="global"))
    with pytest.raises(RequestBudgetExceeded):
        collectors.collect_remotive_urls(1, api_url="u", request_json=budget.request_json)


def test_parsers_edge_cases():
    assert parsers.split_title_company("Acme: ML Engineer", "weworkremotely") == ("ML Engineer", "Acme")
    assert parsers.split_title_company("ML Engineer at Acme", "x") == ("ML Engineer", "Acme")
    assert parsers.split_title_company("", "x") == ("", "")
    assert parsers.rows_from_rss_payload("not xml", "x") == []
    assert parsers.rows_from_remoteok_payload({}) == []
    assert parsers.rows_from_themuse_payload([]) == ([], None)
    entries = parsers.extract_company_entries_from_remote_es_markdown((FEEDS / "remote_es.md").read_text(encoding="utf-8"))
    assert entries == [("Acme Corp", "https://boards.greenhouse.io/acmecorp"), ("Nimbus", "https://nimbus.example/careers")]


def test_weworkremotely_top_extracts_company_spans_and_ignores_nav():
    html = (
        "<header><nav><a href='/categories/programming'>Programming</a><a href='/jobs'>Find Jobs</a></nav></header>"
        "<main><a href='/company/lumenalta'><span class='rank'>1</span><span class='company'>Lumenalta</span>"
        "<span class='job-count'>Jobs Posted: 573</span></a>"
        "<a href='/company/toptal'><span class='company'>Toptal</span></a></main>"
        "<footer><a href='/design'>All Design Jobs</a></footer>"
    )
    assert parsers.extract_company_names_from_weworkremotely_top_html(html) == ["Lumenalta", "Toptal"]
    html = (FEEDS / "remotifyeurope.html").read_text(encoding="utf-8")
    assert parsers.extract_company_names_from_remotifyeurope_html(html, ["germany", "spain"]) == ["Contoso"]


def test_url_utils_and_page_links():
    wrapped = "https://x/r?url=https%3A%2F%2Fboards.greenhouse.io%2Facme%2Fjobs%2F1"
    assert urls.candidate_urls_from_row({"url": wrapped}) == [wrapped, "https://boards.greenhouse.io/acme/jobs/1"]
    assert urls.looks_like_company_jobs_url("https://acme.example/careers")
    assert not urls.looks_like_company_jobs_url("https://remotive.com/jobs")

    class Client:
        def get_text(self, url):
            return 200, url, '<a href="https://boards.greenhouse.io/acme/jobs/1">r</a><meta content="https://acme.example/jobs">'

    links = urls.fetch_page_links("https://acme.example/careers", 1, client=Client())
    assert "https://boards.greenhouse.io/acme/jobs/1" in links and "https://acme.example/jobs" in links


def test_arbeitnow_null_next_link_stops_pagination():
    c = FakeClient({"data": [{"title": "ML Engineer", "url": "https://a/jobs/1"}], "links": {"next": None}})
    rows, discards = collectors.collect_arbeitnow_urls(1, 3, api_url="https://a/api", request_json=c.request_json)
    assert len(rows) == 1 and discards == [] and c.requested == ["https://a/api"]


def test_himalayas_continues_after_a_full_page_with_a_skipped_row():
    jobs = [{"title": "Engineer", "url": f"https://example.com/jobs/{i}"} for i in range(49)]
    client = FakeClient({"jobs": [*jobs, {}]}, {"jobs": [{"title": "Second page", "url": "https://example.com/jobs/50"}]})
    rows, discards = collectors.collect_himalayas_urls(
        1, 3, api_url="https://himalayas.app/jobs/api", request_json=client.request_json,
    )
    assert not discards
    assert len(client.requested) == 2 and client.requested[1].endswith("offset=50")
    assert rows[-1]["title"] == "Second page"


def test_redirect_preserves_the_destinations_encoded_query_value():
    from urllib.parse import urlencode

    target = "https://example.com/jobs/1?req=team%26level"
    wrapper = "https://feed.example/jobs?" + urlencode({"url": target})

    class Client:
        def get_text(self, url):
            return 200, url, f'<a href="{wrapper}">Employer</a>'

    assert urls.candidate_urls_from_row({"url": wrapper}) == [wrapper, target]
    assert target in urls.fetch_page_links("https://feed.example", 1, client=Client())


def test_invalid_feed_link_does_not_hide_valid_sibling_links():
    valid = "https://boards.greenhouse.io/acme/jobs/1"
    assert valid in urls.candidate_urls_from_row({"url": valid, "description": "Apply via https://[invalid.example/path"})



@pytest.mark.parametrize("continuation", ["next_link", "redirect"])
def test_arbeitnow_keeps_earlier_rows_and_scopes_continuations(continuation):
    import httpx

    from ultron.infra.net import HttpClient

    api = "https://feed.example/api"
    outside = "https://other.example/page"
    requests = []

    def handler(request):
        requests.append(str(request.url))
        if request.url.host != "feed.example":
            return httpx.Response(200, json={"data": []})
        if request.url.path == "/api":
            return httpx.Response(200, json={
                "data": [{"title": "First"}],
                "links": {"next": "https://feed.example/page2"},
            })
        if request.url.path == "/page2":
            next_url = outside if continuation == "next_link" else "https://feed.example/page3"
            return httpx.Response(200, json={"data": [{"title": "Second"}], "links": {"next": next_url}})
        return httpx.Response(302, headers={"Location": outside})

    client = HttpClient(max_requests=10, max_requests_per_host=10, transport=httpx.MockTransport(handler),
                        resolver=lambda h, p: ["93.184.216.34"], min_interval_per_host=0)
    rows, discards = collectors.COLLECTORS["arbeitnow"](client, {"url": api}, 1)
    assert [row["title"] for row in rows] == ["First", "Second"]
    assert outside not in requests
    assert discards


def _hn_rows(search: object, text: str = "Acme | Senior Data Engineer | Remote (EU) | Full-time") -> list[dict]:
    client = FakeClient(search, {"children": [{"text": text}]})
    rows, _ = collectors.collect_hn_who_is_hiring(
        1, max_comments=5, request_json=client.request_json, search_url="https://hn/search", items_url="https://hn/items/"
    )
    return rows


@pytest.mark.parametrize(("headline", "title"), [
    ("Acme | Senior Data Engineer | Remote (EU) | Full-time", "Senior Data Engineer"),
    ("Acme | REMOTE | ML Engineer", "ML Engineer"),
    ("Acme | Remote Sensing Engineer | Paris", "Remote Sensing Engineer"),
    ("Acme", ""),
])
def test_hn_rows_take_the_role_field_as_title(headline, title):
    rows = _hn_rows({"hits": [_hn_hit("9")]}, text=headline)
    assert rows[0]["title"] == title
    assert rows[0]["headline"] == headline


def test_hn_search_skips_hits_that_are_not_a_hiring_thread():
    search = {"hits": ["junk", _hn_hit("1", title="Ask HN: Who wants to be hired?"), _hn_hit("2")]}
    client = FakeClient(search, {"children": [{"text": "Acme | Engineer"}]})
    collectors.collect_hn_who_is_hiring(
        1, max_comments=5, request_json=client.request_json, search_url="https://hn/search", items_url="https://hn/items/"
    )
    assert client.requested[1] == "https://hn/items/2"
    assert _hn_rows({"hits": ["junk"]}) == []


def test_hn_items_are_from_the_latest_hiring_thread_in_the_current_month():
    hits = [
        _hn_hit("1", month=11), _hn_hit("2"), _hn_hit("3", day=2),
        _hn_hit("4", day=4, author="other"), _hn_hit("5", day=20),
    ]
    client = FakeClient({"hits": hits}, {"children": [{"text": "Acme | Engineer"}]})
    collectors.collect_hn_who_is_hiring(
        1, max_comments=5, request_json=client.request_json, search_url="https://hn/search", items_url="https://hn/items/"
    )
    assert client.requested == ["https://hn/search", "https://hn/items/3"]


def test_hn_does_not_fetch_items_without_a_current_edition():
    valid = _hn_hit("2")
    client = FakeClient({"hits": [
        _hn_hit("1", month=11),
        {**valid, "created_at_i": "unknown"},
        {**valid, "objectID": "unknown-item"},
        _hn_hit("3", author="other"),
        _hn_hit("4", day=20),
    ]}, {"children": []})
    assert collectors.collect_hn_who_is_hiring(
        1, max_comments=5, request_json=client.request_json, search_url="https://hn/search", items_url="https://hn/items/"
    ) == ([], [])
    assert client.requested == ["https://hn/search"]


def test_text_links_restore_json_url_delimiters_and_keep_balanced_parentheses():
    embedded = r'{"job":"https:\/\/careers.example\/jobs\/engineer-(all)\u003flevel=mid\u0026id=2"}'
    expected = "https://careers.example/jobs/engineer-(all)?level=mid&id=2"
    assert urls.extract_urls_from_text(embedded) == [expected]
    path_url = "https://careers.example/jobs/engineer-(all)"
    assert urls.candidate_urls_from_row({"url": path_url}) == [path_url]
    assert urls.candidate_urls_from_row({"description": f"Apply here ({path_url})."}) == [path_url]
