"""On-the-fly company verification: probe vendors, judge board ownership and build seeds."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse, urlsplit, urlunsplit

from ultron.core.ats.clients import AtsClientError, fetch_vendor_jobs
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR
from ultron.core.ats.vendors import SUPPORTED_ATS_DOMAINS
from ultron.core.feeds.urls import AGGREGATOR_DOMAINS, fetch_page_links, looks_like_company_jobs_url
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import HostBlocked, HttpClient, HttpError, RequestBudgetExceeded, URLRejected
from ultron.infra.urlpolicy import admit_url
from ultron.seeds.custom_domain import custom_domain_boards, page_posting_urls, served_vendors, serves_page_posting
from ultron.seeds.inventory import (
    OTHER_COMPANY_SOURCE_TYPE,
    UNCONFIRMED_SEED_PRIORITY,
    UNCONFIRMED_SOURCE_TYPE,
    make_seed_id,
)
from ultron.seeds.naming import domain_slug, registrable_domain, slug_candidate_passes
from ultron.seeds.ownership import (
    Ownership,
    company_keys,
    guessed_board_ownership,
    is_short_name,
    linked_board_ownership,
    lists_title,
    vendor_company_display,
)

# Vendors probed by slug, in order. The bare-slug vendors added last (jobvite, bamboohr, jazzhr, factorial) cost
# about 2, 2, 1 and 2 requests per missed slug. The rest need a host
# or another explicit locator, so they are reached via an ats/board pair or a careers_url.
# Workable is never guessed either: it answers a burst of 404s for guessed accounts with HTTP 429 for every account,
# and in campaigns C16 and C17 those guesses kept it paused for the rest of the run, so 27 known Workable boards and
# a valid employer's posting pages were skipped. Its boards come from explicit proposals, careers-page links, web
# search and feeds.
PROBE_VENDORS = (
    "greenhouse",
    "lever",
    "ashby",
    "recruitee",
    "teamtailor",
    "personio",
    "pinpoint",
    "homerun",
    "breezy",
    "jobvite",
    "bamboohr",
    "jazzhr",
    "factorial",
)


@dataclass
class Proposal:
    """Company or career-site candidate proposed for ATS verification."""
    company: str
    domain: str = ""
    ats: str = ""
    board: str = ""
    careers_url: str = ""
    source_url: str = ""
    # A title from a feed can help rank candidates but does not prove ownership.
    title: str = ""


PROPOSAL_FIELDS = ("company", "domain", "ats", "board", "careers_url", "source_url", "title")


def proposal_from_row(row: dict) -> Proposal:
    """A ``Proposal`` from one JSON row (a proposals file or the agent's input), text fields stripped."""
    return Proposal(**{k: str(row.get(k) or "").strip() for k in PROPOSAL_FIELDS})


@dataclass
class VerifyResult:
    """Outcome of verifying a seed ``Proposal`` against ATS probes."""
    proposal: Proposal
    status: Literal["verified", "unresolved"]
    seed: AtsBoardSeed | None
    postings: int
    reason: str
    jobs: tuple = field(default=(), repr=False, compare=False)
    # For ``ownership_unknown`` / ``wrong_tenant``: the guessed board that answered ({ats, board, postings}).
    candidate: dict | None = None


# Guessed boards not proven to be the proposal's are still stored (their postings are real and every result's
# company comes from the posting), but last in their group: seed_yield then decides whether they stay useful.
def unconfirmed_seed(p: Proposal, ats: str, board: str, jobs, verdict: str) -> AtsBoardSeed | None:
    """Seed for a guessed board that answered without proof of ownership.

    ``wrong_tenant`` with a vendor-reported name: the board is stored under that company, tagged
    ``discovered_via:<proposal>``. Otherwise (``name_match``, ``ownership_unknown``) it keeps the proposal's
    name, tagged ``ownership:unknown``. Matching feed titles retain feed-hint priority. Other guesses get
    ``UNCONFIRMED_SEED_PRIORITY``.
    """
    try:
        seed = _build_seed(p, ats, board, len(jobs))
    except ValueError:  # vendor outside the supported Literal
        return None
    vendor_name = vendor_company_display(jobs) if verdict == "wrong_tenant" else ""
    if vendor_name:
        update = {
            "company": vendor_name,
            "tags": [f"discovered_via:{p.company}"],
            "source_type": OTHER_COMPANY_SOURCE_TYPE,
            "source_label": f"Guessed board of another company (via {p.company})",
        }
    else:
        update = {
            "tags": ["ownership:unknown"],
            "source_type": UNCONFIRMED_SOURCE_TYPE,
            "source_label": "Guessed board (ownership unknown)",
        }
    if verdict != "wrong_tenant" and lists_title(jobs, p.title):
        update.update(source_type=FEED_HINT_SOURCE_TYPE, source_label="Matching posting title (ownership unknown)")
        return seed.model_copy(update=update)
    return seed.model_copy(update={**update, "priority": UNCONFIRMED_SEED_PRIORITY})


def stored_seed(result: VerifyResult) -> AtsBoardSeed | None:
    """The seed a verification stores: the verified board, or a tagged unconfirmed guessed board.

    A verification stopped by the request budget still stores the unconfirmed board it had already found.
    """
    if result.status == "verified" or result.reason in {"ownership_unknown", "wrong_tenant"}:
        return result.seed
    if result.reason == "budget_exhausted" and result.seed is not None:
        return result.seed
    return None


def _build_seed(p: Proposal, ats: str, board: str, postings: int, *, method: str = "unconfirmed") -> AtsBoardSeed:
    return AtsBoardSeed(
        seed_id=make_seed_id(ats, board),
        company=p.company,
        ats=ats,  # type: ignore[arg-type]
        board_identifier=board,
        source_type="agent_generated",
        source_label="Agent proposal",
        source_url=p.careers_url or p.source_url,
        verification={"postings": postings, "verified_at": datetime.now(UTC).isoformat(), "method": method},
    )


FEED_PROPOSALS_FILE = "seed_proposals_from_feeds.jsonl"
SEARCH_PROPOSALS_FILE = "seed_proposals_from_search.jsonl"


FEED_HINT_SOURCE_TYPE = "feed_hint"


def as_feed_company(result: VerifyResult) -> AtsBoardSeed | None:
    """Label a board verified from a feed company name (no agent proposed it).

    When the board lists the feed posting that named the company, a posting that fit the profile, it is stored
    as ``feed_hint``: ``discover ats`` queries those right after the agent's boards instead of with the feeds.
    """
    if result.seed is None:
        return None
    if lists_title(result.jobs, result.proposal.title):
        update = {"source_type": FEED_HINT_SOURCE_TYPE, "source_label": "Feed company (lists the hinted posting)"}
    else:
        update = {"source_type": "feed_company", "source_label": "Feed company (verified)"}
    return result.seed.model_copy(update=update)


# One capped hop from a company careers page (or an aggregator posting page) to the ATS boards it links
# (MARK II seed discovery expansion pass). Totals are per ``PageHops`` (one per ``seeds verify`` call or stage).
PAGE_HOP_TOTAL = 10
PAGE_HOP_PER_HOST = 2
PAGE_HOP_MAX_BOARDS = 3
_AGGREGATOR_REGISTRABLE = frozenset(d.removeprefix("www.") for d in AGGREGATOR_DOMAINS)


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


class _DomainScopedPages:
    """``fetch_page_links`` client whose requests and redirect hops stay on the page's registrable domain or a
    supported ATS domain (a careers page that redirects to its hosted board)."""

    def __init__(self, client: HttpClient, domain: str, *, first_party: bool) -> None:
        self._client = client
        self._domain = domain
        self._domains = (domain, *SUPPORTED_ATS_DOMAINS)
        self._first_party = first_party
        # (final URL, HTML) of the last first-party page read on the employer's own domain.
        self.page: tuple[str, str] | None = None
        # The site root of a gone (404/410) first-party page that a custom-domain vendor serves; "" otherwise.
        self.gone_root = ""

    def get_text(self, url: str) -> tuple[int, str, str]:
        """Fetch ``url`` within the page's domain or a supported ATS domain (first-party pages: HTTPS only)."""
        status, final_url, text = self._client.get_text(url, allowed_domains=self._domains)
        if self._first_party and not final_url.startswith("https://"):
            return 400, "", ""
        if self._first_party and registrable_domain(final_url) != self._domain:
            text = ""  # An ATS redirect identifies the destination, never links on its tenant page.
        elif self._first_party and status < 400:
            self.page = (final_url, text or "")
        elif self._first_party and status in {404, 410} and served_vendors(text or ""):
            self.gone_root = _site_root(final_url)
        return status, final_url, text


def _site_root(url: str) -> str:
    """``https://<host>/`` of ``url``, or ``""`` when ``url`` is already that root."""
    parts = urlsplit(url)
    root = urlunsplit(("https", parts.netloc, "/", "", ""))
    return "" if parts.path in {"", "/"} else root


def _page_hop_target(p: Proposal, *, explicit: bool) -> tuple[str, str, str] | None:
    """``(url, registrable domain, kind)`` of the page to follow, kind ``company`` or ``aggregator``.

    With an explicit proposal only a ``careers_url`` that is not an ATS URL qualifies; otherwise the
    ``source_url`` (a feed posting page) does, else the ``/careers`` page of the proposal's own domain. A page is
    the company's own when it sits on the proposal's domain or, without a domain, when its domain label is the
    company key. Aggregator pages, and an agent's careers-looking ``careers_url`` on a domain that does not name
    the company, are judged as aggregators.
    """
    url = (p.careers_url if explicit else p.source_url).strip()
    if not url and not explicit and (own_domain := registrable_domain(p.domain)):
        # A company known only by its domain: its careers page links the board, whose slug no guess reaches
        # (campaign E13: Aircall's is greenhouse "aircallioinc", Talkdesk's "talkdesk2").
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
        return (_first_party_url(url), reg, "company") if reg == own and url.startswith("https://") else None
    if explicit and url.startswith("https://") and domain_slug(reg).replace("-", "") in company_keys(p.company):
        return _first_party_url(url), reg, "company"
    if explicit and looks_like_company_jobs_url(url):
        return url, reg, "aggregator"
    return None


def _first_party_url(url: str) -> str:
    parsed = urlsplit(url)
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))


