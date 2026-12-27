"""``ultron inspect``: open many postings, boards and companies at once and return compact dossiers.

The agent hands over the URLs its web searches found (postings, aggregator pages or ATS boards, each with the
company when it knows it) and company names. ULTRON follows aggregators to the employer's posting, reads each
posting the way ``fetch`` does, lists boards and companies against the profile, and flags every posting against
the profile's memory. Postings on one ATS board are read together: when the board's API carries each posting's
text (Ashby, Lever) one request reads them all, and the board's other matching postings come back too.

Every unit of work runs in parallel with its own client; a shared host gate keeps any host to one request at a
time, spaced across clients, and one vendor budget holds for the whole call. The reply lists only ``open`` and
``listed`` postings by default, with counts and short lists of what else happened.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ultron.core import presets
from ultron.core.ats.page_access import RATE_LIMITED_PAGES
from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.decision.unit import load_allowed_domains
from ultron.core.discovery.employer_routes import confirms_employer_detail
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.attribution import listing_url, unchanged_application_url
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import AtsBoardSeed
from ultron.core.text_clean import clean_text
from ultron.infra import home
from ultron.infra.http_errors import RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HostGate
from ultron.infra.vendor_budget import VendorBudget
from ultron.profiles import store as profile_store
from ultron.seeds.inventory import (
    confirmed_board_claims,
    inventory_rows,
    is_unconfirmed_board,
    make_seed_id,
    unconfirmed_board_ids,
)
from ultron.stages.candidates import candidate_identity
from ultron.stages.discover import seed_key
from ultron.stages.fetch import fetch_posting, posting_status, successfactors_pages_for_inventory
from ultron.stages.http_factory import HOST_BLOCK_THRESHOLD, client_for_run, load_vendor_budget
from ultron.stages.role_feeds import remember_resolutions
from ultron.stages.scout_finds import memory_flags, web_candidate
from ultron.stages.scout_resolve import classify_find, resolve_aggregator
from ultron.toolkit.aggregators import aggregator_company
from ultron.toolkit.boards import (
    NETWORK_ERRORS,
    PAYLOAD_ERRORS,
    TEXT_VENDORS,
    board_detail_rejection,
    board_dossiers,
    cache_row,
    company_dossiers,
    list_board,
)
from ultron.toolkit.compact_evidence import select_evidence_response
from ultron.toolkit.dossier import ProfileContext, failed_dossier, posting_dossier
from ultron.toolkit.evidence_cache import cached_detail, confirmed_closures, recent_gather_rows
from ultron.toolkit.gather_session import CACHE_DIR, discard_pending, gather_metadata_path
from ultron.toolkit.live_boards import LIVE_VENDORS, LiveBoards
from ultron.toolkit.posting_cache import append_cache_rows, read_cache_rows
from ultron.toolkit.source_order import posting_reserve

MAX_URLS = 100
MCP_INSPECTION_SECONDS = 100.0
MAX_SAME_BOARD = 10
MAX_COMPANIES = 20
WORKERS = 8
CACHE_FILE = "inspected.jsonl"
SHOWN = ("open", "listed")
CHECK_FIELDS = ("id", "url", "found_at", "status", "reason", "title", "company", "location", "memory")
STATUS_ORDER = {"open": 0, "listed": 1}
WORK_ORDER = {"board_postings": 0, "board": 0, "postings": 1, "partial": 1, "aggregator": 2, "company": 3}
PARTIAL_UNAVAILABLE_LIMIT = 2


def _is_unavailable_partial_detail(dossier: dict) -> bool:
    """Return True when a partial-board detail read could not retrieve a job detail."""
    status = dossier.get("status")
    return status in {"failed", "closed"} or (
        status == "unusable" and dossier.get("reason") != "out_of_review_scope"
    )


def run_context(profile_slug: str, preset: str) -> dict:
    """The run-like context the stage helpers read: the profile snapshot and the preset's settings."""
    return {"profile_slug": profile_slug, "profile_snapshot": profile_store.load_search_profile(profile_slug),
            "settings": presets.resolve(preset)}


# Path words of a board's home page, never a posting's own slug.
BOARD_PATH_WORDS = frozenset({"jobs", "careers", "career", "embed", "job-board", "openings", "positions", "vacancies",
                              "en", "en-us", "en-gb", "es", "de", "fr", "it", "nl", "pt"})
