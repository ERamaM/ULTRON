"""Credit for the job sources whose API terms ask for attribution: the name to show next to a link to their listing.

Remotive, Remote OK, Himalayas, Jobicy, Arbeitnow and Adzuna let ULTRON use their postings when outputs name them
and link to the listing on their site. A row from them keeps that listing URL (``listing_url``), and exports show
the source's name with it.
"""

from __future__ import annotations

from urllib.parse import urlsplit

# Listing host (without ``www.``) -> the name the source's terms ask outputs to show.
SOURCE_CREDITS = {
    "remotive.com": "Remotive",
    "remoteok.com": "Remote OK",
    "himalayas.app": "Himalayas",
    "jobicy.com": "Jobicy",
    "arbeitnow.com": "Arbeitnow",
}
ADZUNA = "Adzuna"  # its country sites: adzuna.es, adzuna.co.uk, ...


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
    return ADZUNA if host.split(".")[0] == "adzuna" and "." in host else ""


def listing_url(*urls: object) -> str:
    """The first of ``urls`` that is a listing page of a credited source, or ``""``."""
    return next((str(url).strip() for url in urls if credited_source(url)), "")
