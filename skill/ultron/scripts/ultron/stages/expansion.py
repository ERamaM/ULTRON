"""Employer expansion: verify the boards of employers this run's web search and feeds showed hiring for the profile.

``discover ats`` calls ``verify_search_proposals`` before it selects seeds. Boards that a role-family web hit or
feed posting points to (``demand``) are verified first and are not limited by ``new_companies_per_run``; a role-family
hit on the employer's own site (not an ATS) is followed through its careers page, which confirms a board only by a
direct link or by serving a vendor's board on the employer's own host (``seeds.custom_domain``); that board then
joins ``demand``. ``seeds verify`` and the unattended mode use ``demanded_feed_hints`` to skip feed company names that
can only be guessed and that no role-family posting named.

The employers of the run's aggregator hits, which ``candidates add`` never fetches, are kept in
``AGGREGATOR_EMPLOYERS_FILE``; the sweep verifies up to ``AGGREGATOR_LEADS_PER_RUN`` of them by name
(``aggregator_lead_rows``) before the feed company hints, never requesting the aggregator page.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ultron import seeds as seed_store
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.demand import RoleFamilyTitles, candidate_title, demanded_hint, has_board_evidence
from ultron.core.discovery.employer_links import EMPLOYER_INDEX, Opening
from ultron.core.extractors.text import strict_challenge_html
from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import HttpClient
from ultron.seeds.ownership import company_keys
from ultron.seeds.page_hops import first_party_url
from ultron.stages.board_leads import BoardLead, collect_board_leads, record_lead_outcomes, verify_board_leads
from ultron.stages.http_factory import HOST_BLOCK_THRESHOLD, VERIFY_VENDOR_SHARE, client_for_run
from ultron.storage import runs

# Every search proposal that did not become a verified seed, with its reason (campaign C21: Iris.ai's
# proposal left no trace). A separate file: ``seeds verify`` rewrites ``seeds_unresolved.jsonl``.
SEARCH_UNRESOLVED_FILE = "search_proposals_unresolved.jsonl"
_BOARD_SOURCE_TYPE = "ats_api"
_PAGE_LINK_METHOD = "company_page"  # verified through the employer's own careers page (a direct link or a served board)
# Employer names (with the hit's title) of the run's aggregator hits, in first-seen order. Only the name and title are
# kept: a ``source_url`` would make verification open the aggregator page (``seeds.page_hops``).
AGGREGATOR_EMPLOYERS_FILE = "aggregator_employers.jsonl"
# Aggregator employers verified by name per run: each costs slug guesses on several vendors.
AGGREGATOR_LEADS_PER_RUN = 20
_AGGREGATOR_LEAD_LABEL = "Aggregator employer (guessed board)"


@dataclass
class SearchVerification:
    """What ``verify_search_proposals`` found: verified and stored boards, their raw postings and its requests.

    ``demand`` holds the ``vendor:board`` keys of boards that a demanded proposal's careers page confirmed:
    ``discover ats`` adds them to its demand boards so the seed cap cannot drop their prefetched postings.
    """

    verified: int = 0
    added: int = 0
    prefetched: dict[str, list] = field(default_factory=dict)
    demand: set[str] = field(default_factory=set)
    openings: list[tuple[str, tuple[Opening, ...]]] = field(default_factory=list)
    suggestions: list[tuple[str, tuple[Opening, ...]]] = field(default_factory=list)
    requests_by_host: dict[str, int] = field(default_factory=dict)
    requests_by_vendor: dict[str, int] = field(default_factory=dict)


def _row_board(row: Mapping[str, Any]) -> tuple[str, str] | None:
    """The ``seed_identity`` of a proposal's ``ats`` + ``board``, or ``None`` when it names no board."""
    ats = str(row.get("ats") or "").strip().lower()
    board = str(row.get("board") or "").strip()
    return seed_identity(ats, board) if ats and board else None


def _demanded(row: Mapping[str, Any], demand: frozenset[str]) -> bool:
    board = _row_board(row)
    return board is not None and ":".join(board) in demand


def first_party_site(url: str, company: str) -> str:
    """The registrable domain of ``url`` when it is the employer's own site, else ``""``.

    The site must not be an ATS, an aggregator or a blocked source, and its domain label must be the company's
    name (``careers.acme.com`` for "Acme"), the same rule ``seeds verify`` applies to a careers URL.
    """
    if not url.startswith("https://") or is_blocked_source(url) or extract_seed_from_url(url, "") is not None:
        return ""
    host = (urlparse(url).hostname or "").lower()
    reg = seed_store.registrable_domain(host)
    if not reg or is_direct_supported_ats_host(host) or is_aggregator_host(host):
        return ""
    label = seed_store.domain_slug(reg).replace("-", "")
    return reg if label and label in company_keys(company) else ""