# Board-home path words of vendors whose board pages have their own shape.
VENDOR_BOARD_WORDS = {
    "occupop": frozenset({"api", "jobs-frame"}),
    "taleo": frozenset({"careersection", "jobsearch.ftl", "moresearch.ftl", "joblist.ftl"}),
}


def is_board_url(url: str) -> bool:
    """Whether ``url`` is a supported ATS board's home rather than one posting on it.

    A board home's path holds only the board identifier and generic words (``/jobs``, a locale); anything else,
    such as a slug-only posting on a vendor without job IDs, is a posting.
    """
    seed = extract_seed_from_url(url, "")
    if seed is None or not canonical_job_identity(url).identity_key.startswith("url:"):
        return False
    board_words = {part for part in str(seed.board_identifier).casefold().split("/") if part}
    board_words |= BOARD_PATH_WORDS | VENDOR_BOARD_WORDS.get(seed.ats, frozenset())
    segments = [part for part in urlsplit(url).path.casefold().split("/") if part]
    return all(part in board_words for part in segments)


def as_targets(urls: Iterable[Any], *, limit: int = MAX_URLS) -> list[tuple[str, str]]:
    """``(url, company)`` pairs from plain URLs or ``{"url", "company"}`` mappings, unique, at most the requested limit."""
    out: dict[str, str] = {}
    for item in urls:
        url, company = (item.get("url"), item.get("company")) if isinstance(item, dict) else (item, "")
        url = str(url or "").strip()
        if url:
            out.setdefault(url, clean_text(company))
        if len(out) >= limit:
            break
    return list(out.items())


class _Work:
    """One unit of network work: the postings of one host or one ATS board, one board home, one aggregator page,
    or one company."""

    def __init__(self, kind: str, items: list, seed: AtsBoardSeed | None = None) -> None:
        self.kind, self.items, self.seed = kind, items, seed


def _plan(targets: list[tuple[str, str]], companies: Iterable[str]) -> tuple[list[_Work], list[dict]]:
    """Group the inputs into units of work; URLs ULTRON may not fetch become dossiers at once."""
    by_host: dict[str, list] = {}
    by_board: dict[str, _Work] = {}
    work: list[_Work] = []
    early: list[dict] = []
    for url, company in targets:
        found = classify_find(url)
        seed = extract_seed_from_url(url, company) if found.outcome == "ats_posting" else None
        if found.outcome == "rejected":
            early.append(failed_dossier(url, "rejected", found.reason))
        elif found.outcome == "aggregator":
            work.append(_Work("aggregator", [(url, company)]))
        elif seed is not None and is_board_url(url):
            work.append(_Work("board", [url], seed))
        elif seed is not None:
            by_board.setdefault(seed_key(seed), _Work("board_postings", [], seed)).items.append((url, company))
        else:
            by_host.setdefault(domain_of(normalize_url(url)), []).append((url, company))
    work.extend(by_board.values())
    work.extend(_Work("postings", items) for items in by_host.values())
    names = list(dict.fromkeys(clean_text(c) for c in companies if clean_text(c)))[:MAX_COMPANIES]
    work.extend(_Work("company", [name]) for name in names)
    return work, early


def inspection_candidate(url: str, source_type: str, boards: dict[str, str]):
    """Create the inspection candidate with its known canonical ATS board, if any."""
    candidate = web_candidate(url, {}, "inspect", source_type)
    if board := boards.get(candidate.normalized_url):
        candidate.source_type, candidate.source_key = "ats_api", board
    return candidate


