"""Portfolio-wide discovery from employer-run vacancy catalogues, without visiting links."""

from __future__ import annotations

import json

import pytest

from ultron.core.discovery.employer_links import MAX_LINKS, employer_openings

HOST = "https://careers.acme.com"
PAGE = f"{HOST}/openings.xml"
TITLE = "Manufacturing Engineer"
TARGET = f"{HOST}/jobs/7789"
ATOM = "http://www.w3.org/2005/Atom"
SITEMAP = "http://www.sitemaps.org/schemas/sitemap/0.9"


def _rss(url=TARGET, title=TITLE, *, other=""):
    return f"<rss><channel><item><title>{title}</title><link>{url}</link>{other}</item></channel></rss>"


def _atom(links, attrs=""):
    return f'<feed xmlns="{ATOM}" {attrs}><entry><title>{TITLE}</title>{links}</entry></feed>'


def _urls(*links, namespace=SITEMAP):
    listing = "".join(f"<url><loc>{url}</loc></url>" for url in links)
    return f'<urlset xmlns="{namespace}">{listing}</urlset>'


def _job(**fields):
    return {"@type": "JobPosting", "title": TITLE, "url": TARGET, **fields}


def test_rss_uses_the_link_and_never_uses_description_anchors_as_vacancies():
    payload = _rss(other=f'<description><![CDATA[<a href="/jobs/1234">{TITLE}</a>]]></description>')
    assert employer_openings(PAGE, payload) == ((TARGET, TITLE),)
    assert employer_openings(HOST + "/openings", '<?xml version="1.0"?>' + _rss()) == ((TARGET, TITLE),)
    assert employer_openings(PAGE, _rss(title="Ingénieur de procédés")) == ((TARGET, "Ingénieur de procédés"),)


def test_atom_requires_one_alternate_job_link_and_ignores_attachment_and_self():
    links = f'<link rel="self" href="{PAGE}"/><link rel="alternate" href="{TARGET}"/>'
    assert employer_openings(PAGE, _atom(links)) == ((TARGET, TITLE),)
    assert employer_openings(HOST + "/posts", _atom(f'<link href="{TARGET}"/>')) == ((TARGET, TITLE),)
    assert not employer_openings(PAGE, _atom(links + f'<link href="{HOST}/jobs/9172"/>'))
    assert not employer_openings(PAGE, _atom(f'<link rel="enclosure" href="{TARGET}"/>'))


def test_sitemap_titles_are_only_hints_from_individual_job_routes():
    one = HOST + "/jobs/materiel-engineer-12345/"
    two = HOST + "/en/positions/Design-Engineer/67890"
    three = HOST + "/jobs/Analista-de-Log%C3%ADstica-MX31"
    docs = _urls(one, two, three, TARGET, one, HOST + "/policy/senior-data-analyst",
                 HOST + "/jobs/apply", HOST + "/login/jobs/senior-data-analyst",
                 HOST + "/jobs/all", "https://other.example/jobs/materials-engineer")
    assert employer_openings(PAGE, docs) == (
        (one, "materiel engineer 12345"), (two, "Design Engineer"), (three, "Analista de Logística MX31"),
    )


@pytest.mark.parametrize("payload", [
    [_job()], {"@graph": [_job()]}, _job(**{"@type": ["Thing", "https://schema.org/JobPosting"]}),
    {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "item": _job()}]},
])
def test_standalone_structured_postings_use_the_same_rules_as_embedded_ones(payload):
    assert employer_openings(HOST + "/vacancies", json.dumps(payload)) == ((TARGET, TITLE),)


def test_standalone_structured_records_do_not_turn_closed_or_unrelated_rows_into_leads():
    items = [_job(validThrough="2000-01-01"), _job(url="https://elsewhere.com/jobs/9989"),
             _job(**{"@type": "Organization"}), _job(title=None), _job(url={"@id": TARGET})]
    assert not employer_openings(HOST + "/jobs.json", json.dumps(items))


