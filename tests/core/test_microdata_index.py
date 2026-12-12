"""Employer directory Microdata yields individual links within the same discovery limits."""

from __future__ import annotations

import pytest

from ultron.core.discovery.employer_links import MAX_LINKS, employer_openings

HOST = "https://careers.example.org"
PAGE = HOST + "/openings/"
TITLE = "Maintenance Supervisor"
NEXT = '<link itemprop="url" href="/position/91000">'


def card(content=NEXT, title=TITLE):
    return (
        '<article itemscope itemtype="http://schema.org/JobPosting">'
        f'<span itemprop="title">{title}</span>{content}</article>'
    )


def test_different_titles_and_relative_links_remain_paired_with_their_own_scope():
    html = (
        '<base href="/roles/">'
        + card('<link itemprop="url" href="91002">', "Entretien des locaux")
        + card('<meta itemprop="url" content="/puesto/MIP">', "Técnico de mantenimiento")
        + card('<link itemprop="url" href="/detail?req=2114">', "倉庫管理")
        + card('<link itemprop="url" href="91002">', "Entretien des locaux")
    )
    assert employer_openings(PAGE, html) == (
        (HOST + "/roles/91002", "Entretien des locaux"),
        (HOST + "/puesto/MIP", "Técnico de mantenimiento"),
        (HOST + "/detail?req=2114", "倉庫管理"),
    )


def test_microdata_can_fill_unused_capacity_without_displacing_anchors_or_jsonld():
    anchor = f'<a href="/jobs/123456">{TITLE}</a>'
    script = ('<script type="application/ld+json">'
              '{"@type":"JobPosting","url":"/roles/2025","title":"Analyst"}</script>')
    html = ''.join(card(NEXT.replace('91000', str(i + 1000))) for i in range(MAX_LINKS + 2))
    hits = employer_openings(PAGE, html + anchor + script)
    assert len(hits) == MAX_LINKS
    assert hits[:3] == ((HOST + "/jobs/123456", TITLE), (HOST + "/roles/2025", "Analyst"),
                        (HOST + "/position/1000", TITLE))


@pytest.mark.parametrize("markup", [
    '<div hidden>' + card() + '</div>',
    '<template>' + card() + '</template>',
    '<nav>' + card() + '</nav>',
    '<meta name="robots" content="none">' + card(),
    'Verify you are human' + card(),
    card(NEXT + '<meta itemprop="validThrough" content="2010-03-01">'),
    card(NEXT + '<time itemprop="validThrough" datetime="2010-03-01"></time>'),
    card(NEXT.replace('<link', '<link rel="nofollow"')),
    card(NEXT.replace('<link', '<link hidden')),
    card(NEXT.replace('<link', '<a rel="nofollow"') + TITLE + '</a>'),
    card(NEXT.replace('/position/91000', '//outside.example.org/position/91000')),
    card(NEXT.replace('/position/91000', 'http://careers.example.org/position/91000')),
    card(NEXT.replace('/position/91000', '/login')),
    card(NEXT.replace('/position/91000', '/news/23567')),
    card(NEXT.replace('/position/91000', '/jobs/111?next=offsite')),
    card(NEXT.replace('/position/91000', '#vacancy')),
    card(NEXT + NEXT.replace('91000', '91001')),
    card('<div itemscope itemprop="hiringOrganization" itemtype="https://schema.org/Organization">'
         + NEXT + '</div>'),
    card('') + card(title=''),
    card().replace('schema.org', 'schema.org.example.org'),
    card().replace('JobPosting', 'Event'),
    card().replace('itemscope', ''),
    card().replace('itemscope', 'itemscope itemref="other"'),
    '<div>' * 80 + card() + '</div>' * 80,
])
def test_index_references_never_borrow_from_related_entities_or_skip_the_link_policy(markup):
    assert employer_openings(PAGE, markup) == ()


def test_no_script_anchors_are_still_usable_on_employer_sites():
    fallback = f'<noscript><a href="/jobs/39127">{TITLE}</a></noscript>'
    assert employer_openings(PAGE, fallback) == ((HOST + "/jobs/39127", TITLE),)


def test_an_expired_card_does_not_reenter_via_its_visible_anchor():
    clickable = f'<a href="/position/91000" itemprop="url">{TITLE}</a>'
    assert employer_openings(PAGE, card(clickable)) == ((HOST + "/position/91000", TITLE),)
    expired = card(clickable + '<meta itemprop="validThrough" content="2010-03-01">')
    assert employer_openings(PAGE, expired) == ()


def test_different_titles_for_the_same_structured_link_are_ambiguous():
    assert not employer_openings(PAGE, card() + card(title="Director of Operations"))


def test_nested_vacancy_cards_cannot_supply_each_others_evidence():
    assert not employer_openings(PAGE, card(NEXT + card(NEXT.replace("91000", "91001"), title="Unrelated")))


@pytest.mark.parametrize("inner", [
    '<div>' * 48 + NEXT + '</div>' * 48,
    '<meta itemprop="ignore" content="value">' * 101 + NEXT,
    '<meta itemprop="url" content="">',
    '<span itemprop="url">/position/91000</span>',
    '<meta itemprop="url" content="' + "x" * 2049 + '">',
    NEXT + '<span itemprop="title" itemscope></span>',
    NEXT + '<img itemprop="title" src="/employer.png">',
    NEXT + '<span itemprop="title"><span itemscope>Another entity</span></span>',
])
def test_unbounded_or_ambiguous_properties_do_not_form_a_reference(inner):
    assert not employer_openings(PAGE, card(inner))


def test_document_lead_respects_card_expiry_and_conflicts():
    clickable = f'<a href="/position/91000.pdf" itemprop="url">{TITLE}</a>'
    assert employer_openings(PAGE, card(clickable), include_documents=True) == ((HOST + "/position/91000.pdf", TITLE),)
    expired = card(clickable + '<meta itemprop="validThrough" content="2010-03-01">')
    assert not employer_openings(PAGE, expired, include_documents=True)
    conflict = card(clickable) + card(clickable.replace(TITLE, "Director of Operations"), "Director of Operations")
    assert not employer_openings(PAGE, conflict, include_documents=True)


def test_a_visible_document_link_cannot_revive_a_stale_jsonld_posting():
    link = '<a href="/vacancy/open.pdf">Maintenance Supervisor</a>'
    script = """<script type="application/ld+json">
    {"@type":"JobPosting","url":"/vacancy/open.pdf","title":"Maintenance Supervisor","validThrough":"2009-01-20"}
    </script>"""
    assert not employer_openings(PAGE, link + script, include_documents=True)
    assert not employer_openings(PAGE, script.replace("2009", "2099"), include_documents=True)


@pytest.mark.parametrize("route", ["/jobs/download/X9920", "/files/download/7013", "/vacancy/notice.PDF"])
def test_clear_document_downloads_stay_out_of_automatic_page_reads(route):
    link = f'<a download href="{route}">{TITLE}</a>'
    plain = link.replace(" download ", " ")
    for html in (plain, link):
        assert not employer_openings(PAGE, html)
        assert employer_openings(PAGE, html, include_documents=True) == ((HOST + route, TITLE),)


@pytest.mark.parametrize("route", [
    "/files/download/7102?jobId=418", "/jobs/download/7102#section", "/files/download/home",
    "/files/download/7102.zip", "/files/download/a.xlsx", "/logout/download/7102",
])
def test_unsuitable_downloads_are_not_document_suggestions(route):
    link = f'<a href="{route}">{TITLE}</a>'
    assert not employer_openings(PAGE, link, include_documents=True)