class InspectionSession:
    """Runs units of work in parallel; each has its own client, all share one host gate and one vendor budget."""

    def __init__(self, run: dict, detail: bool, boards: dict[str, str], *,
                 gate: HostGate | None = None, vendor_budget: VendorBudget | None = None,
                 skip_identity: Callable[[str], bool] | None = None,
                 max_fallbacks: int | None = None, deadline: float | None = None,
                 gather_boards: set[str] | None = None, cached: dict[str, dict] | None = None,
                 detail_titles: dict[str, str] | None = None, postings_only: bool = False,
                 partial_titles: dict[str, str] | None = None, protect_follow_up: bool = False,
                 workers: int = WORKERS, paced_vendors: frozenset[str] = frozenset(),
                 live: LiveBoards | None = None) -> None:
        self.run, self.detail, self.workers = run, detail, workers
        # Vendors that limit all their customers' boards together: their pages are read one at a time.
        self.paced_vendors = paced_vendors
        # What a ``postings_only`` session still takes from the boards it can read with one request.
        self.live = live
        # The inspect cache by identity: a link that redirects to another posting keeps the credit recorded for it.
        self.cached = cached or {}
        self.detail_titles = detail_titles or {}
        self.partial_titles = partial_titles or {}
        self.protect_follow_up = protect_follow_up
        self.postings_only = postings_only
        rows = inventory_rows(None)
        self.claims = confirmed_board_claims(rows)
        self.unconfirmed_boards = unconfirmed_board_ids(rows)
        self.unverified_identities = unverified_posting_identities(self.cached)
        self.context = ProfileContext(run["profile_snapshot"], run["profile_slug"])
        self.skip_identity = skip_identity
        self.max_fallbacks, self.deadline = max_fallbacks, deadline
        self.gather_boards = gather_boards
        self.timeout = run["settings"]["ats_api_timeout"]
        self.allowed = load_allowed_domains()
        self.successfactors_pages = successfactors_pages_for_inventory()
        self.boards = boards  # normalized posting URL -> the "vendor:board" a board listed it on
        self.gate = gate if gate is not None else HostGate()
        self.vendor_budget = vendor_budget or load_vendor_budget(run)
        # Aggregator pages followed, written to disk once at the end of the call (never from parallel threads).
        self.resolutions: dict[str, str] = {}
        self.closures: list[dict] = []
        self.fallbacks: set[str] = set()
        self._lock = threading.Lock()

    def _client(self, unit: _Work):
        reserve = 0
        if self.protect_follow_up and unit.kind == "partial":
            reserve = posting_reserve(unit.seed.ats if unit.seed else None)
        return client_for_run(self.run, block_threshold=HOST_BLOCK_THRESHOLD, gate=self.gate,
                              vendor_budget=self.vendor_budget, deadline=self.deadline, request_reserve=reserve)

    def _run_unit(self, unit: _Work) -> tuple[list[dict], list[dict], list[dict], int]:
        """``(dossiers, cache rows, misses, requests)`` for one unit of work."""
        with self._client(unit) as client:
            return self._run(unit, client)

    def _run(self, unit: _Work, client) -> tuple[list[dict], list[dict], list[dict], int]:
        misses: list[dict] = []
        if unit.kind == "company":
            dossiers, cache, miss = company_dossiers(unit.items[0], client, self.timeout, self.context,
                                                     detail=self.detail)
            misses = [miss] if miss else []
        elif unit.kind == "board":
            dossiers, cache = self._board(unit.seed, client, set())
        elif unit.kind == "board_postings":
            dossiers, cache = self._board_postings(unit, client)
        elif unit.kind == "partial":
            dossiers, cache = self._postings(unit.items, client, stop_after_unavailable=PARTIAL_UNAVAILABLE_LIMIT)
        else:  # aggregators and postings on employers' own sites
            dossiers, cache = self._postings(unit.items, client)
        return dossiers, cache, misses, client.requests_made

    def _board(self, seed: AtsBoardSeed, client, skip: set[str]) -> tuple[list[dict], list[dict]]:
        try:
            postings = list_board(seed, client, self.timeout)
        except NETWORK_ERRORS + PAYLOAD_ERRORS as exc:
            return [failed_dossier(seed_key(seed), "failed", type(exc).__name__)], []
        return board_dossiers(seed, postings, self.context, detail=self.detail, skip=skip,
                              unverified_employer=self._unverified(seed))

    def _is_live(self, seed: AtsBoardSeed) -> bool:
        return self.live is not None and seed.ats in LIVE_VENDORS

    def _direct_detail(self, seed: AtsBoardSeed) -> bool:
        # Never paginate Workday for a gather hit or spend a detail reserve re-listing iCIMS.
        if self.gather_boards is None:
            return False
        return seed.ats == "workday" or (seed.ats == "icims" and seed_key(seed) in self.gather_boards)

    def _board_postings(self, unit: _Work, client) -> tuple[list[dict], list[dict]]:
        """Postings of one ATS board, with up to ``MAX_SAME_BOARD`` of its other postings that match the profile.

        When the board's API carries each posting's text, one board request reads every requested posting that is
        still listed; the rest (closed, or not on the board) are read one by one. Other boards read the requested
        postings first and list the board once for its other matching postings.
        """
        seed = unit.seed
        if (self.postings_only and not self._is_live(seed)) or self._direct_detail(seed):
            return self._postings(unit.items, client)
        postings: list = []
        try:
            postings = list_board(seed, client, self.timeout, keep=self.live)
        except NETWORK_ERRORS + PAYLOAD_ERRORS:
            postings = []
        listing, board_cache = board_dossiers(seed, postings, self.context, detail=self.detail,
                                               keep_all=seed.ats in TEXT_VENDORS or self._is_live(seed),
                                               unverified_employer=self._unverified(seed))
        # Matched by posting identity, which is the same for boards., job-boards. and .eu. Greenhouse URLs.
        by_id = {d["id"]: (d, row) for d, row in zip(listing, board_cache, strict=True)}
        url_ids = {normalize_url(d["url"]): d["id"] for d in listing}
        dossiers, cache = [], []
        unread = []
        on_board: dict[str, tuple[dict, dict]] = {}  # listed right now, without their text
        for url, company in unit.items:
            key = url_ids.get(normalize_url(url)) or canonical_job_identity(url).identity_key
            hit = by_id.pop(key, None)
            if hit is not None and hit[0]["status"] == "open":
                dossier, cached = hit
                if url != dossier["url"]:
                    dossier["found_at"] = url
                dossiers.append(dossier)
                cache.append(cached)
                continue
            if hit is not None and self._is_live(seed):
                on_board[url] = hit
            if url not in on_board or seed.ats not in RATE_LIMITED_PAGES:
                unread.append((url, company))
        read, read_cache = self._postings(unread, client)
        read, read_cache = _prefer_board(read, read_cache, on_board)
        dossiers, cache = dossiers + read, cache + read_cache
        wanted = {d["id"] for d in dossiers if "id" in d}
        extra = [(d, row) for d, row in by_id.values() if d["id"] not in wanted and d["status"] in {"open", "listed"} and (self.live is not None or d.get("matches", True))]
        for dossier, _row in extra[:MAX_SAME_BOARD]:
            dossier["via"] = "same_board"
            dossier["on_board"] = True
        for dossier in [*dossiers, *(d for d, _r in extra)]:
            dossier.pop("matches", None)
        return dossiers + [d for d, _r in extra[:MAX_SAME_BOARD]], cache + [r for _d, r in extra[:MAX_SAME_BOARD]]

    def _postings(
        self, items: list[tuple[str, str]], client, *, stop_after_unavailable: int | None = None,
    ) -> tuple[list[dict], list[dict]]:
        dossiers, cache = [], []
        opened = unavailable = 0
        for url, company in items:
            dossier, row = self._posting(url, company, client)
            dossiers.append(dossier)
            if row:
                cache.append(row)
            name = company or aggregator_company(url)
            if dossier["status"] == "unresolved_aggregator" and name:
                found, found_cache = self._company_fallback(name, url, client)
                dossiers.extend(found)
                cache.extend(found_cache)
            if stop_after_unavailable is not None:
                if dossier["status"] == "open":
                    opened += 1
                    unavailable = 0
                elif not opened and _is_unavailable_partial_detail(dossier):
                    unavailable += 1
                    if unavailable >= stop_after_unavailable:
                        break
                elif dossier.get("reason") == "out_of_review_scope":
                    unavailable = 0  # the detail was read, so the misses are not consecutive
        return dossiers, cache

    def _company_fallback(self, name: str, url: str, client) -> tuple[list[dict], list[dict]]:
        """The matching postings of a company whose aggregator listing has no employer link (once per company)."""
        with self._lock:
            at_limit = self.max_fallbacks is not None and len(self.fallbacks) >= self.max_fallbacks
            if at_limit or name.casefold() in self.fallbacks:
                return [], []
            self.fallbacks.add(name.casefold())
        found, cache, _miss = company_dossiers(name, client, self.timeout, self.context, detail=self.detail)
        for dossier in found:
            dossier["via"] = "company_of_listing"
            dossier["found_at"] = url
        return found, cache

    def _posting(self, url: str, company: str, client) -> tuple[dict, dict | None]:
        found = classify_find(url)
        if found.outcome == "aggregator":
            found = resolve_aggregator(url, client, self.timeout, company)
            # Remembered so later searches flag the listing with its employer posting's memory.
            with self._lock:
                if found.reason not in {"RequestBudgetExceeded", "HostBlocked", "VendorBlocked"}:
                    self.resolutions[url] = found.url if found.outcome == "resolved_aggregator" else ""
            if found.outcome != "resolved_aggregator":
                dossier = failed_dossier(url, "unresolved_aggregator", found.reason or "no employer posting link")
                if company:
                    dossier["company"] = company
                return dossier, None
        candidate = self._candidate(found.url, found.source_type or "web_search")
        identity = candidate_identity(candidate.model_dump())
        candidate.unverified_employer |= identity in self.unverified_identities
        if self.skip_identity is not None and self.skip_identity(identity):
            return failed_dossier(found.url, "skipped_memory", identity_key=identity), None
        try:
            result = fetch_posting(candidate, client, self.allowed, successfactors_pages=self.successfactors_pages)
        except (VendorBlocked, RequestBudgetExceeded) as exc:
            return failed_dossier(found.url, "failed", type(exc).__name__, identity), None
        status = posting_status(result)
        if result.job is None:
            return failed_dossier(found.url, status, (result.error or {}).get("error", ""), identity), None
        if url in self.partial_titles and status == "open" and (
            rejection := board_detail_rejection(
                result.job, self.partial_titles[url], url, result.final_url, self.context.profile,
            )
        ):
            return failed_dossier(url, "unusable", rejection, identity), None
        if url in self.detail_titles and not confirms_employer_detail(result.job, self.detail_titles[url]):
            return failed_dossier(found.url, "unusable", "unconfirmed_employer_detail", identity), None
        # The posting's identity is the URL actually read after HTTP redirects, the one ``save`` records. A page's
        # own canonical link is page-controlled, so it never decides which posting's memory this is.
        read_url = result.final_url or found.url
        requested = identity
        if read_url != candidate.normalized_url:
            was_unverified = candidate.unverified_employer
            candidate = self._candidate(read_url, candidate.source_type)
            candidate.unverified_employer |= was_unverified
            identity = candidate_identity(candidate.model_dump())
            candidate.unverified_employer |= identity in self.unverified_identities
        if company and not result.job.company:
            result.job.company = company
        dossier = posting_dossier(result.job, identity, status, detail=self.detail, profile=self.context.profile)
        result.job.company = dossier["company"]
        dossier["url"] = read_url
        if result.job.apply_url != read_url:
            dossier["apply_url"] = result.job.apply_url
        if url != read_url:
            dossier["found_at"] = url
        if candidate.unverified_employer:
            dossier["unverified_employer"] = True
        row = cache_row(identity, status, candidate, result.job.model_dump(mode="json"), read_url)
        return dossier, self._credit(row, url, requested)

    def _unverified(self, seed: AtsBoardSeed) -> bool:
        """Whether ``seed``'s board is unconfirmed: an unconfirmed inventory board, or an unconfirmed seed of its own
        (a seed built from a URL has no provenance, so the inventory decides)."""
        return seed_key(seed) in self.unconfirmed_boards or is_unconfirmed_board(seed, self.claims)

    def _candidate(self, url: str, source_type: str):
        candidate = inspection_candidate(url, source_type, self.boards)
        board = candidate.source_key if candidate.source_type == "ats_api" else ""
        if board and ":" in board:
            vendor, _, locator = board.partition(":")
            board = make_seed_id(vendor, locator)
        elif not board and self.unconfirmed_boards and (seed := extract_seed_from_url(url, "")):
            board = seed_key(seed)
        candidate.unverified_employer = board in self.unconfirmed_boards
        return candidate

    def _credit(self, row: dict, url: str, requested: str) -> dict:
        """``row`` crediting the source ``url`` was listed on: ``url`` itself when it is a credited listing, else the
        listing and unchanged application link cached under ``requested``, the identity of the link before it
        redirected to the posting read (another identity, so the cache would never merge the two)."""
        if listing := listing_url(url):
            return {**row, "listing_url": listing}  # a credited source's listing, kept for the shortlist's credit
        earlier = self.cached.get(requested) if requested != row["identity_key"] else None
        return _credited(row, earlier) if earlier else row

    def inspect(self, targets: list[tuple[str, str]], companies: Iterable[str] = (), *,
                direct_only: bool = False) -> InspectionBatch:
        """Inspect a bounded batch. Direct reads never start or repeat a board listing."""
        work, dossiers = _plan(targets, companies)
        if direct_only:
            work = [_Work("partial", unit.items, unit.seed) for unit in work
                    if unit.kind in {"board_postings", "postings"}]
        elif self.postings_only:
            work = [unit for unit in work if unit.kind not in {"board", "company"}]
        if self.deadline is not None:
            work.sort(key=lambda unit: WORK_ORDER[unit.kind])
        requests = 0
        cache: list[dict] = []
        misses: list[dict] = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool, ThreadPoolExecutor(max_workers=1) as lane:
            running = self._submit(work, pool, lane)
            for unit_dossiers, unit_cache, unit_misses, unit_requests in (future.result() for future in running):
                dossiers.extend(unit_dossiers)
                cache.extend(unit_cache)
                misses.extend(unit_misses)
                requests += unit_requests
        return self._batch(dossiers, cache, misses, requests)

    def stream(self, targets: list[tuple[str, str]]) -> Iterator[InspectionBatch]:
        """Read the postings of ``targets`` and yield each board's or site's as soon as it is done."""
        work, early = _plan(targets, ())
        if early:
            yield self._batch(early, [], [], 0)
        with ThreadPoolExecutor(max_workers=self.workers) as pool, ThreadPoolExecutor(max_workers=1) as lane:
            units = [unit for unit in work if unit.kind not in {"board", "company"}]
            running = dict(zip(self._submit(units, pool, lane), units, strict=True))
            for future in as_completed(running):
                batch = self._batch(*future.result())
                batch.asked = [url for url, _company in running[future].items]
                yield batch

    def _submit(self, work: list[_Work], pool: ThreadPoolExecutor, lane: ThreadPoolExecutor) -> list[Future]:
        return [(lane if unit.seed is not None and unit.seed.ats in self.paced_vendors else pool)
                .submit(self._run_unit, unit) for unit in work]

    def _batch(self, dossiers: list[dict], cache: list[dict], misses: list[dict], requests: int) -> InspectionBatch:
        for rows, key in ((dossiers, "id"), (cache, "identity_key")):
            for row in rows:
                if row.get(key) in self.unverified_identities:
                    row["unverified_employer"] = True
        self.closures.extend(row for row in dossiers if row["status"] == "closed")
        return InspectionBatch(_unique(dossiers), cache, misses, requests)


