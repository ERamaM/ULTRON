"""Recruiter and local job sites asked as role sources (issue #174): Michael Page, Tecnoempleo, Amazon Jobs."""

from __future__ import annotations

import pytest

from ultron.core.decision.unit import load_allowed_domains
from ultron.core.discovery.url_filter import is_domain_allowed
from ultron.core.feeds import recruiters
from ultron.core.feeds.role_search import SOURCES
from ultron.stages import role_feeds

MICHAEL_PAGE_PAGE = """
<ul><li class="views-row"><div class="job-tile search-job-tile">
  <div class="job-title"><h3><a href="/job-detail/contable/ref/jn-112026-7148506">Contable en Madrid</a></h3></div>
  <div class="job-properties"><div class="job-location"><i></i> Madrid Ciudad</div></div>
  <div class="job-summary"><p>Gestionarás el cierre mensual.</p></div>
</div></li>
<li class="views-row"><div class="job-tile"><div class="job-title"><h3>
  <a href="https://evil.example/job-detail/x/ref/1">Off-site link</a></h3></div></div></li></ul>
"""

TECNOEMPLEO_PAGE = """
<div class="p-3 border rounded mb-3 bg-white"><div class="row"><div class="col-10 col-md-9 col-lg-7">
  <h3 class="fs-5 mb-2"><a href="https://www.tecnoempleo.com/desarrollador-java-junior-acme/java/rf-67991143e225b386844a"
     title="Desarrollador Java Junior"> Desarrollador Java Junior </a></h3>
  <a class="text-primary link-muted" href="https://www.tecnoempleo.com/acme-trabajo">Acme</a>
  <span class="d-block d-lg-none text-gray-800"> <b>Madrid</b> - 04/12/2026 </span>
  <span class="hidden-md-down text-gray-800"> Buscamos perfil junior con Spring Boot. </span>
</div></div></div>
<div><div class="col-10"><h3><a href="https://www.tecnoempleo.com/ofertas-trabajo/">Not a posting</a></h3></div></div>
"""

AMAZON_PAYLOAD = {"jobs": [
    {"title": "Software Development Engineer", "company_name": "Amazon Spain Services, S.L.U.",
     "job_path": "/en/jobs/10590145/software-development-engineer", "normalized_location": "Madrid, ESP",
     "description_short": "Build services.", "posted_date": "October 27, 2026"},
    {"title": "Bad path", "job_path": "https://evil.example/jobs/1"},
]}


def test_michael_page_rows_keep_only_on_site_posting_links():
    rows = recruiters.michael_page_rows(MICHAEL_PAGE_PAGE, "www.michaelpage.es")
    assert rows == [{"title": "Contable en Madrid", "company_name": "Michael Page",
                     "url": "https://www.michaelpage.es/job-detail/contable/ref/jn-112026-7148506",
                     "location": "Madrid Ciudad", "description": "Gestionarás el cierre mensual.", "posted": ""}]


def test_tecnoempleo_rows_read_title_company_place_and_date():
    rows = recruiters.tecnoempleo_rows(TECNOEMPLEO_PAGE)
    assert len(rows) == 1
    row = rows[0]
    assert row["title"] == "Desarrollador Java Junior" and row["company_name"] == "Acme"
    assert row["location"] == "Madrid" and row["posted"] == "2026-12-04"
    assert row["url"].endswith("/rf-67991143e225b386844a")


def test_amazon_jobs_rows_build_links_on_amazon_jobs_only():
    rows = recruiters.amazon_jobs_rows(AMAZON_PAYLOAD)
    assert [r["url"] for r in rows] == ["https://www.amazon.jobs/en/jobs/10590145/software-development-engineer"]
    assert rows[0]["posted"] == "2026-10-27"
    assert recruiters.amazon_jobs_rows({"jobs": "nope"}) == [] and recruiters.amazon_jobs_rows(None) == []


