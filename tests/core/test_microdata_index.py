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