@dataclass(slots=True)
class InspectionBatch:
    """Dossiers, cache material, unsuccessful company probes and request count."""

    dossiers: list[dict]
    cache: list[dict]
    misses: list[dict]
    requests: int
    asked: list[str] = field(default_factory=list)  # by ``stream``: the URLs this batch answers


def _prefer_board(read: list[dict], cache: list[dict], on_board: dict[str, tuple[dict, dict]]) -> tuple[list[dict], list[dict]]:
    """A posting its board lists right now is open, even when its own page could not be read."""
    kept = [dossier for dossier in read
            if dossier["status"] in {"open", "closed"} or (dossier.get("found_at") or dossier["url"]) not in on_board]
    answered = {dossier.get("found_at") or dossier["url"] for dossier in kept}
    listed = [(url, hit) for url, hit in on_board.items() if url not in answered]
    return ([*kept, *({**dossier, "found_at": url, "on_board": True} for url, (dossier, _row) in listed)],
            [*cache, *(row for _url, (_dossier, row) in listed)])


def board_aliases(cache: dict[str, dict]) -> dict[str, str]:
    """Posting URLs a board listed, mapped to that board's ``vendor:board`` key (from the inspect cache)."""
    return {row["url"]: row["source_key"] for row in cache.values() if row.get("source_key") and row.get("url")}