def first_party_proposals(candidates: Iterable[Mapping[str, Any]], titles: RoleFamilyTitles) -> list[dict]:
    """Careers-URL proposals for role-family candidates hosted on their employer's own site, one per site.

    ``seeds verify`` opens that page once and confirms only an ATS board it links directly or serves on that host.
    """
    proposals: dict[str, dict] = {}
    for row in candidates:
        if row.get("source_type") in {_BOARD_SOURCE_TYPE, EMPLOYER_INDEX} or not titles.matches(candidate_title(row)):
            continue
        url = str(row.get("source_url") or "").strip()
        company = str(row.get("company_hint") or row.get("ats_company") or "").strip()
        site = first_party_site(url, company) if company else ""
        if site and site not in proposals:
            proposals[site] = {"company": company, "careers_url": url}
    return list(proposals.values())


def _ordered_proposals(rows: list, demand: frozenset[str], first_party: list[dict]) -> list[tuple[dict, bool]]:
    """``(row, demanded)`` pairs: proposals of demanded boards first, then employer sites, then the rest."""
    valid = [row for row in rows if isinstance(row, dict)]
    demanded = [(row, True) for row in valid if _demanded(row, demand)]
    others = [(row, False) for row in valid if not _demanded(row, demand)]
    # Only the very same page may also be a role-backed proposal. Sharing a company or host
    # does not transfer a posting's demand to a separate index.
    sites = {first_party_url(row["careers_url"]): row for row in first_party}
    remaining = []
    for row, _ in others:
        url = str(row.get("careers_url") or "")
        if row.get("employer_index") is True and url in sites:
            sites[url] = {**sites[url], "employer_index": True}
        else:
            remaining.append((row, False))
    return [*demanded, *((row, True) for row in sites.values()), *remaining]


@dataclass
class _Pass:
    """State of one ``verify_search_proposals`` pass: boards known, boards to store and unresolved proposals."""

    known: set[tuple[str, str]]
    result: SearchVerification = field(default_factory=SearchVerification)
    stored: list = field(default_factory=list)
    unresolved: list[dict] = field(default_factory=list)

    def record(self, row: dict, result: seed_store.VerifyResult, *, demanded: bool) -> bool:
        """Keep the board ``result`` found (a guessed board stays tagged), or list the proposal as unresolved; True
        when the request budget ran out.

        A board that a ``demanded`` proposal's careers page confirms becomes a demand board.
        """
        if result.openings and first_party_site(result.proposal.careers_url, result.proposal.company):
            target = self.result.openings if row.get("employer_index") is True else self.result.suggestions
            target.append((result.proposal.company, result.openings))
        seed = result.seed if result.status == "verified" else seed_store.stored_seed(result)
        if seed is not None:
            self.known.add(seed_identity(seed.ats, seed.board_identifier))
            self.stored.append(seed)
        if result.status == "verified" and result.seed:
            self.result.verified += 1
            if demanded and result.seed.verification.get("method") == _PAGE_LINK_METHOD:
                self.result.demand.add(":".join(seed_identity(result.seed.ats, result.seed.board_identifier)))
            # Workday verification only samples two pages: discover queries it with its own budget and locations.
            if result.seed.ats != "workday":
                self.result.prefetched[result.seed.seed_id] = list(result.jobs)
            return False
        self.unresolved.append({"company": result.proposal.company, "reason": result.reason, "proposal": row})
        return result.reason == "budget_exhausted"


def _plan_rows(rows: list[tuple[dict, bool]], known: set[tuple[str, str]], limit: int) -> list[tuple[dict, bool, str]]:
    """``(row, demanded, reason not tried)`` in order for boards not known yet, each board once.

    The reason is ``""`` for a proposal to verify. Once ``limit`` undemanded proposals are planned, every later
    proposal is ``not_tried_limit``, demanded ones included.
    """
    planned: list[tuple[dict, bool, str]] = []
    queued: set[tuple[str, str]] = set()
    tried = 0
    stop = ""
    for row, demanded in rows:
        board = _row_board(row)
        if board in known or board in queued:
            continue
        stop = stop or ("not_tried_limit" if not demanded and tried >= limit else "")
        if not stop:
            tried += not demanded
            if board is not None:
                queued.add(board)
        planned.append((row, demanded, stop))
    return planned


