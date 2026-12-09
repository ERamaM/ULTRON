"""Employer-hosted ATS boards: a careers page on the employer's own host that a supported vendor serves.

Some vendors serve a tenant's board on the employer's subdomain (``jobs.acme.com`` on Recruitee,
``careers.acme.com`` on Teamtailor), so the page links no vendor host and its tenant slug is unknown. A vendor
marker in the page only selects which vendor to ask, and the slug is a guess. The board is accepted only when the
vendor's public API for that slug lists a posting URL on the page's exact host that the page itself shows (the
page's own URL or one of its same-host links): a tenant at a guessed slug cannot make the employer's page show its
postings.

A careers page can also show a vendor's board through a script widget that names only a numeric account (Workable's
``whr_embed``), so the page links no board. The widget selects that vendor for the same slug guesses
(``embedded_board_guesses``); the verification judges them as guesses, which never confirm a board on their own.
"""

from __future__ import annotations

from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from ultron.core.ats.board_policy import board_is_valid
from ultron.seeds.naming import company_key, domain_slug

# Vendors whose public API reports each posting at the employer's custom domain (Recruitee ``careers_url``,
# Teamtailor RSS ``link``), with the asset CDN their hosted pages load (live: jobs.pvcase.com, careers.coverflex.com).
# A link to ``<slug>.recruitee.com`` is not a marker: such a board is followed through the link itself.
CUSTOM_DOMAIN_VENDORS: dict[str, tuple[str, ...]] = {
    "recruitee": ("recruiteecdn.com",),
    "teamtailor": ("teamtailor-cdn.com",),
}
# Vendors whose careers-page widget loads the board by script and names no tenant slug (live: kantox.com/careers).
EMBED_VENDOR_MARKERS: dict[str, tuple[str, ...]] = {
    "workable": ("workable.com/assets/embed.js", "whr_embed("),
}
MAX_SLUGS = 3
_MAX_ANCHORS = 2000


def served_vendors(html: str) -> list[str]:
    """Custom-domain vendors whose markers appear in ``html`` (a hint of which vendor to ask, never proof)."""
    low = (html or "").lower()
    return [vendor for vendor, markers in CUSTOM_DOMAIN_VENDORS.items() if any(m in low for m in markers)]


def board_slugs(company: str, host: str) -> list[str]:
    """Up to ``MAX_SLUGS`` tenant slugs to try: the host's domain label, without hyphens, and the company key."""
    label = domain_slug(host)
    slugs: list[str] = []
    for slug in (label, label.replace("-", ""), company_key(company)):
        if slug and slug not in slugs:
            slugs.append(slug)
    return slugs[:MAX_SLUGS]


def _posting_key(url: str) -> str:
    """``host/path`` of an http(s) URL (case-folded host, no trailing slash, query or fragment); ``""`` otherwise."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").lower()
    if parts.scheme not in {"http", "https"} or not host:
        return ""
    return f"{host}{parts.path.rstrip('/')}"


def page_posting_urls(page_url: str, html: str) -> set[str]:
    """``host/path`` keys of the page itself and of its links on the page's own host (relative links resolved)."""
    own = _posting_key(page_url)
    if not own:
        return set()
    host = own.split("/", 1)[0]
    keys = {own}
    if html:
        anchors = BeautifulSoup(html, "html.parser").find_all("a", href=True, limit=_MAX_ANCHORS)
        for anchor in anchors:
            key = _posting_key(_resolve_link(page_url, str(anchor["href"])))
            if key and key.split("/", 1)[0] == host:
                keys.add(key)
    return keys


def _resolve_link(page_url: str, href: str) -> str:
    """``href`` resolved against the page, or ``""`` for a malformed link (one bad anchor must not end the batch)."""
    try:
        return urljoin(page_url, href)
    except ValueError:
        return ""


def serves_page_posting(jobs, page_urls: set[str]) -> bool:
    """Whether one of the vendor's postings is a URL the employer's page shows (zero postings never match)."""
    return any(_posting_key(str(getattr(job, "apply_url", "") or "")) in page_urls for job in jobs)


def custom_domain_boards(company: str, page_url: str, html: str, *, linked: frozenset[str] = frozenset()
                         ) -> list[tuple[str, str]]:
    """``(vendor, slug)`` pairs to ask for a careers page the vendor may serve on the employer's host.

    Vendors in ``linked`` (the page links one of their boards) are skipped: the linked board is checked instead.
    """
    host = urlsplit(page_url).hostname or ""
    slugs = board_slugs(company, host)
    return [(vendor, slug) for vendor in served_vendors(html) if vendor not in linked
            for slug in slugs if board_is_valid(vendor, slug)]


def embedded_vendors(html: str) -> list[str]:
    """Vendors whose board widget markers appear in ``html`` (a hint of which vendor to guess, never proof)."""
    low = (html or "").lower()
    return [vendor for vendor, markers in EMBED_VENDOR_MARKERS.items() if any(m in low for m in markers)]


def embedded_board_guesses(company: str, page_url: str, html: str, *, linked: frozenset[str] = frozenset()
                           ) -> list[tuple[str, str]]:
    """``(vendor, slug)`` guesses for a careers page that shows a vendor's board through a script widget.

    Vendors in ``linked`` (the page links one of their boards) are skipped: the linked board is checked instead.
    """
    host = urlsplit(page_url).hostname or ""
    slugs = board_slugs(company, host)
    return [(vendor, slug) for vendor in embedded_vendors(html) if vendor not in linked
            for slug in slugs if board_is_valid(vendor, slug)]