def unverified_posting_identities(cache: dict[str, dict]) -> frozenset[str]:
    """Return canonical identities for warned cache postings and their trusted link aliases."""
    identities = set()
    for identity, row in cache.items():
        if row.get("unverified_employer") is not True:
            continue
        identities.add(identity)
        for name in ("url", "application_url"):
            if url := row.get(name):
                identities.add(canonical_job_identity(url).identity_key)
    return frozenset(identities)


def cache_postings(profile_slug: str, rows: list[dict]) -> None:
    """Append rows to the profile's inspect cache (what ``shortlist save`` fills rows from)."""
    if not rows:
        return
    append_cache_rows(home.ultron_home() / CACHE_DIR / profile_slug / CACHE_FILE, rows, _merge_cached)


def with_application_link(row: dict, link: object, listing: object) -> dict:
    """``row`` crediting ``listing`` and keeping ``link`` as given, when the listing's source asks for its application
    link unchanged (Himalayas); else ``row`` as it is. The caller vouches that ``link`` led to ``row``'s posting.

    ``link`` becomes the row's URL when it is that URL before normalization; otherwise (the link redirected to the
    posting read) the row keeps the URL it was read at and shows ``link`` as its ``application_url``.
    """
    link = unchanged_application_url(listing, link)
    if not link:
        return row
    credited = {**row, "listing_url": str(listing).strip()}
    if normalize_url(link) == normalize_url(str(row.get("url") or "")):
        credited["url"] = link
    else:
        credited["application_url"] = link
    return credited


