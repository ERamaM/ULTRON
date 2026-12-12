"""One capped hop from a company careers page (or an aggregator posting page) to the ATS boards it links."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol
from urllib.parse import urlparse, urlsplit, urlunsplit

from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.ats.vendors import SUPPORTED_ATS_DOMAINS
from ultron.core.discovery.employer_catalog import is_catalog
from ultron.core.discovery.employer_links import Opening, employer_openings
from ultron.core.feeds.urls import AGGREGATOR_DOMAINS, looks_like_company_jobs_url
from ultron.infra.net import HttpClient
from ultron.seeds.custom_domain import served_vendors
from ultron.seeds.naming import domain_slug, registrable_domain
from ultron.seeds.ownership import company_keys
from ultron.seeds.proposal import Proposal

# One capped hop from a company careers page (or an aggregator posting page) to the ATS boards it links
# (MARK II seed discovery expansion pass). Totals are per ``PageHops`` (one per ``seeds verify`` call or stage).
PAGE_HOP_TOTAL = 10
PAGE_HOP_PER_HOST = 2
PAGE_HOP_MAX_BOARDS = 3
_AGGREGATOR_REGISTRABLE = frozenset(d.removeprefix("www.") for d in AGGREGATOR_DOMAINS)


class PageHopBudget(Protocol):
    """What a verification asks of its page-hop budget: ``PageHops`` or a per-proposal view of a shared one."""

    def take(self, host: str) -> bool:
        """Consume one page hop on ``host``; False when the budget is spent."""


@dataclass
class PageHops:
    """Careers/aggregator page fetches left: at most ``total`` pages and ``per_host`` pages per host."""

    total: int = PAGE_HOP_TOTAL
    per_host: int = PAGE_HOP_PER_HOST
    used: dict[str, int] = field(default_factory=dict)

    def take(self, host: str) -> bool:
        """Consume one host and total page-hop budget slot, returning False if exhausted."""
        if sum(self.used.values()) >= self.total or self.used.get(host, 0) >= self.per_host:
            return False
        self.used[host] = self.used.get(host, 0) + 1
        return True


class DomainScopedPages:
    """``fetch_page_links`` client whose requests and redirect hops stay on the page's registrable domain or a
    supported ATS domain (a careers page that redirects to its hosted board)."""

    def __init__(self, client: HttpClient, domain: str, *, first_party: bool) -> None:
        self._client = client
        self._domain = domain
        self._domains = (domain, *SUPPORTED_ATS_DOMAINS)
        self._first_party = first_party
        # (final URL, HTML) of the last first-party page read on the employer's own domain.
        self.page: tuple[str, str] | None = None
        self._catalog: tuple[str, str] | None = None
        # The site root of a gone (404/410) first-party page that a custom-domain vendor serves; "" otherwise.
        self.gone_root = ""

    def openings(self, proposal: Proposal) -> tuple[Opening, ...]:
        """Collect links only on the proposed employer host, never on a gone posting's fallback root."""
        source = self._catalog or self.page
        if not source or self.gone_root or not proposal.careers_url or proposal.ats or proposal.board:
            return ()
        if urlsplit(source[0]).hostname != urlsplit(proposal.careers_url).hostname:
            return ()
        return employer_openings(*source, include_documents=True)

    def get_text(self, url: str) -> tuple[int, str, str]:
        """Fetch ``url`` within the page's domain or a supported ATS domain (first-party pages: HTTPS only)."""
        status, final_url, text = self._client.get_text(url, allowed_domains=self._domains)
        if self._first_party and not final_url.startswith("https://"):
            return 400, "", ""
        if self._first_party and registrable_domain(final_url) != self._domain:
            text = ""  # An ATS redirect identifies the destination, never links on its tenant page.
        elif self._first_party and status == 200:
            if is_catalog(final_url, text or ""):
                # A description can contain arbitrary HTML, including links to unrelated boards.
                self._catalog = (final_url, text or "")
                return status, final_url, ""
            self.page = (final_url, text or "")
        elif self._first_party and status in {404, 410} and served_vendors(text or ""):
            self.gone_root = site_root(final_url)
        return status, final_url, text


def site_root(url: str) -> str:
    """``https://<host>/`` of ``url``, or ``""`` when ``url`` is already that root."""
    parts = urlsplit(url)
    root = urlunsplit(("https", parts.netloc, "/", "", ""))
    return "" if parts.path in {"", "/"} else root


def page_hop_target(p: Proposal, *, explicit: bool) -> tuple[str, str, str] | None:
    """``(url, registrable domain, kind)`` of the page to follow, kind ``company`` or ``aggregator``.

    With an explicit proposal only a ``careers_url`` that is not an ATS URL qualifies; otherwise the
    ``source_url`` (a feed posting page) does. Without either, a proposal with a domain (an explicit ``ats`` and
    ``board`` too) gets the ``/careers`` page of that domain. A page is
    the company's own when it sits on the proposal's domain or, without a domain, when its domain label is the
    company key. Aggregator pages, and an agent's careers-looking ``careers_url`` on a domain that does not name
    the company, are judged as aggregators.
    """
    url = (p.careers_url if explicit else p.source_url).strip()
    if not url and not p.careers_url.strip() and (own_domain := registrable_domain(p.domain)):
        # A company known only by its domain: its careers page links the board, whose slug no guess reaches
        # (campaign E13: Aircall's is greenhouse "aircallioinc", Talkdesk's "talkdesk2"). So does a proposal whose
        # named board missed (a live run's "greenhouse:travelperk"): verification asks this only after that board.
        url = f"https://{own_domain}/careers"
    if not url or urlparse(url).scheme not in {"http", "https"} or extract_seed_from_url(url, "") is not None:
        return None
    reg = registrable_domain(url)
    if not reg or is_direct_supported_ats_host(reg):
        return None
    if reg in _AGGREGATOR_REGISTRABLE:
        return url, reg, "aggregator"
    own = registrable_domain(p.domain)
    if own:
        return (first_party_url(url), reg, "company") if reg == own and url.startswith("https://") else None
    if explicit and url.startswith("https://") and domain_slug(reg).replace("-", "") in company_keys(p.company):
        return first_party_url(url), reg, "company"
    if explicit and looks_like_company_jobs_url(url):
        return url, reg, "aggregator"
    return None


def first_party_url(url: str) -> str:
    """URL actually requested by the employer-page hop, keeping only its origin and path."""
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))



def linked_boards(links: list[str], *, first_party: bool) -> list[tuple[str, str]]:
    """Distinct ATS boards linked from a page: only links on a vendor host, never a slug built from a name."""
    boards: list[tuple[str, str]] = []
    for link in links:
        if first_party and not link.startswith("https://"):
            continue
        try:
            host = (urlparse(link).hostname or "").lower()
        except ValueError:
            continue
        if not host or not is_direct_supported_ats_host(host):
            continue
        hit = extract_seed_from_url(link, "")
        if hit is not None and (hit.ats, hit.board_identifier) not in boards:
            boards.append((hit.ats, hit.board_identifier))
    return boards
