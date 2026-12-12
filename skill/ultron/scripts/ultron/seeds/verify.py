"""On-the-fly company verification: probe vendors, judge board ownership and build seeds."""

from __future__ import annotations

from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlparse

from ultron.core.ats.board_policy import VendorScopedClient
from ultron.core.ats.clients import AtsClientError, fetch_successfactors_jobs, fetch_vendor_jobs
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR, successfactors_host
from ultron.core.discovery.blocked_sources import is_blocked_host
from ultron.core.discovery.employer_links import Opening
from ultron.core.feeds.urls import fetch_page_links
from ultron.core.models import AtsBoardSeed
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HttpClient, URLRejected
from ultron.infra.urlpolicy import admit_url
from ultron.seeds.custom_domain import (
    custom_domain_boards,
    embedded_board_guesses,
    page_posting_urls,
    serves_page_posting,
)
from ultron.seeds.guess_deferral import (
    deferred_guesses,
    evidenced_vendors,
    guess_scope,
    guess_share,
    guesses_stopped,
    has_guess_room,
    is_long_shot,
    split_guesses,
)
from ultron.seeds.guesses import guessed_boards, legal_suffix_guesses
from ultron.seeds.inventory import (
    OTHER_COMPANY_SOURCE_TYPE,
    UNCONFIRMED_SEED_PRIORITY,
    UNCONFIRMED_SOURCE_TYPE,
    make_seed_id,
)
from ultron.seeds.naming import domain_slug
from ultron.seeds.ownership import (
    Ownership,
    guessed_board_ownership,
    is_short_name,
    linked_board_ownership,
    lists_title,
    vendor_company_display,
)
from ultron.seeds.page_hops import (
    PAGE_HOP_MAX_BOARDS,
    DomainScopedPages,
    PageHopBudget,
    PageHops,
    linked_boards,
    page_hop_target,
)
from ultron.seeds.proposal import Proposal
from ultron.storage import runs

# Verification outcomes that never checked the board: the company may be proposed again unchanged. ``vendor_paused``:
# the vendor's rate-limit pause (Workday, Workable) was running, so the board got no request in this call.
UNCHECKED_REASONS = frozenset({
    "budget_exhausted", "host_blocked", "host_budget_exhausted", "page_budget_exhausted", "vendor_budget_exhausted",
    "vendor_paused",
})


def _answers_missing_board(exc: Exception) -> bool:
    """Whether ``exc`` is a definitive answer that the board does not exist: HTTP 404/410 or the vendor's own
    not-found answer (``board_not_found``). A 5xx, a transport failure or a block leaves the board's existence open."""
    if isinstance(exc, AtsClientError):
        return str(exc) == "board_not_found"
    return isinstance(exc, HttpError) and exc.status_code in (404, 410)


def blocked_reason(client: object, exc: HostBlocked) -> str:
    """``vendor_paused`` when the block is a vendor's running rate-limit pause, else ``host_blocked``.

    Workday and Workable are only paused after two 429s: in A/B session ab-sc1 one pause on one Workday tenant put
    the call's 23 other Workday proposals ``host_blocked``, which reads as blocked for the run.
    """
    budget = getattr(client, "vendor_budget", None)
    if isinstance(exc, VendorBlocked) and budget is not None and budget.pause_remaining(exc.vendor) is not None:
        return "vendor_paused"
    return "host_blocked"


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
    openings: tuple[Opening, ...] = field(default=(), repr=False, compare=False)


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


SEARCH_PROPOSALS_FILE = runs.SEARCH_PROPOSALS_FILE
FEED_PROPOSALS_FILE = "seed_proposals_from_feeds.jsonl"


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


