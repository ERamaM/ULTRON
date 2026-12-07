"""Credit for the job sources whose API terms ask for attribution: the name to show next to a link to their listing.

Remotive, Remote OK, Himalayas, Jobicy, Arbeitnow and Adzuna let ULTRON use their postings when outputs name them
and link to the listing on their site. A row from them keeps that listing URL (``listing_url``), and exports show
the source's name with it. Himalayas also asks for its ``applicationLink`` unchanged, so a saved posting it listed
keeps that link as given instead of ULTRON's normalized form.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from ultron.core.feeds.urls import COUNTRY_SLDS

# Listing host (without ``www.``) -> the name the source's terms ask outputs to show.
SOURCE_CREDITS = {
    "remotive.com": "Remotive",
    "remoteok.com": "Remote OK",
    "himalayas.app": "Himalayas",
    "jobicy.com": "Jobicy",
    "arbeitnow.com": "Arbeitnow",
}
ADZUNA = "Adzuna"  # its country sites: adzuna.es, adzuna.co.uk, adzuna.com.au, ...
# Sources whose terms ask for their application link to be used exactly as given.
UNCHANGED_LINK_SOURCES = frozenset({"Himalayas"})


def _is_adzuna(host: str) -> bool:
    name, _, rest = host.partition(".")
    labels = rest.split(".")
    return name == "adzuna" and bool(rest) and (len(labels) == 1 or (len(labels) == 2 and labels[0] in COUNTRY_SLDS))


def credited_source(url: object) -> str:
    """The name to credit for a listing page at ``url`` (``Remotive``...), or ``""`` when its site asks for none."""
    text = str(url or "").strip()
    if not text.startswith(("https://", "http://")):
        return ""
    try:
        host = (urlsplit(text).hostname or "").rstrip(".").removeprefix("www.")
    except ValueError:
        return ""
    if host in SOURCE_CREDITS:
        return SOURCE_CREDITS[host]
    return ADZUNA if _is_adzuna(host) else ""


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