@pytest.mark.parametrize(("builder", "country", "host"), [
    (recruiters.michael_page_url, "Spain", "www.michaelpage.es"),
    (recruiters.michael_page_url, "gb", "www.michaelpage.co.uk"),
    (recruiters.tecnoempleo_url, "es", "www.tecnoempleo.com"),
    (recruiters.amazon_jobs_url, "Germany", "www.amazon.jobs"),
])
def test_requests_stay_on_the_source_host(builder, country, host):
    url, request_host = builder("data engineer", country)
    assert request_host == host and url.startswith(f"https://{host}/")


def test_sources_are_asked_only_for_a_country_they_serve():
    assert recruiters.michael_page_url("accountant", "Kenya") is None
    assert recruiters.tecnoempleo_url("java", "Germany") is None
    assert recruiters.amazon_jobs_url("engineer", "") is None
    assert recruiters.michael_page_url("software engineer", "es")[0] == "https://www.michaelpage.es/jobs/software-engineer"


def test_posting_hosts_pass_the_domain_allowlist():
    allowed = load_allowed_domains()
    for host in ("www.michaelpage.es", "www.michaelpage.co.uk", "www.tecnoempleo.com", "www.amazon.jobs"):
        assert is_domain_allowed(host, allowed)


class _Client:
    def __init__(self):
        self.calls = []

    def request_text(self, url, timeout=None, *, allowed_domains=()):
        self.calls.append((url, allowed_domains))
        return MICHAEL_PAGE_PAGE

    def request_json(self, url, timeout=None, *, allowed_domains=(), headers=None):
        self.calls.append((url, allowed_domains))
        return AMAZON_PAYLOAD


def test_html_source_is_read_as_text_spaced_and_kept_on_its_host(monkeypatch, tmp_path):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    slept = []
    monkeypatch.setattr(role_feeds.time, "sleep", lambda seconds: slept.append(seconds))
    source = next(s for s in SOURCES if s.name == "michaelpage")
    client = _Client()
    status, rows = role_feeds.role_source_rows(source, ["Accountant", "Financial Controller"], client, 10, country="es")
    assert status["status"] == "ok"
    assert {row["source"] for row in rows} == {"michaelpage"}
    assert all(domains == ("www.michaelpage.es",) for _url, domains in client.calls)
    assert len(client.calls) == 2 and len(slept) == 1 and 0 < slept[0] <= 1.0


def test_json_recruiter_source_parses_through_the_shared_row_cleaner(monkeypatch, tmp_path):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    source = next(s for s in SOURCES if s.name == "amazonjobs")
    status, rows = role_feeds.role_source_rows(source, ["Software Engineer"], _Client(), 10, country="es")
    assert status["status"] == "ok" and rows[0]["source"] == "amazonjobs"
    assert rows[0]["company_name"] == "Amazon Spain Services, S.L.U."


class _NoResults(_Client):
    def request_text(self, url, timeout=None, *, allowed_domains=()):
        from ultron.infra.net import HttpError

        raise HttpError("HTTP 404 for www.michaelpage.es", status_code=404)


def test_a_listing_404_is_an_empty_answer_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    monkeypatch.setattr(role_feeds.time, "sleep", lambda seconds: None)
    source = next(s for s in SOURCES if s.name == "michaelpage")
    status, rows = role_feeds.role_source_rows(source, ["Técnico de Administración"], _NoResults(), 10, country="es")
    assert status == {"status": "ok"} and rows == []


def test_michael_page_query_slug_is_folded():
    assert recruiters.michael_page_url("Técnico de Administración", "es")[0] == \
        "https://www.michaelpage.es/jobs/tecnico-de-administracion"


@pytest.mark.parametrize(("name", "code"), [
    ("Portugal", "pt"), ("Ireland", "ie"), ("Deutschland", "de"), ("Sweden", "se"), ("Japan", "jp"), ("Spain", "es"),
])
def test_country_names_resolve_for_every_supported_country(name, code):
    assert recruiters.country_code(name) == code


