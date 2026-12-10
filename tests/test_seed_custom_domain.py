"""Employer-hosted ATS boards: a careers page on the employer's own host that a supported vendor serves."""

from __future__ import annotations

from urllib.parse import urlsplit

import httpx

from ultron.infra.net import HttpClient
from ultron.seeds import PageHops, Proposal, stored_seed, verify_proposal
from ultron.seeds.custom_domain import (
    board_slugs,
    embedded_board_guesses,
    embedded_vendors,
    page_posting_urls,
    served_vendors,
    serves_page_posting,
)

RECRUITEE_PAGE = (
    '<html><head><link rel="icon" href="https://careers.recruiteecdn.com/image/upload/i.png"></head><body>'
    '<a href="/o/engineer">Engineer</a><a href="https://other.example/o/x">x</a></body></html>'
)
TEAMTAILOR_PAGE = (
    '<html><head><script src="https://assets-aws.teamtailor-cdn.com/a.js"></script></head>'
    "<body><h1>Engineer</h1></body></html>"
)


def make_client(handler):
    return HttpClient(max_requests=300, max_requests_per_host=300, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None)


def offers(*urls: str, company: str = "Acme") -> dict:
    return {"offers": [{"title": f"Job {i}", "careers_url": url, "company_name": company}
                       for i, url in enumerate(urls)]}


def rss(*links: str) -> str:
    items = "".join(f"<item><title>Engineer</title><link>{link}</link></item>" for link in links)
    return f'<?xml version="1.0"?><rss version="2.0"><channel><title>Jobs</title>{items}</channel></rss>'


def serve(pages: dict[str, str], api: dict[str, object], seen: list[str] | None = None):
    """Serve ``pages`` (url -> HTML) and vendor ``api`` responses (url -> JSON dict or RSS text); 404 elsewhere."""

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if seen is not None:
            seen.append(url)
        if url in pages:
            return httpx.Response(200, text=pages[url], headers={"content-type": "text/html"})
        body = api.get(url)
        if isinstance(body, dict):
            return httpx.Response(200, json=body)
        if isinstance(body, str):
            return httpx.Response(200, text=body, headers={"content-type": "application/rss+xml"})
        return httpx.Response(404)

    return handler


