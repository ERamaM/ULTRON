"""Credit for the job sources whose API terms ask for it: the listing URL and the source's name reach every output."""

from __future__ import annotations

import pytest

from ultron.core.feeds import role_search
from ultron.core.feeds.attribution import credited_source, listing_url
from ultron.core.reporting.export import render_results_markdown, source_cell
from ultron.exports import xlsx
from ultron.exports.html_report import render_html
from ultron.stages import feeds, scout_verified
from ultron.stages.scout_finds import web_candidate

GREENHOUSE = "https://boards.greenhouse.io/acme/jobs/4012345"
REMOTIVE = "https://remotive.com/remote-jobs/software-dev/ml-engineer-1"


@pytest.mark.parametrize(("url", "name"), [
    (REMOTIVE, "Remotive"),
    ("https://remoteok.com/remote-jobs/123", "Remote OK"),
    ("https://himalayas.app/companies/acme/jobs/ml", "Himalayas"),
    ("https://jobicy.com/jobs/7", "Jobicy"),
    ("https://www.arbeitnow.com/jobs/acme/ml-engineer", "Arbeitnow"),
    ("https://www.adzuna.es/details/5", "Adzuna"),
    ("https://www.adzuna.co.uk/jobs/details/77", "Adzuna"),
    (GREENHOUSE, ""),
    ("https://www.adzuna.com.au/details/1", "Adzuna"),
    ("https://adzuna-fake.example/x", ""),
    ("https://adzuna.evil.example/x", ""),
    # Codex review: only the sources' own registrable domains and their subdomains earn credit.
    ("https://adzuna.xyz/details/5", ""),
    ("https://www.adzuna.com.xyz/details/5", ""),
    ("https://adzuna.co.evil/details/5", ""),
    ("https://adzuna.net/details/5", ""),
    ("https://remotive.com.evil.example/x", ""),
    ("https://evilremotive.com/x", ""),
    ("https://himalayas.app.evil.example/jobs/ml", ""),
    ("https://remotive.co.uk/x", ""),
    ("https://jobs.adzuna.de/details/5", "Adzuna"),
    ("https://adzuna.com/details/5", "Adzuna"),
    ("https://WWW.Himalayas.App./companies/acme/jobs/ml", "Himalayas"),
    ("ftp://remotive.com/x", ""),
    ("https://[broken/x", ""),
    # Codex security review of #208: browsers read another host than urlsplit for these.
    (r"https://evil.example\@himalayas.app/jobs/ml", ""),
    ("https://user@himalayas.app/jobs/ml", ""),
    (r"https://himalayas.app\jobs\ml", ""),
    (None, ""),
])
def test_credited_source(url, name):
    assert credited_source(url) == name


def test_listing_url_is_the_first_credited_link():
    assert listing_url("", GREENHOUSE, REMOTIVE) == REMOTIVE and listing_url(GREENHOUSE, None) == ""


def test_himalayas_rows_keep_application_link_and_link_to_himalayas():
    payload = {"jobs": [{"title": "ML", "companyName": "Hico", "applicationLink": "https://hico.example/jobs/9 ",
                         "guid": "https://himalayas.app/companies/hico/jobs/ml"},
                        {"title": "Data", "companyName": "Dico", "applicationLink": "https://dico.example/jobs/1",
                         "guid": "https://elsewhere.example/1"}]}
    first, second = role_search._himalayas_rows(payload)
    assert first["url"] == "https://hico.example/jobs/9"
    assert first["listing_url"] == "https://himalayas.app/companies/hico/jobs/ml" and "listing_url" not in second


def test_a_feed_candidate_credits_the_listing_it_came_from():
    row = {"title": "ML Engineer", "company_name": "Acme", "url": REMOTIVE}
    candidate = feeds._candidate({"id": "role_remotive"}, row, feeds._posting_like(row), urls=[GREENHOUSE])
    assert candidate.source_url == GREENHOUSE and candidate.listing_url == REMOTIVE
    assert candidate.source_label == "Remotive"
    plain = {"title": "ML Engineer", "company_name": "Acme", "url": GREENHOUSE}
    other = feeds._candidate({"id": "weworkremotely"}, plain, feeds._posting_like(plain))
    assert other.listing_url == "" and other.source_label == "Feed weworkremotely"


