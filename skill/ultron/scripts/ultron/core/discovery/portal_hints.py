"""Employer hints from job-portal posting URLs that ULTRON never fetches.

Web search answers a broad title query with portal pages (LinkedIn, Welcome to the Jungle, Indeed...) as often as
with ATS postings. ULTRON does not fetch those portals, but the employer they name is still a lead: its own ATS
board, once verified, lists the same opening. In campaign C22 six of the valid jobs ULTRON missed were seen only on
portal pages, and Invopop, missed in six runs in a row, was among them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

# Hosts (and their subdomains) whose posting pages are portals ULTRON does not fetch.
PORTAL_HOSTS = (
    "linkedin.com",
    "welcometothejungle.com",
    "indeed.com",
    "glassdoor.com",
    "infojobs.net",
)
# Country variants of the portals above (``es.indeed.com`` is covered by the subdomain rule).
_PORTAL_HOST_PATTERN = re.compile(r"(?:^|\.)(?:indeed|glassdoor)\.(?:[a-z]{2,3})(?:\.[a-z]{2})?$")
# LinkedIn posting slug: ``<title>-at-<company>-<numeric id>``; the last ``-at-`` starts the company.
_LINKEDIN_ID = re.compile(r"-\d{6,}$")
_WTTJ_PATH = re.compile(r"^/(?:[a-z]{2}/)?companies/([a-z0-9][a-z0-9-]{0,80})/jobs/")
_MAX_COMPANY = 120
# ``source`` of a search proposal made from a portal hint: ``portal:<portal host>``.
PORTAL_SOURCE_PREFIX = "portal:"


@dataclass(frozen=True)
class PortalHint:
    """The employer and posting title a portal URL names."""

    company: str
    title: str
    portal: str


def portal_of(url: str) -> str:
    """The portal host ``url`` belongs to (``linkedin.com``...), or ``""`` when it is not a known portal."""
    try:
        host = (urlparse(url).hostname or "").lower().rstrip(".")
    except ValueError:  # a malformed URL (such as a broken IPv6 host) is not a portal; the caller rejects it
        return ""
    for portal in PORTAL_HOSTS:
        if host == portal or host.endswith("." + portal):
            return portal
    match = _PORTAL_HOST_PATTERN.search(host)
    return match.group(0).lstrip(".") if match else ""


def _slug_company(slug: str) -> str:
    return " ".join(part.capitalize() for part in slug.split("-") if part)


def _company_from_url(url: str, portal: str) -> str:
    path = unquote(urlparse(url).path or "").lower().rstrip("/")
    if portal == "linkedin.com":
        if not path.startswith("/jobs/view/"):
            return ""
        slug = path.removeprefix("/jobs/view/")
        id_match = _LINKEDIN_ID.search(slug)
        if id_match is None or "-at-" not in slug:
            return ""
        return _slug_company(slug[:id_match.start()].rpartition("-at-")[2])
    if portal == "welcometothejungle.com":
        match = _WTTJ_PATH.match(path)
        return _slug_company(match.group(1)) if match else ""
    return ""


def portal_hint(url: str, *, company: str = "", title: str = "") -> PortalHint | None:
    """The employer hint of a portal posting URL, or ``None`` when ``url`` is not on a portal or names no employer.

    The company stated next to the URL (the search result's) wins over the one parsed from the URL slug, which
    only LinkedIn posting pages and Welcome to the Jungle company job pages carry.
    """
    portal = portal_of(url)
    if not portal:
        return None
    name = " ".join(str(company or "").split())[:_MAX_COMPANY] or _company_from_url(url, portal)
    if not name:
        return None
    return PortalHint(company=name, title=" ".join(str(title or "").split()), portal=portal)
