"""Credit for the job sources whose API terms ask for attribution: the name to show next to a link to their listing.

Remotive, Remote OK, Himalayas, Jobicy, Arbeitnow and Adzuna let ULTRON use their postings when outputs name them
and link to the listing on their site. A row from them keeps that listing URL (``listing_url``), and exports show
the source's name with it. Himalayas also asks for its ``applicationLink`` unchanged, so a saved posting it listed
keeps that link as given instead of ULTRON's normalized form. The Department for Education's Teaching
Vacancies postings carry Open Government Licence attribution.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from ultron.core.feeds.teaching_vacancies import is_teaching_vacancy_url

TEACHING_VACANCIES_CREDIT = "Department for Education (Teaching Vacancies)"
OPEN_GOVERNMENT_LICENCE = "Open Government Licence v3.0"
_TEACHING_VACANCIES_LICENCE_URL = "https://www.nationalarchives.gov.uk/doc/open-government-licence/version/3/"

# The registrable domain of each credited source's listing site -> the name its terms ask outputs to show. Only
# these exact domains and their subdomains earn credit: a lookalike (``adzuna.xyz``, ``adzuna.com.xyz``) never does.
SOURCE_CREDITS = {
    "remotive.com": "Remotive",
    "remoteok.com": "Remote OK",
    "himalayas.app": "Himalayas",
    "jobicy.com": "Jobicy",
    "arbeitnow.com": "Arbeitnow",
}
ADZUNA = "Adzuna"
# Adzuna's country sites, one per country its API serves (``ADZUNA_COUNTRIES`` of ``role_search``).
ADZUNA_DOMAINS = frozenset({
    "adzuna.at", "adzuna.be", "adzuna.ca", "adzuna.ch", "adzuna.co.nz", "adzuna.co.uk", "adzuna.co.za", "adzuna.com",
    "adzuna.com.au", "adzuna.com.br", "adzuna.com.mx", "adzuna.de", "adzuna.es", "adzuna.fr", "adzuna.in",
    "adzuna.it", "adzuna.nl", "adzuna.pl", "adzuna.sg",
})
CREDITED_DOMAINS = {**SOURCE_CREDITS, **dict.fromkeys(ADZUNA_DOMAINS, ADZUNA)}
# Sources whose terms ask for their application link to be used exactly as given.
UNCHANGED_LINK_SOURCES = frozenset({"Himalayas"})


def _credited_host(host: str) -> str:
    """The credited source of ``host`` when it is one of ``CREDITED_DOMAINS`` or a subdomain of one, else ``""``."""
    labels = host.lower().rstrip(".").split(".")
    return next((CREDITED_DOMAINS[domain] for domain in (".".join(labels[i:]) for i in range(len(labels)))
                 if domain in CREDITED_DOMAINS), "")


def credited_source(url: object) -> str:
    """The name to credit for a listing page at ``url`` (``Remotive``...), or ``""`` when its site asks for none."""
    text = str(url or "").strip()
    if is_teaching_vacancy_url(text):
        return TEACHING_VACANCIES_CREDIT
    # A backslash or credentials let a browser read another host than ``urlsplit`` does
    # ("https://evil.example\@himalayas.app/" opens evil.example): such a URL is credited to no source.
    if not text.startswith(("https://", "http://")) or "\\" in text:
        return ""
    try:
        parts = urlsplit(text)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if "@" in parts.netloc:
        return ""
    return _credited_host(host)


def licence_url(listing: object) -> str:
    """The licence to link for a Teaching Vacancies listing, or an empty string for other sources."""
    return _TEACHING_VACANCIES_LICENCE_URL if is_teaching_vacancy_url(listing) else ""


def listing_url(*urls: object) -> str:
    """The first of ``urls`` that is a listing page of a credited source, or ``""``."""
    return next((str(url).strip() for url in urls if credited_source(url)), "")


def keeps_application_link(listing: object) -> bool:
    """Whether the source of the listing at ``listing`` asks for its application link unchanged (Himalayas)."""
    return credited_source(listing) in UNCHANGED_LINK_SOURCES


def unchanged_application_url(listing: object, url: object) -> str:
    """``url`` as given when the source of ``listing`` asks for its application link unchanged, else ``""``.

    A page on a credited source's own site (a Himalayas listing given in place of an application link) is never one.
    """
    link = str(url or "").strip()
    if not link.startswith(("https://", "http://")) or credited_source(link):
        return ""
    return link if keeps_application_link(listing) else ""
