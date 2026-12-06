"""Employer hints from job-portal posting URLs (campaign C22)."""

from __future__ import annotations

import pytest

from ultron.core.discovery.portal_hints import portal_hint, portal_of


@pytest.mark.parametrize(("url", "portal"), [
    ("https://www.linkedin.com/jobs/view/x-at-acme-1234567", "linkedin.com"),
    ("https://es.linkedin.com/jobs/view/x-at-acme-1234567", "linkedin.com"),
    ("https://www.welcometothejungle.com/es/companies/acme/jobs/x", "welcometothejungle.com"),
    ("https://es.indeed.com/viewjob?jk=1", "indeed.com"),
    ("https://www.indeed.es/viewjob?jk=1", "indeed.es"),
    ("https://www.glassdoor.co.uk/job-listing/x", "glassdoor.co.uk"),
    ("https://www.infojobs.net/madrid/x/of-i123", "infojobs.net"),
    ("https://job-boards.greenhouse.io/acme/jobs/1", ""),
    ("https://notlinkedin.com/jobs/view/x-at-acme-1234567", ""),
    ("not a url", ""),
    ("http://[::1/jobs", ""),
])
def test_portal_of(url, portal):
    assert portal_of(url) == portal


def test_linkedin_company_comes_from_the_last_at_of_the_slug():
    hint = portal_hint("https://www.linkedin.com/jobs/view/engineer-at-scale-at-bending-spoons-4012345678/?trk=x")
    assert hint is not None and hint.company == "Bending Spoons" and hint.portal == "linkedin.com"


def test_the_stated_company_wins_over_the_slug():
    hint = portal_hint("https://www.linkedin.com/jobs/view/dev-at-acme-4012345678", company="  ACME  Corp ",
                       title=" Junior  Dev ")
    assert (hint.company, hint.title) == ("ACME Corp", "Junior Dev")


@pytest.mark.parametrize("url", [
    "https://www.linkedin.com/jobs/view/4012345678",  # no employer in the slug
    "https://www.linkedin.com/jobs/view/dev-at-acme",  # no posting id
    "https://www.linkedin.com/company/acme",  # not a posting
    "https://es.indeed.com/viewjob?jk=1",  # Indeed names the employer only in the result
    "https://job-boards.greenhouse.io/acme/jobs/1",  # not a portal
])
def test_no_hint_without_an_employer(url):
    assert portal_hint(url) is None


def test_welcome_to_the_jungle_company_slug():
    hint = portal_hint("https://www.welcometothejungle.com/companies/le-wagon/jobs/teacher_madrid")
    assert hint is not None and hint.company == "Le Wagon"


def test_a_retyped_portal_title_still_proves_the_board_lists_the_posting():
    from types import SimpleNamespace

    from ultron.seeds import lists_title

    jobs = [SimpleNamespace(title="Programador Junior – Automatización de Procesos con Camunda")]
    assert lists_title(jobs, "Programador Junior - Automatizacion de Procesos con Camunda")
    assert lists_title(jobs, "  programador junior   automatización de procesos con camunda ")
    assert not lists_title(jobs, "Programador Senior - Automatizacion de Procesos con Camunda")
    assert not lists_title(jobs, " - ")


def test_language_symbols_keep_titles_apart():
    from types import SimpleNamespace

    from ultron.seeds import lists_title

    jobs = [SimpleNamespace(title="C# Developer"), SimpleNamespace(title="C Developer")]
    assert not lists_title(jobs, "C++ Developer")
    assert lists_title(jobs, "c#  developer")
    assert lists_title([SimpleNamespace(title="Senior_C++ Engineer")], "Senior C++ Engineer")


def test_unicode_case_folding_still_matches_titles():
    from types import SimpleNamespace

    from ultron.seeds import lists_title

    assert lists_title([SimpleNamespace(title="Außendienstmitarbeiter")], "AUSSENDIENSTMITARBEITER")
