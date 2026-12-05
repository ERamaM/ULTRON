"""The Bundesagentur für Arbeit job search: role rows for German profiles and descriptions from the detail API."""

from __future__ import annotations

from ultron.core.feeds import bundesagentur
from ultron.core.feeds.role_search import SOURCES

SOURCE = next(source for source in SOURCES if source.name == "bundesagentur")
SEARCH = {"ergebnisliste": [
    {"stellenangebotsTitel": "DevOps Engineer (m/w/d)", "firma": "Bundesdruckerei Gruppe GmbH",
     "referenznummer": "15933-0065726786-S", "veroeffentlichungszeitraum": {"von": "2026-09-17"},
     "stellenlokationen": [{"adresse": {"ort": "Berlin", "land": "DEUTSCHLAND"}}]},
    {"stellenangebotsTitel": "Bad reference", "referenznummer": "../../etc"},
    "not a dict",
]}


# Live (campaign E11): 7 of the 12 jobs ULTRON missed for a Berlin DevOps profile were only on the Bundesagentur
# job search (Deutsche Bahn, BWI, D-TRUST...), which the manual arm queried.
def test_the_source_asks_only_for_profiles_at_home_in_germany():
    request = SOURCE.build("DevOps Engineer", "germany")
    assert request is not None and request.host == bundesagentur.API_HOST
    assert request.headers == {"X-API-Key": "jobboerse-jobsuche"}
    assert "was=DevOps+Engineer" in request.url and "angebotsart=1" in request.url
    assert SOURCE.build("DevOps Engineer", "Deutschland") is not None
    assert SOURCE.build("DevOps Engineer", "spain") is None
    assert SOURCE.build("DevOps Engineer", "") is None
    assert not SOURCE.keyed


def test_search_rows_keep_valid_references_only():
    rows = SOURCE.parse(SEARCH)
    assert rows == [{
        "title": "DevOps Engineer (m/w/d)", "company_name": "Bundesdruckerei Gruppe GmbH",
        "url": "https://www.arbeitsagentur.de/jobsuche/jobdetail/15933-0065726786-S",
        "location": "Berlin, Deutschland", "description": "", "posted": "2026-09-17", "source": "bundesagentur",
    }]
    assert SOURCE.parse({"ergebnisliste": None}) == [] and SOURCE.parse([]) == []


def test_posting_reference_and_detail_url():
    url = "https://www.arbeitsagentur.de/jobsuche/jobdetail/15933-0065726786-S"
    assert bundesagentur.posting_reference(url) == "15933-0065726786-S"
    assert bundesagentur.posting_reference("https://evil.example/jobsuche/jobdetail/15933-0065726786-S") == ""
    assert bundesagentur.posting_reference("https://www.arbeitsagentur.de/jobsuche/suche?was=x") == ""
    assert bundesagentur.detail_url("15933-0065726786-S") == (
        "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/MTU5MzMtMDA2NTcyNjc4Ni1T")


def test_job_from_detail():
    url = bundesagentur.posting_url("15933-0065726786-S")
    job = bundesagentur.job_from_detail({**SEARCH["ergebnisliste"][0], "stellenangebotsBeschreibung": "Ihre Aufgaben"},
                                        url)
    assert job is not None and job.body_text == "Ihre Aufgaben" and job.company == "Bundesdruckerei Gruppe GmbH"
    assert job.location == "Berlin, Deutschland" and job.posting_date == "2026-09-17" and job.apply_url == url
    assert bundesagentur.job_from_detail({"stellenangebotsTitel": "x"}, url) is None
    assert bundesagentur.job_from_detail([], url) is None


def test_fetch_reads_the_description_from_the_detail_api():
    from ultron.core.models import ExtractedJob
    from ultron.stages.fetch import _bundesagentur_api_enrich

    calls = []

    class Client:
        def request_json(self, url, **kwargs):
            calls.append((url, kwargs))
            return {**SEARCH["ergebnisliste"][0], "stellenangebotsBeschreibung": "Automatisierung von IT-Prozessen"}

    page = ExtractedJob(title="Jobsuche", company="Bundesagentur", body_text="",
                        apply_url="https://www.arbeitsagentur.de/jobsuche/jobdetail/15933-0065726786-S",
                        domain="www.arbeitsagentur.de")
    job, enriched = _bundesagentur_api_enrich(page, Client())
    assert enriched and job.title == "DevOps Engineer (m/w/d)" and "IT-Prozessen" in job.body_text
    assert calls[0][1]["allowed_domains"] == ("rest.arbeitsagentur.de",)
    other = page.model_copy(update={"apply_url": "https://jobs.lever.co/acme/1", "domain": "jobs.lever.co"})
    assert _bundesagentur_api_enrich(other, Client()) == (other, False) and len(calls) == 1


def test_fetch_keeps_the_page_when_the_api_fails():
    from ultron.core.models import ExtractedJob
    from ultron.infra.net import HttpError
    from ultron.stages.fetch import _bundesagentur_api_enrich

    class Client:
        def request_json(self, url, **kwargs):
            raise HttpError("http_403", status_code=403)

    page = ExtractedJob(title="t", apply_url="https://www.arbeitsagentur.de/jobsuche/jobdetail/15933-0065726786-S",
                        domain="www.arbeitsagentur.de")
    assert _bundesagentur_api_enrich(page, Client()) == (page, False)