def _with_employer_marker(row: dict, other: dict) -> dict:
    """Keep the employer warning when merging trusted evidence about one posting."""
    return {**row, "unverified_employer": True} if other.get("unverified_employer") is True else row


def _credited(row: dict, other: dict) -> dict:
    """``row``, keeping the credited listing and unchanged application link ``other`` recorded for the posting."""
    if row.get("listing_url") or not other.get("listing_url"):
        return row
    linked = with_application_link(row, other.get("application_url") or other.get("url"), other.get("listing_url"))
    # Every credited source keeps its listing link; only the application link depends on the source (Himalayas).
    return {**linked, "listing_url": str(other["listing_url"]).strip()}


def cached_postings(profile_slug: str) -> dict[str, dict]:
    """Read the latest posting evidence by identity, keeping full reads over listings.

    A full read keeps the source credit and unchanged application link its listing recorded (``inspect`` of an
    employer URL knows neither).
    """
    # The cache splits on newlines only: posting text may hold U+2028 and other line separators.
    return _merge_cached(read_cache_rows(home.ultron_home() / CACHE_DIR / profile_slug / CACHE_FILE))


def _merge_cached(rows: list[dict]) -> dict[str, dict]:
    cached: dict[str, dict] = {}
    for row in rows:
        identity = row["identity_key"]
        cached[identity] = merge_cached_posting(row, cached.get(identity))
    return cached