def test_web_candidates_keep_only_credited_listings():
    kept = web_candidate(GREENHOUSE, {"listing_url": REMOTIVE}, "scout:001")
    assert kept.listing_url == REMOTIVE and kept.source_label == "Remotive"
    ignored = web_candidate(GREENHOUSE, {"listing_url": "https://evil.example/jobs/1"}, "scout:002")
    assert ignored.listing_url == "" and ignored.source_label == "Web search"


def _verified(**extra) -> dict:
    return {"title": "ML Engineer", "company": "Acme", "apply_url": GREENHOUSE, "location": "Remote",
            "remote_policy": "remote_eu", "eligibility": "high", "eligibility_evidence": "", "fit_signals": [],
            "verdict": "keep", "source_type": "web_search", "priority": 1, **extra}


def test_shortlist_rows_name_the_credited_source():
    assert scout_verified.final_row(_verified(listing_url=REMOTIVE)).source_label == "Remotive"
    assert scout_verified.final_row(_verified()).source_label == "Agent find"


@pytest.mark.parametrize("lookalike", ["https://adzuna.xyz/details/5", "https://www.adzuna.com.xyz/details/5",
                                       "https://remotive.com.evil.example/remote-jobs/1"])
def test_a_lookalike_listing_host_earns_no_credit_anywhere(lookalike):
    row = {"title": "ML Engineer", "company_name": "Acme", "url": lookalike}
    candidate = feeds._candidate({"id": "role_adzuna"}, row, feeds._posting_like(row), urls=[GREENHOUSE])
    assert candidate.listing_url == "" and candidate.source_label == "Feed role_adzuna"
    found = web_candidate(GREENHOUSE, {"listing_url": lookalike}, "scout:001")
    assert found.listing_url == "" and found.source_label == "Web search"
    final = scout_verified.final_row(_verified(listing_url=lookalike))
    assert final.source_label == "Agent find" and final.listing_url == ""
    assert "Source: <a" not in render_html({}, {"rows": [{**_report_row(), "listing_url": lookalike}]}, [])


def test_results_markdown_shows_the_source_beside_its_link():
    row = scout_verified.final_row(_verified(listing_url=REMOTIVE))
    assert source_cell(row) == f"[Remotive]({REMOTIVE})"
    # Also when the listing is the application link: the credit is still an explicit link.
    assert source_cell(row.model_copy(update={"apply_url": REMOTIVE})) == f"[Remotive]({REMOTIVE})"
    markdown = render_results_markdown([row])
    assert markdown.splitlines()[0].endswith("| source |") and f"| [Remotive]({REMOTIVE}) |" in markdown


@pytest.mark.parametrize("listing", ["javascript:alert(1)", "ftp://remotive.com/x", "https://", "remotive.com/x",
                                     "https://remotive.com/a b", ""])
def test_results_markdown_links_only_http_listing_urls(listing):
    row = scout_verified.final_row(_verified(listing_url=REMOTIVE)).model_copy(update={"listing_url": listing})
    assert source_cell(row) == "Remotive"


def test_results_markdown_link_cannot_break_out_of_its_target():
    row = scout_verified.final_row(_verified(listing_url=REMOTIVE)).model_copy(
        update={"listing_url": "https://remotive.com/x)|y(<z>", "source_label": "Remo[tive]|"})
    assert source_cell(row) == r"[Remo\[tive\]\|](https://remotive.com/x%29%7Cy%28%3Cz%3E)"


def test_results_markdown_link_redacts_sensitive_query_values():
    listing = "https://remotive.com/remote-jobs/1?token=s3cr3tvalue&ref=feed"
    row = scout_verified.final_row(_verified(listing_url=REMOTIVE)).model_copy(update={"listing_url": listing})
    cell = source_cell(row)
    assert "s3cr3tvalue" not in cell
    assert cell == "[Remotive](https://remotive.com/remote-jobs/1?token=[REDACTED]&ref=feed)"
    assert "s3cr3tvalue" not in render_results_markdown([row])


def _report_row(**extra) -> dict:
    return scout_verified.final_row(_verified(**extra)).model_dump(mode="json")


def test_html_report_links_the_credited_source():
    page = render_html({}, {"rows": [_report_row(listing_url=REMOTIVE)]}, [])
    assert f'Source: <a href="{REMOTIVE}" target="_blank" rel="noopener noreferrer">Remotive</a>' in page
    assert "Source: <a" not in render_html({}, {"rows": [_report_row()]}, [])
    unsafe = _report_row(listing_url="javascript:alert(1)")
    assert "Source: <a" not in render_html({}, {"rows": [unsafe]}, [])