# A board the vendor reports under the company's name outranks one it reports under no name, which outranks one
# it reports under another company.
_DOUBT_RANK = {"wrong_tenant": 0, "ownership_unknown": 1, "name_match": 2}


def _guess_stops(p: Proposal, *, explicit: bool) -> frozenset[str]:
    """Verdicts of a guessed board that end the guesses.

    The first answer to a short name ends guessing after domain slugs. With longer names and no title clue,
    matching or absent vendor metadata ends guessing. A compatible hinted title ends guessing separately.
    """
    if explicit:
        return frozenset()
    if is_short_name(p.company):
        return frozenset({"name_match", "ownership_unknown", "wrong_tenant"})
    if p.title:
        return frozenset()
    return frozenset({"name_match", "ownership_unknown"})


def _doubt_rank(verdict: Ownership, hinted: bool, domain_match: bool) -> tuple[bool, bool, int]:
    compatible = verdict != "wrong_tenant"
    return compatible and hinted, compatible and domain_match, _DOUBT_RANK[verdict]


def _linked_boards(links: list[str], *, first_party: bool) -> list[tuple[str, str]]:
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


def verify_proposal(
    p: Proposal, *, client: HttpClient, timeout: int, verify_only: bool = False, page_hops: PageHops | None = None,
    excluded_vendors: frozenset[str] = frozenset(), excluded_seed_ids: frozenset[str] = frozenset(),
) -> VerifyResult:
    """Probe a proposed company/URL to verify a supported ATS board seed."""
    def unresolved(reason: str) -> VerifyResult:
        return VerifyResult(p, "unresolved", None, 0, reason)

    def budget_exhausted() -> VerifyResult:
        """Stop on the global budget, keeping a guessed board that already answered (stored tagged, unconfirmed)."""
        if doubtful is None:
            return unresolved("budget_exhausted")
        _rank, _verdict, candidate, seed = doubtful
        return VerifyResult(p, "unresolved", seed, candidate["postings"], "budget_exhausted", candidate=candidate)

    successfactors = p.ats.strip().lower() == SUCCESSFACTORS_VENDOR
    pairs: list[tuple[str, str]] = []
    has_explicit = bool((p.ats.strip() and p.board.strip()) or p.careers_url.strip())
    if p.ats and p.board:
        pairs.append((p.ats.strip().lower(), p.board.strip()))
    if successfactors and not pairs and p.careers_url:
        try:
            pairs.append((SUCCESSFACTORS_VENDOR, admit_url(p.careers_url).hostname))
        except URLRejected:
            return unresolved("invalid_board")
    if p.careers_url and not successfactors:
        hit = extract_seed_from_url(p.careers_url, p.company)
        if hit is not None:
            pairs.append((hit.ats, hit.board_identifier))
    if not has_explicit and not successfactors:
        # Literal and domain slugs are probed on every vendor before any normalized guess, so "acme" on an
        # early vendor cannot preempt the company's literal "acmegmbh" board on a later one.
        primary, normalized = slug_candidate_passes(p.company, p.domain)
        passes = [primary, normalized]
        own_slug = domain_slug(p.domain)
        if own_slug and is_short_name(p.company):
            # Probe the domain slug before looser name guesses.
            passes = [[own_slug], [s for s in primary if s != own_slug], [s for s in normalized if s != own_slug]]
        for slugs in passes:
            pairs.extend((vendor, slug) for vendor in PROBE_VENDORS for slug in slugs)
    own_label = "" if has_explicit else domain_slug(p.domain)
    stop_on = _guess_stops(p, explicit=has_explicit)

    unsupported = invalid = unparseable = host_budget = vendor_budget = budget_spent = rate_limited = False
    # (rank, verdict, candidate, seed) of the best board not proven owned; its seed is still stored, tagged.
    doubtful: tuple[tuple[bool, bool, int], Ownership, dict, AtsBoardSeed | None] | None = None
    skipped_vendors = set(excluded_vendors)
    seen: set[tuple[str, str]] = set()
    answered: dict[tuple[str, str], list] = {}  # boards that answered, with their postings

    def probe(candidates: list[tuple[str, str]], mode: str, source_url: str = "", accept=None) -> VerifyResult | None:
        """Try ``candidates``; ``mode``: explicit | guess | company_page | aggregator_page.

        ``accept(jobs)``, when given, must hold for a board to be verified (its other boards are not stored)."""
        nonlocal unsupported, invalid, unparseable, host_budget, vendor_budget, budget_spent, rate_limited, doubtful
        for ats, board in candidates:
            if excluded_seed_ids and make_seed_id(ats, board) in excluded_seed_ids:
                continue
            key = seed_identity(ats, board)
            try:
                if key in seen:
                    if key not in answered:
                        continue
                    jobs = answered[key]  # a guessed board the page now links: judge it again, no new request
                elif ats in skipped_vendors:
                    continue
                else:
                    seen.add(key)
                    if verify_only:
                        jobs = fetch_vendor_jobs(ats, board, client=client, timeout=timeout, verify_only=True)
                    else:
                        jobs = fetch_vendor_jobs(ats, board, client=client, timeout=timeout)
                    answered[key] = jobs
            except RequestBudgetExceeded as exc:
                scope = getattr(exc, "scope", "global")
                if scope in {"host", "vendor"}:
                    host_budget = host_budget or scope == "host"
                    vendor_budget = vendor_budget or scope == "vendor"
                    if scope == "vendor":
                        skipped_vendors.add(ats)
                    continue
                budget_spent = True
                return None
            except AtsClientError as exc:
                if successfactors:
                    return unresolved(str(exc))
                unsupported = unsupported or str(exc) == "vendor_not_supported_yet"
                invalid = invalid or str(exc) == "invalid_board"
                unparseable = unparseable or str(exc) == "unparseable_board"
                continue
            except HttpError as exc:
                # 403/429 (or a host the client stopped calling): this board was never really checked. Other
                # boards still get their request; the client's host-scoped breaker decides what is blocked.
                if isinstance(exc, HostBlocked) or exc.status_code in (403, 429):
                    rate_limited = True
                continue
            except URLRejected as exc:
                if successfactors:
                    return unresolved(exc.reason)
                continue
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
            if mode in {"guess", "aggregator_page"} and not jobs:
                # MARK II verification_probe rule: when probing guessed slugs, an empty
                # jobs array alone is never proof that the company owns that board.
                continue
            if mode in {"guess", "aggregator_page"}:
                verdict = (guessed_board_ownership(p, jobs) if mode == "guess"
                           else linked_board_ownership(p, board, jobs))
                if mode == "aggregator_page" and verdict == "wrong_tenant":
                    continue
                hinted = verdict != "wrong_tenant" and lists_title(jobs, p.title)
                rank = _doubt_rank(verdict, hinted, board == own_label)
                if doubtful is None or rank > doubtful[0]:
                    doubtful = (rank, verdict, {"ats": ats, "board": board, "postings": len(jobs)},
                                unconfirmed_seed(p, ats, board, jobs, verdict))
                if mode == "guess" and (hinted or (verdict in stop_on and board != own_label)):
                    return None
                continue
            if mode == "company_page" and guessed_board_ownership(p, jobs) == "wrong_tenant":
                continue
            if accept is not None and not accept(jobs):
                continue
            try:
                seed = _build_seed(p, ats, board, len(jobs), method=mode)
            except ValueError:  # vendor outside the supported Literal
                continue
            if source_url:
                seed.source_url = source_url
            return VerifyResult(p, "verified", seed, len(jobs), "", tuple(jobs))
        return None

    found = probe(pairs, "explicit" if has_explicit else "guess")
    if found is not None:
        return found
    if budget_spent:
        return budget_exhausted()
    # A named SuccessFactors site never falls back to requesting a general careers page.
    target = None if successfactors else _page_hop_target(p, explicit=has_explicit)
    page_skipped = False
    page_unchecked = ""  # why the careers page (or the ATS board it redirects to) was not checked
    if target is not None:
        url, reg, kind = target
        hops = page_hops if page_hops is not None else PageHops()
        page_skipped = not hops.take((urlparse(url).hostname or "").lower())
        if not page_skipped:
            first_party = kind == "company"
            pages = _DomainScopedPages(client, reg, first_party=first_party)
            try:
                links = fetch_page_links(url, timeout, client=pages, literal_only=first_party)
                if pages.gone_root and hops.take((urlparse(url).hostname or "").lower()):
                    # An expired posting on a vendor-served employer site: its home shows the open postings. Only
                    # the custom-domain check below reads it; the boards it links are not followed.
                    fetch_page_links(pages.gone_root, timeout, client=pages, literal_only=True)
            except RequestBudgetExceeded as exc:
                scope = getattr(exc, "scope", "global")
                if scope not in {"host", "vendor"}:
                    return budget_exhausted()
                page_unchecked = f"{scope}_budget_exhausted"
                links = []
            except HostBlocked:  # the page (or the ATS board it redirects to) is blocked: not checked
                page_unchecked = "host_blocked"
                links = []
            boards = _linked_boards(links, first_party=first_party)[:PAGE_HOP_MAX_BOARDS]
            found = None
            if pages.page is not None:  # a vendor serving the employer's own host outranks other boards it links
                page_url, html = pages.page
                shown = page_posting_urls(page_url, html)
                served = custom_domain_boards(p.company, page_url, html, linked=frozenset(ats for ats, _ in boards))
                found = probe(served, "company_page", source_url=page_url,
                              accept=lambda jobs: serves_page_posting(jobs, shown))
            if found is None and not budget_spent:
                found = probe(boards, f"{kind}_page", source_url=url if kind == "company" else "")
            if found is not None:
                return found
            if budget_spent:
                return budget_exhausted()
    if doubtful is not None:
        _rank, verdict, candidate, seed = doubtful
        reason = "wrong_tenant" if verdict == "wrong_tenant" else "ownership_unknown"
        return VerifyResult(p, "unresolved", seed, candidate["postings"], reason, candidate=candidate)
    if invalid:
        return unresolved("invalid_board")
    if unsupported:
        return unresolved("vendor_not_supported_yet")
    if unparseable:
        return unresolved("unparseable_board")
    if has_explicit and rate_limited:
        return unresolved("host_blocked")
    if has_explicit and vendor_budget:
        return unresolved("vendor_budget_exhausted")
    if has_explicit and host_budget:
        return unresolved("host_budget_exhausted")
    if page_unchecked:
        return unresolved(page_unchecked)
    if page_skipped:  # the careers page was never opened: the call's page budget ran out, not the company
        return unresolved("page_budget_exhausted")
    return unresolved("no_board_found")
