"""Local vacancy references on a page already read during employer verification."""

from __future__ import annotations

import json

import pytest

from ultron.core.discovery import employer_links
from ultron.core.discovery.employer_links import employer_openings

PAGE = "https://careers.acme.com/positions/open/"
TITLE = "Mechanical Design Engineer"
LINK = f'<a href="/jobs/1234">{TITLE}</a>'


def _schema(*jobs):
    nodes = [{"@type": "JobPosting", "title": TITLE, **job} for job in jobs]
    return '<script type="application/ld+json">' + json.dumps({"@graph": nodes}) + "</script>"


def test_vacancies_are_distinct_and_keep_the_actual_requisition():
    html = (
        '<a href="../../jobs/4567?utm_source=abc#foo">Mechanical <b>Design</b> Engineer</a>'
        '<a href="/jobs/4567">Mechanical Design Engineer</a>'
        '<a href="?req=V_123">Ingeniera de Procesos</a>'
        '<a href="?req=V_124">Ingeniera de Procesos</a>'
        '<a href="/stellen/mechanical-design-engineer">Mechanical Design Engineer</a>'
        '<a href="/vacancies/123e4567-e89b-12d3-a456-426614174000">Technicien</a>'
    )
    assert employer_openings(PAGE, html) == (
        ("https://careers.acme.com/jobs/4567", TITLE),
        (PAGE + "?req=V_123", "Ingeniera de Procesos"),
        (PAGE + "?req=V_124", "Ingeniera de Procesos"),
        ("https://careers.acme.com/stellen/mechanical-design-engineer", TITLE),
        ("https://careers.acme.com/vacancies/123e4567-e89b-12d3-a456-426614174000", "Technicien"),
    )


def test_literal_jobposting_links_do_not_need_a_familiar_url_pattern():
    html = _schema(
        {"url": "/ekip/ABCD"}, {"url": "/ekip/ABCD"}, {"url": "/ekip/EFGH", "validThrough": "2001-01-01"},
        {"url": PAGE}, {"url": "/jobs"}, {"url": "https://other.com/jobs/ABC"}, {"url": {"@id": "/x"}},
        {"url": "/detail", "title": None}, {"identifier": "0001"},
    )
    assert employer_openings(PAGE, html) == (("https://careers.acme.com/ekip/ABCD", TITLE),)


@pytest.mark.parametrize("target", [
    "https://[bad", "//offsite.com/jobs/123", "https://acme.com/jobs/123", "https://careers.acme.com:80/jobs/123",
    "http://careers.acme.com/jobs/123", "https://user@careers.acme.com/jobs/123", "/jobs/123?next=https://offsite.com",
    "https://careers.acme.com:0/jobs/123", "/jobs", "/careers/teams", "", "#here", "/login", "/team/contact",
    "mailto:example@example.org", "javascript:void(0)", "/jobs/345/apply", "/jobs/1234.pdf", "/jobs/123?token=abcd",
    "/jobs/123?req=abc&redirect=other", "/jobs/123?req=1&req=2", "/teams/123", "/jobs/123;hello", r"\jobs\123",
    "/jobs/123%5c", "/jobs/123%00", "/jobs/123?req=%0d", "https://careers.acme.com/positions/open/?utm_source=email",
])
def test_skip_navigation_unsafe_targets_and_the_current_page(target):
    assert not employer_openings(PAGE, f'<a href="{target}">{TITLE}</a>')


@pytest.mark.parametrize("html", [
    "<main>Verify you are human</main>" + LINK, '<meta name="robots" content="noindex, nofollow">' + LINK,
    '<meta name="robots" content="none">' + LINK, '<base href="https://other.com/">' + LINK,
    '<nav>' + LINK + '</nav>', '<div hidden>' + LINK + '</div>', '<div aria-hidden="true">' + LINK + '</div>',
    LINK.replace("<a ", '<a rel="nofollow" '), LINK.replace("<a ", '<a download '),
    LINK.replace(TITLE, ""), LINK.replace(TITLE, "role" * 100), "<template>" + LINK + "</template>",
])
def test_skip_hidden_or_unusable_evidence(html):
    assert not employer_openings(PAGE, html)


def test_oversized_pages_and_link_limits_are_bounded(monkeypatch):
    monkeypatch.setattr(employer_links, "MAX_LINKS", 2)
    assert employer_openings(PAGE, "<a href='#1'></a><a href='#2'></a>" + LINK) == ()
    monkeypatch.setattr(employer_links, "MAX_PAGE_CHARS", 20)
    assert not employer_openings(PAGE, LINK)
    assert not employer_openings("https://[invalid", LINK)


@pytest.mark.parametrize("base", ["./", PAGE, "/positions/open/"])
def test_resolve_local_base_and_preserve_slash_for_fetch(base):
    html = f'<base href="{base}"><a href="jobs/5931/?utm_source=abc#foo">Auxiliar de farmacia</a>'
    assert employer_openings(PAGE, html) == ((PAGE + "jobs/5931/", "Auxiliar de farmacia"),)


def test_card_heading_names_a_single_vacancy_and_navigation_does_not_consume_the_window():
    hidden = '<div hidden>' + LINK * 300 + '</div><div role="navigation">' + LINK + '</div>'
    card = '<article><h2>Auxiliar de farmacia</h2><a href="/jobs/4782/">Ver oferta</a></article>'
    malformed = '<article><h2>Marketing Lead</h2><a href="/jobs/333">Go</a><a href="/jobs/444">Go</a></article>'
    hits = employer_openings(PAGE, hidden + card + malformed)
    assert ("https://careers.acme.com/jobs/4782/", "Auxiliar de farmacia") in hits
    assert all(url != "https://careers.acme.com/jobs/1234" and title != "Marketing Lead" for url, title in hits)


def test_resolve_slug_with_extra_location_and_non_english_characters():
    html = """
        <a href="/empleo/auxiliar-de-farmacia">Auxiliar de farmacia · Madrid</a>
        <a href="/opportunites/ingénieur-de-production">Ingénieur de production</a>
        <a href="/opportunites/de-production">Ingénieur de production</a>
    """
    assert len(employer_openings(PAGE, html)) == 2


def test_standalone_link_does_not_inherit_the_surrounding_page_heading():
    page = f"<main><h1>Unrelated title</h1>{LINK}</main>"
    assert employer_openings(PAGE, page) == (("https://careers.acme.com/jobs/1234", TITLE),)


def test_repeated_anchors_only_deduplicate_after_a_matching_title():
    from ultron.core.discovery.demand import RoleFamilyTitles
    from ultron.stages.candidates import employer_candidates

    titles = RoleFamilyTitles.from_profile({"criteria": {"vocabulary_packs": [], "role_focus_terms": [TITLE]}})
    generic = '<a href="/jobs/1234">View details</a>'
    for details in (LINK, _schema({"url": "/jobs/1234"})):
        records = employer_openings(PAGE, generic + details + generic)
        [candidate] = employer_candidates([("Acme", records)], titles, set(), per_site=10)
        assert candidate.hit_title == TITLE


def test_invalid_base_and_unencodable_job_fields_cannot_break_the_run():
    assert not employer_openings(PAGE, '<base href="https://[bad">' + LINK)
    assert not employer_openings(PAGE, _schema({"url": "/jobs/123", "title": TITLE + "\ud800"}))
    assert not employer_openings(PAGE, _schema({"url": "/jobs/123\ud800"}))