def _verify_successfactors_careers(
    p: Proposal, url: str, *, client: HttpClient, timeout: int,
    excluded_seed_ids: frozenset[str],
) -> VerifyResult | None:
    """Check a first-party careers origin through SuccessFactors, or fall back if its DNS does not prove the vendor."""
    try:
        board = successfactors_host(admit_url(url, allowed_ports=(443,)).hostname)
    except URLRejected:
        return None
    if board is None or make_seed_id(SUCCESSFACTORS_VENDOR, board) in excluded_seed_ids:
        return None
    try:
        scoped = VendorScopedClient(client, SUCCESSFACTORS_VENDOR, board=board)
        jobs = fetch_successfactors_jobs(board, timeout, client=scoped)
    except URLRejected as exc:
        if exc.reason == "unverified_successfactors_host":
            return None
        reason = exc.reason
    except RequestBudgetExceeded as exc:
        reason = "budget_exhausted" if exc.scope == "global" else f"{exc.scope}_budget_exhausted"
    except HostBlocked as exc:
        reason = blocked_reason(client, exc)
    except HttpError as exc:
        reason = ("host_blocked" if exc.status_code in {403, 429} else "board_not_found"
                  if _answers_missing_board(exc) else "successfactors_board_unavailable")
    except AtsClientError as exc:
        reason = str(exc)
    else:
        seed = _build_seed(p, SUCCESSFACTORS_VENDOR, board, len(jobs), method="successfactors_dns")
        seed.source_url = url
        return VerifyResult(p, "verified", seed, len(jobs), "", tuple(jobs))
    return VerifyResult(p, "unresolved", None, 0, reason)