def _verify_planned(state: _Pass, planned: list[tuple[dict, bool, str]], *, client: HttpClient, timeout: int) -> bool:
    """Verify the ``planned`` proposals concurrently and record them in plan order; True when the budget ran out.

    Recording in plan order keeps the result independent of which verification finished first. Greenhouse boards are
    listed with their postings' text: discover reuses these postings, and without it fetch read each matching posting
    from the per-job API (a live run's DoiT and Ebury boards: 22 requests).
    """
    outcomes = iter(seed_store.verify_proposals(
        [seed_store.proposal_from_row(row) for row, _demanded, stop in planned if not stop],
        client=client, timeout=timeout, verify_only=True, include_content=True,
    ))
    budget_spent = False
    for row, demanded, stop in planned:
        result = None if stop else next(outcomes)
        if result is None:  # over the limit, or left unstarted once the request budget ran out
            budget_spent = budget_spent or not stop
            state.unresolved.append({"company": row.get("company"), "reason": stop or "not_tried_budget",
                                     "proposal": row})
        elif _row_board(row) not in state.known:  # an earlier proposal already found this board
            budget_spent = state.record(row, result, demanded=demanded) or budget_spent
        else:
            budget_spent = budget_spent or result.reason == "budget_exhausted"
    return budget_spent


def pending_board_leads(profile_slug: str, proposal_rows: Iterable[object]) -> list[BoardLead]:
    """The board leads ``verify_search_proposals`` verifies for these search proposal rows (no request).

    Boards in the profile's inventory or named by a proposal are left out.
    """
    boards = (_row_board(row) for row in proposal_rows if isinstance(row, dict))
    known = {seed_identity(s.ats, s.board_identifier) for s in seed_store.load_inventory(profile_slug)}
    return collect_board_leads({*known, *(board for board in boards if board)})


def verify_search_proposals(
    run: dict, out_dir: Path, *, timeout: int, country_scope: str,
    demand: frozenset[str] = frozenset(), first_party: list[dict] | None = None,
) -> SearchVerification:
    """Verify new ATS boards from ``seed_proposals_from_search.jsonl`` and employer sites, and save the boards.

    Proposals of ``demand`` boards and ``first_party`` sites go first and do not count toward
    ``new_companies_per_run``; the request budget still bounds them. Proposals that were not verified, including
    those left untried by that limit or an exhausted budget, are written to ``SEARCH_UNRESOLVED_FILE``. Board leads
    from earlier runs (``stages.board_leads``) are verified last, when the budget was not spent.
    """
    rows = _ordered_proposals(runs.read_jsonl(out_dir / seed_store.SEARCH_PROPOSALS_FILE), demand, first_party or [])
    state = _Pass({seed_identity(s.ats, s.board_identifier) for s in seed_store.load_inventory(run["profile_slug"])})
    leads = pending_board_leads(run["profile_slug"], (row for row, _demanded in rows))
    if not rows and not leads:
        return SearchVerification()
    client = client_for_run(run, block_threshold=HOST_BLOCK_THRESHOLD, vendor_share=VERIFY_VENDOR_SHARE,
                            stage="search_proposals", challenge_detector=strict_challenge_html)
    planned = _plan_rows(rows, state.known, run["settings"]["new_companies_per_run"])
    budget_spent = _verify_planned(state, planned, client=client, timeout=timeout)
    if rows:
        runs.write_jsonl(out_dir / SEARCH_UNRESOLVED_FILE, state.unresolved)
    out = state.result
    found = verify_board_leads(leads, client=client, timeout=timeout) if not budget_spent else None
    if found is not None:
        state.stored.extend(found.stored)
        out.verified += found.verified
        out.prefetched.update(found.prefetched)
    out.added, saved = _save(state.stored, run["profile_slug"], country_scope)
    if found is not None:
        # Only once the boards are saved: a verified lead whose seed could not be saved stays retryable.
        record_lead_outcomes(found.outcomes, seeds_saved=saved)
    out.requests_by_host = client.requests_by_host()
    out.requests_by_vendor = client.requests_by_vendor()
    return out