def test_portugal_and_ireland_reach_their_sources():
    assert recruiters.michael_page_url("contabilista", "Portugal")[1] == "www.michaelpage.pt"
    assert recruiters.michael_page_url("accountant", "Ireland")[1] == "www.michaelpage.ie"
    assert "normalized_country_code%5B%5D=SWE" in recruiters.amazon_jobs_url("engineer", "Sweden")[0]
    assert recruiters.country_code("Atlantis") == "" and recruiters.country_code("e1") == ""


def test_search_keeps_recruiter_vacancies_with_the_same_title_apart():
    from ultron.toolkit.search import _rank

    def dossier(n, recruiter):
        return {"id": f"id{n}", "company": "Michael Page", "title": "Contable", "source": "Michael Page",
                "status": "open", **({"via_recruiter": True} if recruiter else {})}

    assert len(_rank([dossier(1, True), dossier(2, True)], ["contable"])) == 2
    assert len(_rank([dossier(1, False), dossier(2, False)], ["contable"])) == 1


JUNIOR = {"criteria": {"seniority": {"required": True, "preferred_terms": ["junior", "graduate", "entry level"]}}}


@pytest.mark.parametrize(("profile", "level"), [
    (JUNIOR, "junior"),
    ({"criteria": {"seniority": {"required": True, "preferred_terms": ["graduate"]}}}, "graduate"),
    ({"criteria": {"seniority": {"required": False, "preferred_terms": ["junior"]}}}, ""),  # only a preference
    ({"criteria": {"seniority": {"required": True, "preferred_terms": ["senior", "staff"]}}}, ""),
    ({"criteria": {"seniority": {"required": True, "preferred_terms": ["junior", "senior"]}}}, ""),
    ({}, ""),
])
def test_query_level_names_only_a_required_early_career_level(profile, level):
    assert role_feeds.query_level(profile) == level


def test_a_keyword_listing_is_also_asked_for_the_level_word(monkeypatch, tmp_path):
    # Campaign C16: three title queries to Tecnoempleo held no junior posting; the site answers "junior" with them.
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    monkeypatch.setattr(role_feeds.time, "sleep", lambda seconds: None)
    for name, asked in (("michaelpage", True), ("amazonjobs", False)):
        source = next(s for s in SOURCES if s.name == name)
        client = _Client()
        role_feeds.role_source_rows(source, ["Junior Software Engineer"], client, 10, country="es", level="junior")
        urls = [url for url, _domains in client.calls]
        assert len(urls) == (2 if asked else 1), name
        assert any(url.endswith("/jobs/junior") for url in urls) is asked


def test_tecnoempleo_also_lists_every_page_of_roles_asking_at_most_one_year(monkeypatch, tmp_path):
    # Campaign C18: two GMV graduate roles without a level word in the title sat on pages 3 and 4 of that listing.
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    monkeypatch.setattr(role_feeds.time, "sleep", lambda seconds: None)
    source = next(s for s in SOURCES if s.name == "tecnoempleo")
    client = _Client()
    role_feeds.role_source_rows(source, ["Junior Software Engineer"], client, 10, country="es", level="junior")
    urls = [url for url, _domains in client.calls]
    early = [url for url in urls if "ex=%2C1%2C3%2C" in url]
    assert any(url.endswith("te=junior") for url in urls)
    assert [url.rsplit("pagina=", 1)[1] for url in early] == [str(p) for p in range(1, recruiters.TECNOEMPLEO_LEVEL_PAGES + 1)]
    assert all(url.startswith("https://www.tecnoempleo.com/ofertas-trabajo/?") for url in early)


def test_tecnoempleo_early_career_pages_are_not_asked_without_a_level_or_outside_spain(monkeypatch, tmp_path):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    monkeypatch.setattr(role_feeds.time, "sleep", lambda seconds: None)
    source = next(s for s in SOURCES if s.name == "tecnoempleo")
    for country, level in (("es", ""), ("de", "junior")):
        client = _Client()
        role_feeds.role_source_rows(source, ["Software Engineer"], client, 10, country=country, level=level)
        assert not any("ex=" in url for url, _domains in client.calls), (country, level)
    assert recruiters.tecnoempleo_early_career_urls("junior", "Germany") == []