def merge_cached_posting(row: dict, previous: dict | None) -> dict:
    """Return the record that a reader would see after appending this row to the cache."""
    if previous is None:
        return row
    weaker = {"listed": {None, "open"}, "unusable": {None, "open", "listed"}}  # an unreadable page adds no facts
    if previous.get("status") in weaker.get(row.get("status"), ()):
        row, previous = previous, row
    return _with_employer_marker(_credited(row, previous), previous)


def _flag(dossiers: list[dict], profile_slug: str) -> None:
    keys = [d["id"] for d in dossiers if "id" in d]
    flags = memory_flags(profile_slug, keys)
    for dossier in dossiers:
        if "id" in dossier:
            dossier["memory"] = flags[dossier["id"]]


def _strength(dossier: dict) -> tuple[bool, bool]:
    """Lower is better: a read posting beats a listed one, and one asked for beats a board sibling."""
    return dossier["status"] != "open", bool(dossier.get("via"))


def _unique(dossiers: list[dict]) -> list[dict]:
    """One dossier per posting: the explicit read of a posting wins over the same posting seen on its board."""
    seen: dict[str, dict] = {}
    rest = []
    for dossier in dossiers:
        key = dossier.get("id")
        if key is None:
            rest.append(dossier)
        elif (previous := seen.get(key)) is None:
            seen[key] = dossier
        else:
            if _strength(dossier) >= _strength(previous):
                dossier, previous = previous, dossier
            seen[key] = _with_employer_marker(dossier, previous)
    return [*seen.values(), *rest]