@pytest.mark.parametrize("payload", [
    _rss("https://elsewhere.com/jobs/7642"), _rss("http://careers.acme.com/jobs/9381"),
    _rss(HOST + "/jobs"), _rss(HOST + "/jobs/1234?token=short"), _rss(HOST + "/blog/update"),
    _rss(other=f"<link>{HOST}/jobs/9846</link>"), _rss().replace("link>", "guid>"),
    _rss(title=""), _rss(title="x" * 201), _rss(title="<i>Title</i>"), _rss("/jobs/3434"),
    _atom('<link href="/jobs/4488"/>', 'xml:base="https://other.example/"'),
    _urls(TARGET, namespace="urn:random"), _urls(HOST + "/jobs/1234567890123456", namespace=""),
    "<sitemapindex><sitemap><loc>https://careers.acme.com/jobs.xml</loc></sitemap></sitemapindex>",
    f'<!DOCTYPE rss [<!ENTITY sample "aa">]>{_rss()}',
    f'<rss><channel><item><title>{TITLE}</title><link>{TARGET}</link></item><a href="{TARGET}">{TITLE}</a>',
    f'<html><a href="{TARGET}">{TITLE}</a></html>', "", "{bad", f'{{"content": "<a href=\\"{TARGET}\\">{TITLE}</a>"}}',
])
def test_catalogue_rejects_non_posting_entries_and_never_reinterprets_broken_data_as_markup(payload):
    assert not employer_openings(PAGE, payload)


def test_catalogue_entry_limit_is_applied_before_accepting_a_late_job():
    item = "<item><title>Office Manager</title><link>https://careers.acme.com/jobs/2013</link></item>"
    last = f"<item><title>{TITLE}</title><link>{TARGET}</link></item>"
    xml = "<rss><channel>" + MAX_LINKS * item + last + "</channel></rss>"
    assert employer_openings(PAGE, xml) == ((HOST + "/jobs/2013", "Office Manager"),)


@pytest.mark.parametrize("lead", ['<!doctype html><!-- <rss> -->', '<!DOCTYPE   HTML>', '[EN] ', '<?xml version="1.0"?>\n'])
def test_ordinary_html_preambles_remain_html(lead):
    markup = f'{lead}<html><a href="{TARGET}">{TITLE}</a></html>'
    assert employer_openings(HOST + "/careers", markup) == ((TARGET, TITLE),)


def test_prefixed_feed_after_a_header_or_comment_does_not_need_a_file_extension():
    feed = (
        '<?xml version="1.0"?><!-- generated -->'
        f'<atom:feed xmlns:atom="{ATOM}"><atom:entry><atom:title>{TITLE}</atom:title>'
        f'<atom:link href="{TARGET}"/></atom:entry></atom:feed>'
    )
    assert employer_openings(HOST + "/feed", feed) == ((TARGET, TITLE),)


def test_named_job_routes_include_localized_titles_and_alphanumeric_requisitions():
    url = HOST + "/es/ofertas-de-empleo/analista-de-datos/MX7789"
    assert employer_openings(PAGE, _urls(url)) == ((url, "analista de datos"),)
    assert employer_openings(PAGE, _rss(HOST + "/es/vacantes/7789", "Analista de Datos"))
    assert employer_openings(PAGE, _rss(HOST + "/de/stellenangebote/9876", "Pflegefachkraft"))


@pytest.mark.parametrize("markup", [
    _rss(HOST + "/blog/manufacturing-engineer"),
    _rss(HOST + "/marketing/manufacturing-engineer"),
    _rss(HOST + "/news/jobs/manufacturing-engineer"),
    json.dumps([_job(**{"@type": "https://marketing.example/JobPosting"})]),
    json.dumps([_job(url=HOST + "/legal/privacy-policy")]),
    _urls(HOST + "/news/jobs/plant-engineer-7789"),
    _urls("https://[bad", HOST + "/jobs/123456"),
])
def test_role_like_titles_on_other_pages_do_not_use_slots(markup):
    assert not employer_openings(PAGE, markup)


@pytest.mark.parametrize("route", ["/es/ofertas-de-empleo/7789", "/offres-emploi/DE9284", "/vagas-de-emprego/12345",
                                   "/join-us/12345", "/oferta-de-empleo/8765", "/jobs/offres-emploi/99"])
def test_sitemaps_cannot_turn_a_directory_name_into_a_title(route):
    assert not employer_openings(PAGE, _urls(HOST + route))


def test_invalid_xml_catalogue_at_an_extensionless_url_never_becomes_html():
    markup = f'<!DOCTYPE rss><rss><channel><a href="{TARGET}">{TITLE}</a></channel></rss>'
    assert not employer_openings(HOST + "/openings", markup)


def test_a_number_beyond_the_json_decoder_limit_yields_no_links():
    markup = '{"tracking":' + "9" * 8000 + "}"
    assert not employer_openings(HOST + "/openings", markup)