def test_xlsx_shows_the_source_and_its_listing():
    roles = xlsx._roles([_report_row(listing_url=REMOTIVE)])
    columns = {column.field: column for column in xlsx._role_columns(roles)}
    assert roles[0]["source_label"] == "Remotive"
    assert columns["listing_url"].link == "url" and "source_label" in columns
    assert "listing_url" not in {column.field for column in xlsx._role_columns(xlsx._roles([_report_row()]))}


def test_gather_carries_the_credited_listing_to_the_inspect_cache(monkeypatch):
    from ultron.toolkit import gather

    rows = [{"url": GREENHOUSE, "found_at": REMOTIVE, "id": "k", "status": "open"}]
    gather._inherit_sources(rows, {REMOTIVE: {"url": REMOTIVE, "source": "Remotive"}})
    assert rows[0]["listing_url"] == REMOTIVE and rows[0]["source"] == "Remotive"
    saved: list[dict] = []
    monkeypatch.setattr(gather, "cache_postings", lambda _profile, cached: saved.extend(cached))
    gather._persist("p", rows, [{"identity_key": "k", "status": "open", "url": GREENHOUSE, "job": {}}], set())
    assert saved[0]["listing_url"] == REMOTIVE


HICO = "https://boards.greenhouse.io/hico/jobs/9?gh_src=himalayas"
HICO_LISTING = "https://himalayas.app/companies/hico/jobs/ml"


def test_bundled_himalayas_rows_keep_application_link_and_listing():
    from ultron.core.feeds.himalayas import rows_from_himalayas_payload

    payload = {"jobs": [{"title": "ML", "companyName": "Hico", "applicationLink": HICO, "guid": HICO_LISTING,
                         "locationRestrictions": ["Spain", ""]},
                        {"title": "Guid only", "company": {"name": "Gico"}, "guid": HICO_LISTING},
                        {"title": "No link", "companyName": "Nico"}, "not a job"]}
    first, second = rows_from_himalayas_payload(payload)
    assert first == {"title": "ML", "company_name": "Hico", "url": HICO, "source": "himalayas", "location": "Spain",
                     "listing_url": HICO_LISTING}
    assert second["url"] == HICO_LISTING and second["company_name"] == "Gico"
    assert rows_from_himalayas_payload([{"applicationLink": HICO, "pubDate": 10**20}])[0]["url"] == HICO
    assert rows_from_himalayas_payload("nope") == []


def test_a_himalayas_feed_candidate_keeps_its_application_link_apart_from_the_fetch_url():
    row = {"title": "ML Engineer", "company_name": "Hico", "url": HICO, "listing_url": HICO_LISTING}
    candidate = feeds._candidate({"id": "himalayas"}, row, feeds._posting_like(row), urls=[GREENHOUSE])
    assert candidate.source_url == GREENHOUSE  # the resolved ATS posting is still what ULTRON reads
    assert candidate.application_url == HICO and candidate.listing_url == HICO_LISTING
    other = feeds._candidate({"id": "role_remotive"}, {**row, "listing_url": REMOTIVE},
                             feeds._posting_like(row), urls=[GREENHOUSE])
    assert other.application_url == ""


def test_a_saved_himalayas_find_exports_its_application_link_unchanged():
    candidate = web_candidate(HICO, {"title": "ML", "listing_url": HICO_LISTING}, "q")
    assert candidate.application_url == HICO and candidate.normalized_url != HICO
    assert web_candidate(HICO, {"title": "ML"}, "q").application_url == ""
    assert web_candidate("javascript:alert(1)", {"listing_url": HICO_LISTING}, "q").application_url == ""