def verify_proposal(
    p: Proposal, *, client: HttpClient, timeout: int, verify_only: bool = False, page_hops: PageHopBudget | None = None,
    excluded_vendors: frozenset[str] = frozenset(), excluded_seed_ids: frozenset[str] = frozenset(),
    guesses: list[tuple[str, str]] | None = None, include_content: bool = False,
) -> VerifyResult:
    """Probe a proposed company/URL to verify a supported ATS board seed.

    ``guesses`` replaces the ``(vendor, slug)`` pairs guessed for a company named without a board.
    ``include_content`` lists a Greenhouse board with its postings' text, for a caller that hands the verified
    board's postings on to ``discover`` (``VerifyResult.jobs``) instead of having it listed again.
    """
    openings: tuple[Opening, ...] = ()

    def unresolved(reason: str) -> VerifyResult:
        return VerifyResult(p, "unresolved", None, 0, reason, openings=openings)

    def budget_exhausted() -> VerifyResult:
        """Stop on the global budget, keeping a guessed board that already answered (stored tagged, unconfirmed)."""
        if doubtful is None:
            return unresolved("budget_exhausted")
        _rank, _verdict, candidate, seed = doubtful
        return VerifyResult(p, "unresolved", seed, candidate["postings"], "budget_exhausted", candidate=candidate, openings=openings)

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
            # The URL's case wins over the same board proposed in another case: some vendors (Lever) match board
            # tokens case-sensitively, and a board is requested once per identity.
            hit_key = seed_identity(hit.ats, hit.board_identifier)
            pairs = [(ats, hit.board_identifier if seed_identity(ats, board) == hit_key else board) for ats, board in pairs]
            pairs.append((hit.ats, hit.board_identifier))
    # Low-yield vendors are guessed last, after the careers page, and only a few times without evidence. Explicit
    # ``guesses`` are tried as given: their caller orders and defers them itself (``stages.board_leads``).
    main_guesses: list[tuple[str, str]] = []
    low_yield: list[tuple[str, str]] = []
    if not has_explicit and not successfactors:
        main_guesses, low_yield = split_guesses(guessed_boards(p.company, p.domain)) if guesses is None else (
            list(guesses), [])
    # Boards the proposal names (``ats`` + ``board``, or an ATS ``careers_url``), and those that answered they do not
    # exist (``_answers_missing_board``).
    named_boards = {seed_identity(ats, board) for ats, board in pairs}
    missing_boards: set[tuple[str, str]] = set()
    pairs.extend(main_guesses)
    own_label = "" if has_explicit else domain_slug(p.domain)
    stop_on = _guess_stops(p, explicit=has_explicit)

    unsupported = invalid = unparseable = host_budget = vendor_budget = budget_spent = rate_limited = False
    paused = False  # a board skipped only because its vendor's rate-limit pause was running
    stopped = False  # a guess answered in a way that ends guessing
    # (rank, verdict, candidate, seed) of the best board not proven owned; its seed is still stored, tagged.
    doubtful: tuple[tuple[bool, bool, int], Ownership, dict, AtsBoardSeed | None] | None = None
    skipped_vendors = set(excluded_vendors)
    seen: set[tuple[str, str]] = set()
    answered: dict[tuple[str, str], list] = {}  # boards that answered, with their postings
    evidence: frozenset[str] = frozenset()  # low-yield vendors the proposal or its careers page points to

    def probe(candidates: list[tuple[str, str]], mode: str, source_url: str = "", accept=None) -> VerifyResult | None:
        """Try ``candidates``; ``mode``: explicit | guess | company_page | aggregator_page.

        ``accept(jobs)``, when given, must hold for a board to be verified (its other boards are not stored)."""
        nonlocal unsupported, invalid, unparseable, host_budget, vendor_budget, budget_spent, rate_limited, doubtful
        nonlocal stopped, paused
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
                elif mode == "guess" and (guesses_stopped(client, ats) or not p.title and not has_guess_room(
                        client, ats, guess_share(ats, evidence))):
                    # The run's guess share of this vendor is spent: not checked. A name a posting gave (feed hints
                    # and aggregator leads, a capped few per run) still gets its guesses within the verify share.
                    # A long shot skipped by its smaller share leaves the company checked: in a live balanced run,
                    # once one low-yield vendor's share was spent, seven companies whose other vendors had all
                    # answered 404 were reported vendor_budget_exhausted. Guesses a rate limit stopped are skipped
                    # the same way.
                    vendor_budget = vendor_budget or not is_long_shot(ats, evidence)
                    continue
                else:
                    seen.add(key)
                    with guess_scope(client) if mode == "guess" else nullcontext():
                        jobs = fetch_vendor_jobs(ats, board, client=client, timeout=timeout, verify_only=verify_only,
                                                 include_content=include_content)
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
                if _answers_missing_board(exc):
                    missing_boards.add(key)
                unsupported = unsupported or str(exc) == "vendor_not_supported_yet"
                invalid = invalid or str(exc) == "invalid_board"
                unparseable = unparseable or str(exc) == "unparseable_board"
                continue
            except HttpError as exc:
                # 403/429 (or a host the client stopped calling): this board was never really checked. Other
                # boards still get their request; the client's host-scoped breaker decides what is blocked.
                if isinstance(exc, HostBlocked) and blocked_reason(client, exc) == "vendor_paused":
                    paused = True
                elif isinstance(exc, HostBlocked) or exc.status_code in (403, 429):
                    rate_limited = True
                elif _answers_missing_board(exc):
                    missing_boards.add(key)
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
                    stopped = True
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
            return VerifyResult(p, "verified", seed, len(jobs), "", tuple(jobs), openings=openings)
        return None

    found = probe(pairs, "explicit" if has_explicit else "guess")
    if found is not None:
        return found
    if budget_spent:
        return budget_exhausted()
    # A named SuccessFactors site never falls back to requesting a general careers page.
    target = None if successfactors else page_hop_target(p, explicit=has_explicit)
    page_skipped = False
    page_unchecked = ""  # why the careers page (or the ATS board it redirects to) was not checked
    links: list[str] = []
    if target is not None:
        url, reg, kind = target
        hops: PageHopBudget = page_hops if page_hops is not None else PageHops()
        host = (urlparse(url).hostname or "").lower()
        if is_blocked_host(host):
            return unresolved("blocked_source")
        page_skipped = not hops.take(host)
        if not page_skipped:
            first_party = kind == "company"
            if first_party and p.careers_url.strip() and SUCCESSFACTORS_VENDOR not in skipped_vendors:
                recovered = _verify_successfactors_careers(
                    p, url, client=client, timeout=timeout, excluded_seed_ids=excluded_seed_ids,
                )
                if recovered is not None:
                    return budget_exhausted() if recovered.reason == "budget_exhausted" else recovered
            pages = DomainScopedPages(client, reg, first_party=first_party)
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
            except HostBlocked as exc:  # the page (or the ATS board it redirects to) is blocked: not checked
                page_unchecked = blocked_reason(client, exc)
                links = []
            boards = linked_boards(links, first_party=first_party)[:PAGE_HOP_MAX_BOARDS]
            found = None
            if pages.page is not None:  # a vendor serving the employer's own host outranks other boards it links
                if include_content:
                    openings = pages.openings(p)
                page_url, html = pages.page
                shown = page_posting_urls(page_url, html)
                served = custom_domain_boards(p.company, page_url, html, linked=frozenset(ats for ats, _ in boards))
                found = probe(served, "company_page", source_url=page_url,
                              accept=lambda jobs: serves_page_posting(jobs, shown))
            if found is None and not budget_spent:
                found = probe(boards, f"{kind}_page", source_url=url if kind == "company" else "")
            if found is None and not budget_spent and pages.page is not None:
                # A board widget that names no slug (Workable's): its vendor's slug guesses, judged as guesses.
                probe(embedded_board_guesses(p.company, *pages.page, linked=frozenset(ats for ats, _ in boards)),
                      "guess")
            if found is not None:
                return found
            if budget_spent:
                return budget_exhausted()
    evidence = evidenced_vendors(p, links)
    if not stopped and (found := probe(deferred_guesses(low_yield, evidence), "guess")):
        return found
    if not stopped and doubtful is None and not budget_spent and p.title and (main_guesses or low_yield):
        # A name a fitting posting gave, with no board under any of its slugs: its board may add a legal form.
        probe(legal_suffix_guesses(p.company), "guess")
    if budget_spent:
        return budget_exhausted()
    if doubtful is not None:
        _rank, verdict, candidate, seed = doubtful
        reason = "wrong_tenant" if verdict == "wrong_tenant" else "ownership_unknown"
        return VerifyResult(p, "unresolved", seed, candidate["postings"], reason, candidate=candidate, openings=openings)
    if invalid:
        return unresolved("invalid_board")
    if unsupported:
        return unresolved("vendor_not_supported_yet")
    if unparseable:
        return unresolved("unparseable_board")
    if has_explicit and rate_limited:
        return unresolved("host_blocked")
    if has_explicit and paused:
        return unresolved("vendor_paused")
    if has_explicit and vendor_budget:
        return unresolved("vendor_budget_exhausted")
    if has_explicit and host_budget:
        return unresolved("host_budget_exhausted")
    if page_unchecked:
        return unresolved(page_unchecked)
    if (target is None or page_skipped) and (vendor_budget or host_budget):
        # Guessed boards the run's vendor or host budget kept from being requested, and no careers page checked
        # instead: the company was never really checked.
        return unresolved("vendor_budget_exhausted" if vendor_budget else "host_budget_exhausted")
    if page_skipped:  # the careers page was never opened: the call's page budget ran out
        # Every named board answered that it does not exist (404/410 or the vendor's not-found answer): say so, not
        # only that the page fallback went unchecked (A/B sessions ab-bk2 and ab-sc2). A board that failed otherwise
        # (a 5xx, a transport error) was never shown missing, so the outcome stays one a later call retries.
        missing = has_explicit and named_boards and named_boards <= missing_boards
        return unresolved("board_not_found" if missing else "page_budget_exhausted")
    return unresolved("no_board_found")