def test_recruitee_board_served_on_the_employer_subdomain_is_confirmed():
    client = make_client(serve({"https://jobs.acme.example/": RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": offers("https://jobs.acme.example/o/engineer")}))
    res = verify_proposal(Proposal("Acme", domain="acme.example", careers_url="https://jobs.acme.example/"),
                          client=client, timeout=5)
    assert res.status == "verified" and (res.seed.ats, res.seed.board_identifier) == ("recruitee", "acme")
    assert res.seed.verification["method"] == "company_page"
    assert res.seed.source_url == "https://jobs.acme.example/"


def test_teamtailor_posting_page_on_the_employer_subdomain_is_confirmed():
    url = "https://careers.acme.example/jobs/123-engineer"
    client = make_client(serve({url: TEAMTAILOR_PAGE},
                               {"https://acme.teamtailor.com/jobs.rss": rss(url, "https://careers.acme.example/jobs/9-x")}))
    res = verify_proposal(Proposal("Acme", careers_url=url), client=client, timeout=5)
    assert res.status == "verified" and (res.seed.ats, res.seed.board_identifier) == ("teamtailor", "acme")
    assert res.seed.verification["method"] == "company_page"


def test_board_whose_postings_live_on_another_host_is_not_confirmed_nor_stored():
    client = make_client(serve({"https://jobs.acme.example/": RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": offers("https://acme.recruitee.com/o/engineer")}))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.status == "unresolved" and res.reason == "no_board_found" and res.seed is None


def test_board_listing_same_host_postings_the_page_does_not_show_is_not_confirmed():
    client = make_client(serve({"https://jobs.acme.example/": RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": offers("https://jobs.acme.example/o/forged")}))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.reason == "no_board_found" and res.seed is None


def test_empty_board_never_confirms_a_custom_domain():
    client = make_client(serve({"https://jobs.acme.example/": RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": {"offers": []}}))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.reason == "no_board_found"


def test_board_reporting_another_company_is_not_confirmed():
    client = make_client(serve({"https://jobs.acme.example/": RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": offers("https://jobs.acme.example/o/engineer",
                                                                                company="Other Corp")}))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.reason == "no_board_found"


def test_page_without_a_vendor_marker_asks_no_vendor():
    seen: list[str] = []
    client = make_client(serve({"https://jobs.acme.example/": '<html><a href="/o/engineer">x</a></html>'},
                               {"https://acme.recruitee.com/api/offers": offers("https://jobs.acme.example/o/engineer")},
                               seen=seen))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.reason == "no_board_found" and seen == ["https://jobs.acme.example/"]


def test_aggregator_page_with_a_vendor_marker_is_not_treated_as_the_employer_host():
    url = "https://remotive.com/remote-jobs/dev/engineer-1"
    client = make_client(serve({url: RECRUITEE_PAGE},
                               {"https://acme.recruitee.com/api/offers": offers("https://remotive.com/o/engineer")}))
    res = verify_proposal(Proposal("Acme", source_url=url, title="Engineer"), client=client, timeout=5)
    assert res.status == "unresolved"
    assert res.seed is None or res.seed.verification["method"] != "company_page"


def test_served_vendors_reads_markers_case_insensitively():
    assert served_vendors(RECRUITEE_PAGE) == ["recruitee"]
    assert served_vendors(TEAMTAILOR_PAGE.upper()) == ["teamtailor"]
    assert served_vendors("<html>nothing</html>") == []
    assert served_vendors("") == []


def test_board_slugs_come_from_the_domain_label_and_company_and_are_valid():
    assert board_slugs("Open Cosmos", "careers.open-cosmos.example") == ["open-cosmos", "opencosmos"]
    assert board_slugs("Acme", "jobs.acme.example") == ["acme"]
    assert board_slugs("", "") == []


def test_page_posting_urls_resolve_relative_links_and_keep_only_the_page_host():
    urls = page_posting_urls("https://jobs.acme.example/o/engineer?x=1", RECRUITEE_PAGE)
    assert urls == {"jobs.acme.example/o/engineer"}
    assert page_posting_urls("https://jobs.acme.example/", "") == {"jobs.acme.example"}
    assert page_posting_urls("not a url", RECRUITEE_PAGE) == set()
    assert page_posting_urls("https://[::1", RECRUITEE_PAGE) == set()  # malformed host


def test_serves_page_posting_needs_a_shared_posting_url():
    class Job:
        def __init__(self, url: str) -> None:
            self.apply_url = url

    page_urls = {"jobs.acme.example/o/engineer"}
    assert serves_page_posting([Job("https://jobs.acme.example/o/engineer/")], page_urls)
    assert not serves_page_posting([Job("https://jobs.acme.example/o/other")], page_urls)
    assert not serves_page_posting([Job("")], page_urls)
    assert not serves_page_posting([], page_urls)


def gone_site(seen: list[str]):
    posting = "https://careers.acme.example/jobs/1-old"
    root_page = TEAMTAILOR_PAGE.replace("<h1>", '<a href="/jobs/2-new">New</a><h1>')

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        seen.append(url)
        if url == posting:
            return httpx.Response(410, text=TEAMTAILOR_PAGE, headers={"content-type": "text/html"})
        if url == "https://careers.acme.example/":
            return httpx.Response(200, text=root_page, headers={"content-type": "text/html"})
        if url == "https://acme.teamtailor.com/jobs.rss":
            return httpx.Response(200, text=rss("https://careers.acme.example/jobs/2-new"))
        return httpx.Response(404)

    return posting, handler


def test_expired_posting_page_falls_back_to_the_employer_site_root():
    seen: list[str] = []
    posting, handler = gone_site(seen)
    res = verify_proposal(Proposal("Acme", careers_url=posting), client=make_client(handler), timeout=5)
    assert res.status == "verified" and (res.seed.ats, res.seed.board_identifier) == ("teamtailor", "acme")
    assert res.seed.source_url == "https://careers.acme.example/"


def test_expired_posting_root_respects_the_page_hop_budget():
    seen: list[str] = []
    posting, handler = gone_site(seen)
    res = verify_proposal(Proposal("Acme", careers_url=posting), client=make_client(handler), timeout=5,
                          page_hops=PageHops(total=1))
    assert res.reason == "no_board_found" and seen == [posting]


def test_boards_linked_from_the_fallback_root_are_not_followed():
    posting = "https://careers.acme.example/jobs/1-old"
    root_page = TEAMTAILOR_PAGE.replace("<h1>", '<a href="https://sister.teamtailor.com">Sister</a><h1>')

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == posting:
            return httpx.Response(410, text=TEAMTAILOR_PAGE, headers={"content-type": "text/html"})
        if url == "https://careers.acme.example/":
            return httpx.Response(200, text=root_page, headers={"content-type": "text/html"})
        if request.url.host == "sister.teamtailor.com":
            return httpx.Response(200, text=rss())
        return httpx.Response(404)

    res = verify_proposal(Proposal("Acme", careers_url=posting), client=make_client(handler), timeout=5)
    assert res.reason == "no_board_found" and res.seed is None


def test_gone_page_without_a_vendor_marker_does_not_fetch_the_root():
    seen: list[str] = []
    posting = "https://careers.acme.example/jobs/1-old"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(410, text="<html>gone</html>", headers={"content-type": "text/html"})

    res = verify_proposal(Proposal("Acme", careers_url=posting), client=make_client(handler), timeout=5)
    assert res.reason == "no_board_found" and seen == [posting]


def test_the_served_board_outranks_a_sister_board_the_page_links():
    page_html = RECRUITEE_PAGE.replace("<body>", '<body><a href="https://sister.teamtailor.com">Sister</a>')
    client = make_client(serve({"https://jobs.acme.example/": page_html},
                               {"https://acme.recruitee.com/api/offers": offers("https://jobs.acme.example/o/engineer"),
                                "https://sister.teamtailor.com/jobs.rss": rss()}))
    res = verify_proposal(Proposal("Acme", careers_url="https://jobs.acme.example/"), client=client, timeout=5)
    assert res.status == "verified" and res.seed.board_identifier == "acme"


def test_a_page_linking_a_vendor_board_asks_for_no_guessed_slug():
    seen: list[str] = []
    page_html = ('<html><head><script src="https://assets-aws.teamtailor-cdn.com/a.js"></script></head><body>'
                 '<a href="https://acmehq.teamtailor.com">Jobs</a></body></html>')
    client = make_client(serve({"https://acme.example/careers": page_html},
                               {"https://acmehq.teamtailor.com/jobs.rss": rss("https://acmehq.teamtailor.com/jobs/1")},
                               seen=seen))
    res = verify_proposal(Proposal("Acme", careers_url="https://acme.example/careers"), client=client, timeout=5)
    assert res.status == "verified" and res.seed.board_identifier == "acmehq"
    assert not any(urlsplit(url).hostname == "acme.teamtailor.com" for url in seen)


def test_a_plain_link_to_a_vendor_board_is_not_a_custom_domain_marker():
    assert served_vendors('<a href="https://acmehq.teamtailor.com">Jobs</a>') == []
    assert served_vendors('<a href="https://acmehq.recruitee.com">Jobs</a>') == []


def test_a_malformed_link_on_the_page_is_skipped():
    # Codex review of #243: urljoin raises ValueError on a malformed URL; one bad anchor must not end the batch.
    html = '<a href="https://[">broken</a><a href="/jobs/1">Job</a>'
    assert page_posting_urls("https://acme.example/careers", html) == {"acme.example/careers", "acme.example/jobs/1"}


WORKABLE_WIDGET_PAGE = (
    "<html><body><h2>Job openings</h2><script src='https://www.workable.com/assets/embed.js'></script>"
    "<script>whr(document).ready(function(){whr_embed(12345, {detail: 'titles'});});</script>"
    '<div id="whr_embed_hook"></div></body></html>'
)
WORKABLE_JOBS = {"name": "Acme", "jobs": [{"title": "Controlling Manager", "url": "https://apply.workable.com/j/AB12"}]}


def test_a_workable_widget_on_the_careers_page_guesses_the_workable_board():
    seen: list[str] = []
    client = make_client(serve({"https://acme.example/careers": WORKABLE_WIDGET_PAGE},
                               {"https://apply.workable.com/api/v1/widget/accounts/acme?details=true": WORKABLE_JOBS},
                               seen))
    res = verify_proposal(Proposal("Acme", domain="acme.example", careers_url="https://acme.example/careers"),
                          client=client, timeout=5)
    # A guess never confirms a board on its own: the board is stored unconfirmed instead of no board at all.
    assert res.status == "unresolved" and res.reason != "no_board_found"
    assert (res.seed.ats, res.seed.board_identifier) == ("workable", "acme")
    assert stored_seed(res) is not None  # stored unconfirmed, so discover lists the board
    assert "https://apply.workable.com/api/v1/widget/accounts/acme?details=true" in seen


def test_a_page_without_a_widget_marker_guesses_no_workable_board():
    seen: list[str] = []
    client = make_client(serve({"https://acme.example/careers": "<html><body>Jobs soon</body></html>"}, {}, seen))
    res = verify_proposal(Proposal("Acme", domain="acme.example", careers_url="https://acme.example/careers"),
                          client=client, timeout=5)
    assert res.status == "unresolved" and res.reason == "no_board_found"
    assert not any("workable" in url for url in seen)


def test_embedded_board_guesses_skip_a_vendor_the_page_already_links():
    page = "https://careers.acme.example/"
    assert embedded_board_guesses("Acme", page, WORKABLE_WIDGET_PAGE) == [("workable", "acme")]
    assert embedded_board_guesses("Acme", page, WORKABLE_WIDGET_PAGE, linked=frozenset({"workable"})) == []
    assert embedded_vendors("<script SRC='https://www.WORKABLE.com/assets/embed.js'>") == ["workable"]
    assert embedded_vendors("<a href='https://apply.workable.com/acme/'>Jobs</a>") == []