def test_an_inspected_read_keeps_the_himalayas_link_it_was_listed_with():
    from ultron.core.discovery.url_filter import normalize_url
    from ultron.toolkit.inspect import cache_postings, cached_postings

    listed = {"identity_key": "k", "status": "listed", "url": HICO, "listing_url": HICO_LISTING, "job": {}}
    read = {"identity_key": "k", "status": "open", "url": normalize_url(HICO), "job": {"title": "ML"}}
    cache_postings("p", [listed, read])
    assert cached_postings("p")["k"] == {**read, "url": HICO, "listing_url": HICO_LISTING}
    cache_postings("q", [read, listed])  # the listing found later still credits the earlier read
    assert cached_postings("q")["k"]["url"] == HICO and cached_postings("q")["k"]["job"] == {"title": "ML"}
    redirected = {**read, "url": "https://boards.greenhouse.io/hico/jobs/10"}
    cache_postings("r", [listed, redirected])  # the link redirected: the read URL stays, the link is kept beside it
    assert cached_postings("r")["k"] == {**redirected, "application_url": HICO, "listing_url": HICO_LISTING}
    remotive = {**listed, "url": GREENHOUSE, "listing_url": REMOTIVE}
    cache_postings("s", [remotive, read])  # Remotive asks for credit, not for its link unchanged
    assert cached_postings("s")["k"] == {**read, "listing_url": REMOTIVE}  # Codex review of #208: credit kept


def test_only_an_application_link_off_the_source_site_is_kept():
    from ultron.core.feeds.attribution import unchanged_application_url

    assert unchanged_application_url(HICO_LISTING, HICO) == HICO
    assert unchanged_application_url(HICO_LISTING, HICO_LISTING) == ""  # a guid-only row has no application link
    assert unchanged_application_url(REMOTIVE, GREENHOUSE) == "" and unchanged_application_url(HICO_LISTING, "x") == ""
    row = {"title": "ML Engineer", "company_name": "Hico", "url": HICO_LISTING, "listing_url": HICO_LISTING}
    candidate = feeds._candidate({"id": "himalayas"}, row, feeds._posting_like(row), urls=[GREENHOUSE])
    assert candidate.source_url == GREENHOUSE and candidate.application_url == ""


def test_shortlist_rows_take_the_application_link_only_from_the_cache():
    from ultron.toolkit.shortlist import _with_cache

    cached = {"k": {"url": GREENHOUSE, "application_url": HICO, "listing_url": HICO_LISTING, "job": {}}}
    spoofed = {"id": "k", "application_url": "https://evil.example/apply"}
    assert _with_cache([spoofed], cached)[0]["application_url"] == HICO
    assert "application_url" not in _with_cache([{"url": GREENHOUSE, "application_url": HICO}], cached)[0]
    candidate = web_candidate(GREENHOUSE, {"listing_url": HICO_LISTING, "application_url": HICO}, "q")
    assert candidate.application_url == HICO and candidate.normalized_url == GREENHOUSE


def test_gather_keeps_the_himalayas_link_from_dossier_to_cache(monkeypatch):
    from ultron.core.discovery.url_filter import normalize_url
    from ultron.core.web_search.models import WebSearchResult
    from ultron.toolkit import gather

    dossier = {"id": "k", "url": HICO, "status": "listed", "listing_url": HICO_LISTING, "title": "ML",
               "company": "Hico", "source": "himalayas"}
    _opened, pool = gather._candidate_pool([dossier], WebSearchResult("ok", "ddg_html", 0, 0, ()), {})
    assert pool[0]["url"] == HICO
    rows = [{"url": normalize_url(HICO), "found_at": HICO, "id": "k", "status": "open"}]
    gather._inherit_sources(rows, {HICO: {**dossier}})
    assert rows[0]["url"] == HICO and rows[0]["listing_url"] == HICO_LISTING
    saved: list[dict] = []
    monkeypatch.setattr(gather, "cache_postings", lambda _profile, cached: saved.extend(cached))
    gather._persist("p", rows, [{"identity_key": "k", "status": "open", "url": normalize_url(HICO), "job": {}}],
                    set())
    assert saved[0]["url"] == HICO and saved[0]["listing_url"] == HICO_LISTING


def test_gather_keeps_a_redirected_himalayas_link_beside_the_posting_read(monkeypatch):
    from ultron.toolkit import gather

    rows = [{"url": GREENHOUSE, "found_at": HICO, "id": "k", "status": "open"}]
    gather._inherit_sources(rows, {HICO: {"url": HICO, "listing_url": HICO_LISTING, "source": "himalayas"}})
    assert rows[0]["url"] == GREENHOUSE and rows[0]["application_url"] == HICO and rows[0]["found_at"] == HICO
    saved: list[dict] = []
    monkeypatch.setattr(gather, "cache_postings", lambda _profile, cached: saved.extend(cached))
    gather._persist("p", rows, [{"identity_key": "k", "status": "open", "url": GREENHOUSE, "job": {}}], set())
    assert saved[0]["url"] == GREENHOUSE and saved[0]["application_url"] == HICO