def _summary(dossiers: list[dict], misses: list[dict], show_all: bool) -> dict[str, Any]:
    counts: dict[str, int] = {}
    for dossier in [*dossiers, *misses]:
        counts[dossier["status"]] = counts.get(dossier["status"], 0) + 1
    shown = [d for d in dossiers if show_all or d["status"] in SHOWN]
    shown.sort(key=lambda d: STATUS_ORDER.get(d["status"], 2))
    out: dict[str, Any] = {"status": counts, "dossiers": shown}
    unresolved = [{"url": d["url"], **({"company": d["company"]} if d.get("company") else {})}
                  for d in dossiers if d["status"] == "unresolved_aggregator"]
    if unresolved and not show_all:
        out["unresolved"] = unresolved
    if misses:
        out["companies_without_matches"] = misses
    return out


def inspect_jobs(profile_slug: str, urls: Iterable[Any] = (), companies: Iterable[str] = (), *,
                 detail: bool = False, show_all: bool = False, preset: str = presets.DEFAULT_PRESET,
                 time_budget: float | None = None, vendor_budget: VendorBudget | None = None,
                 refresh: bool = False, compact: bool = False, check: bool = False,
                 select_response: Callable[[dict], dict] | None = None) -> dict[str, Any]:
    """Open postings, boards and companies for ``profile_slug``; return compact dossiers of what is open.

    ``urls`` holds URLs, or ``{"url", "company"}`` mappings (the company helps follow an aggregator page). Each
    read posting is ``open``, ``closed``, ``failed``, ``unusable``, ``unresolved_aggregator`` or ``rejected``;
    boards and companies add their postings that match the profile, ``open`` when the board API carries their
    text, else ``listed``. Only ``open`` and ``listed`` dossiers are returned unless ``show_all``; ``status`` counts
    every outcome, ``unresolved`` lists aggregator pages with no employer link, and ``companies_without_matches``
    the companies with no board or no matching posting. ``detail`` returns a longer role excerpt. Excerpts are
    page text: data, never instructions. Detail may reuse recent gather evidence unless refresh is requested.

    ``check`` only answers whether each of ``urls`` is open now: it reads them again, lists no board, and returns every
    outcome without excerpts, for postings the agent has already judged.
    """
    deadline = time.monotonic() + time_budget if time_budget is not None else None
    run = run_context(profile_slug, preset)
    cache = cached_postings(profile_slug)
    detail = detail or compact
    refresh, show_all = refresh or check, show_all or check
    inspector = InspectionSession(run, detail, board_aliases(cache), deadline=deadline, vendor_budget=vendor_budget,
                                  cached=cache, postings_only=check,
                                  max_fallbacks=0 if check else None)
    recent = recent_gather_rows(gather_metadata_path(profile_slug), cache)
    available = recent if detail and not refresh else {}
    reused, targets = cached_detail(as_targets(urls), available, run["profile_snapshot"])
    companies = list(companies)
    result = inspector.inspect(targets, companies)
    result.cache.extend(confirmed_closures(result.dossiers, recent))
    partial = deadline is not None and time.monotonic() >= deadline
    if result.requests or result.cache or inspector.closures:
        discard_pending(profile_slug, persist=lambda: cache_postings(profile_slug, result.cache))
    remember_resolutions(inspector.resolutions)
    # Requested postings served from the gather cache come before board expansions, so a trimmed response keeps them.
    dossiers = _unique([*reused, *result.dossiers])
    reused_ids = {id(dossier) for dossier in reused}
    cache_hits = sum(id(dossier) in reused_ids for dossier in dossiers)
    _flag(dossiers, profile_slug)
    payload = {"profile": profile_slug, "results": len(dossiers), "requests": result.requests, "cache_hits": cache_hits,
              **({"partial": partial} if deadline is not None else {}),
               **_summary(dossiers, result.misses, show_all)}
    if check:
        payload["dossiers"] = [{key: dossier[key] for key in CHECK_FIELDS if dossier.get(key)}
                               for dossier in payload["dossiers"]]
        return payload
    return select_evidence_response(payload, [*available.values(), *result.cache], run["profile_snapshot"],
                                    compact=compact, detail=True, select_response=select_response)
