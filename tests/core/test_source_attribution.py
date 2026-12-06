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
    ("ftp://remotive.com/x", ""),
    ("https://[broken/x", ""),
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


def test_results_markdown_shows_the_source_beside_its_link():
    row = scout_verified.final_row(_verified(listing_url=REMOTIVE))
    assert source_cell(row) == f"Remotive: {REMOTIVE}"
    assert source_cell(row.model_copy(update={"apply_url": REMOTIVE})) == "Remotive"
    markdown = render_results_markdown([row])
    assert markdown.splitlines()[0].endswith("| source |") and f"Remotive: {REMOTIVE} |" in markdown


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