def _save(stored: list, profile_slug: str, country_scope: str) -> tuple[int, bool]:
    """Store the boards for the profile: ``(how many are new, whether the seed file was saved)``.

    Nothing to store counts as saved; a corrupt or unwritable seed file gives ``(0, False)``.
    """
    if not stored:
        return 0, True
    try:
        return seed_store.add_seeds(stored, profile_slug=profile_slug, country_scope=country_scope), True
    except seed_store.SeedFileError:
        return 0, False


def _feed_hint_rank(row: object, titles: RoleFamilyTitles) -> int:
    """0: the feed posting that named the company fits the role family; 1: it names a board or a site; 2: other."""
    if not isinstance(row, dict):
        return 2
    if titles.matches(str(row.get("title") or "")):
        return 0
    return 1 if has_board_evidence(row) else 2


def feed_hint_window(rows: list, profile: Mapping[str, Any] | None, limit: int | None) -> tuple[list, int]:
    """``(rows to verify, rows skipped)`` among the first ``limit`` feed hints in verification order.

    Hints whose posting title fits the profile's role family come first, then hints that name a board or a site,
    then the rest (file order kept within each group), so a window that only fits ``limit`` names spends it on
    employers a fitting posting named. ``demanded_feed_hints`` then skips the bare names in the window.
    """
    titles = RoleFamilyTitles.from_profile(profile)
    ordered = sorted(rows, key=lambda row: _feed_hint_rank(row, titles))
    window = ordered if limit is None else ordered[:limit]
    return demanded_feed_hints(window, profile, titles=titles)


def demanded_feed_hints(rows: list, profile: Mapping[str, Any] | None,
                        titles: RoleFamilyTitles | None = None) -> tuple[list, int]:
    """``(rows to verify, rows skipped)``: feed hints that name a board, a domain or a role-family posting.

    Rows that are not objects are kept so the caller still reports them as invalid proposals.
    """
    titles = titles or RoleFamilyTitles.from_profile(profile)
    kept = [row for row in rows if not isinstance(row, dict) or demanded_hint(row, titles)]
    return kept, len(rows) - len(kept)


def record_aggregator_employers(
    out_dir: Path, hit_titles: Mapping[str, str], *, demand: Mapping[str, str] | None = None,
) -> int:
    """Keep the original verification order and first title, plus one later sign of role demand per name."""
    path = out_dir / AGGREGATOR_EMPLOYERS_FILE
    rows = runs.read_jsonl(path)
    original = len(rows)
    seen = {str(row.get("company") or "").casefold(): row for row in rows}
    changed = False
    for name, title in hit_titles.items():
        key = name.casefold()
        if not key:
            continue
        if key not in seen:
            seen[key] = {"company": name, "title": title}
            rows.append(seen[key])
        row = seen[key]
        hint = (demand or {}).get(key)
        if hint and hint != row.get("title") and not row.get("demand_title"):
            row["demand_title"] = hint
            changed = True
    if changed or len(rows) > original:
        runs.write_jsonl(path, rows)
    return len(rows) - original


def aggregator_lead_rows(profile_slug: str, out_dir: Path, tried: Iterable[str]) -> list[dict]:
    """The aggregator employers to verify by name now: proposal rows with only ``company`` and ``title``.

    Employers already tried in this run (``tried``, case-folded names) or already in the profile's inventory are left
    out; at most ``AGGREGATOR_LEADS_PER_RUN`` minus those tried are returned, in first-seen order.
    """
    done = set(tried)
    room = AGGREGATOR_LEADS_PER_RUN - len(done)
    done.update(s.company.strip().casefold() for s in seed_store.load_inventory(profile_slug) if s.company)
    rows: list[dict] = []
    for row in runs.read_jsonl(out_dir / AGGREGATOR_EMPLOYERS_FILE):
        if len(rows) >= room:
            break
        name = str(row.get("company") or "").strip() if isinstance(row, dict) else ""
        if name and name.casefold() not in done:
            done.add(name.casefold())
            rows.append({"company": name, "title": str(row.get("title") or "").strip()})
    return rows


def as_aggregator_lead(result: seed_store.VerifyResult) -> AtsBoardSeed | None:
    """Label a board verified from an aggregator employer's name.

    A board that lists the hit's posting is a ``feed_hint``, like a feed company's; any other keeps the agent
    proposal's type, so ``discover ats`` queries it in this run with the agent's boards.
    """
    seed = seed_store.as_feed_company(result)
    if result.seed is None or (seed is not None and seed.source_type == seed_store.FEED_HINT_SOURCE_TYPE):
        return seed
    return result.seed.model_copy(update={"source_label": _AGGREGATOR_LEAD_LABEL})
