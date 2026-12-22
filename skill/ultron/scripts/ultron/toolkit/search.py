"""``ultron search``: postings for a profile from sources web search does not reach.

Three kinds of source, in this order:

1. postings the watch found since the last session (served once, then marked queued);
2. ATS boards: the profile's watchlist, or on the first day (empty watchlist) the seed inventory boards that fit
   the profile's sectors and region;
3. public job APIs that take a role query (``core.feeds.role_search``) and the keyless feeds that do not
   (Arbeitnow, Hacker News "Who is hiring"), filtered locally (``stages.role_feeds``).

Every posting is matched against the profile's titles and location rules, ranked by how closely its title fits,
de-duplicated by company and title and flagged against memory. A board whose API carries each posting's text
gives ``open`` dossiers, with factual excerpts; the rest are ``listed`` (open at their source, not read yet), with the
excerpt their source returned when it returned one. All sources run in parallel; a shared host gate keeps any
host to one request at a time.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from itertools import chain
from typing import Any

from ultron.core import presets
from ultron.core.ats.clients.base import BoardPagination
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.feeds.attribution import keeps_application_link, listing_url, unchanged_application_url
from ultron.core.feeds.open_index import SOURCE_ID as OPEN_INDEX
from ultron.core.feeds.role_search import SOURCES, RoleSource
from ultron.core.rules.geography import profile_home_country
from ultron.infra import home
from ultron.infra.net import HostGate
from ultron.infra.urlpolicy import URLRejected, admit_url
from ultron.infra.vendor_budget import VendorBudget
from ultron.seeds.inventory import confirmed_board_claims, inventory_rows, is_unconfirmed_board
from ultron.stages.candidates import candidate_identity
from ultron.stages.discover import clean_posting, profile_seeds, seed_key, seed_request_host
from ultron.stages.feed_sources import ROLE_SOURCE_PREFIX, quick_catalogs
from ultron.stages.http_factory import HOST_BLOCK_THRESHOLD, client_for_run, load_vendor_budget
from ultron.stages.open_index import open_index_rows
from ultron.stages.role_feeds import (
    known_resolutions,
    local_feed_rows,
    local_feeds,
    query_terms,
    relevance,
    role_query_terms,
    role_source_rows,
)
from ultron.stages.scout_finds import memory_flags, web_candidate
from ultron.stages.watch import as_postings, profile_matches
from ultron.stages.watch_boards import blocked_seed_keys, watch_seeds
from ultron.storage import ledger, watchlist
from ultron.toolkit.boards import NETWORK_ERRORS, PAYLOAD_ERRORS, board_dossiers, list_board
from ultron.toolkit.dossier import ProfileContext, employer_name, geo_excerpt, role_excerpt
from ultron.toolkit.feed_dossiers import FeedPosting, ListingPages, matching_feed_rows
from ultron.toolkit.gather_session import discard_pending
from ultron.toolkit.inspect import cache_postings, run_context
from ultron.toolkit.source_order import by_provider, needs_detail_reserve, posting_reserve

DEFAULT_LIMIT = 60
WORKERS = 8
DAY_ONE_BOARDS = 40
MIN_EXPLORATION_BOARDS = 8
MAX_SEARCH_BOARDS = 60
_WATCH_AFTER_DELIVERY: ContextVar[list[Callable[[], None]] | None] = ContextVar("watch_after_delivery", default=None)


def listed(identity: str, row: dict, source: str) -> dict[str, Any]:
    """The dossier of a posting open at its source and not read yet, with the excerpt its source returned."""
    dossier: dict[str, Any] = {"id": identity, "url": row["url"], "status": "listed",
                               "title": str(row.get("title") or "")[:200],
                               "company": employer_name(row.get("company_name", ""), row["url"]),
                               "location": str(row.get("location") or "")[:200], "source": source}
    if row.get("listing_url"):
        dossier["listing_url"] = row["listing_url"]
    if row.get("posted"):
        dossier["posted"] = str(row["posted"])[:10]
    if text := row.get("description"):
        dossier["geo_excerpt"], dossier["role_excerpt"] = geo_excerpt(text), role_excerpt(text, detail=False)
    return dossier


def matching_rows(rows: list[dict], profile: dict, label: str) -> list[dict]:
    """Dossiers of the feed ``rows`` that match the profile's titles and location rules."""
    return [listed_row(row, label) for row in matching_feed_rows(rows, profile)]


def listed_row(row: dict, label: str) -> dict:
    """The dossier of one feed row: a link open at its source and not read yet."""
    candidate = web_candidate(row["url"], {"title": row["title"], "company": row.get("company_name", ""),
                                            "location": row.get("location", "")}, f"search:{label}")
    return listed(candidate_identity(candidate.model_dump()), row, label)


@dataclass(slots=True)
class _SourceResult:
    name: str
    status: dict
    found: list[dict] = field(default_factory=list)
    cache: list[dict] = field(default_factory=list)
    listings: list[FeedPosting] = field(default_factory=list)


def _same_board_origin(link: str, host: str) -> bool:
    try:
        target = admit_url(link, allowed_ports=(443,))
    except URLRejected:
        return False
    return target.url.startswith("https://") and target.hostname == host


class _Searcher:
    """Queries each source with its own client; all clients share one host gate and one vendor budget."""

    def __init__(self, run: dict, terms: list[str], gate: HostGate, vendor_budget: VendorBudget | None,
                 *, detail: bool = False, deadline: float | None = None, role_terms: list[str] | None = None,
                 include_listings: bool = False, web_finished_empty: Callable[[], bool] | None = None) -> None:
        self.run, self.terms = run, terms
        self.role_terms = role_terms or terms
        self.profile = run["profile_snapshot"]
        self.context = ProfileContext(self.profile)
        self.timeout = run["settings"]["ats_api_timeout"]
        self.gate, self.vendor_budget = gate, vendor_budget
        self.detail, self.deadline = detail, deadline
        self.include_listings = include_listings
        self.web_finished_empty = web_finished_empty
        self.claims = confirmed_board_claims(inventory_rows(None))

    def _client(self, *, reserve: int = 0):
        return client_for_run(self.run, block_threshold=HOST_BLOCK_THRESHOLD, gate=self.gate,
                              vendor_budget=self.vendor_budget, deadline=self.deadline,
                              request_reserve=reserve if self.web_finished_empty is not None else 0)

    def _pages(self, source_id: str) -> ListingPages:
        return ListingPages(source_id, self.profile, detail=self.detail, deadline=self.deadline)

    def role_source(self, source: RoleSource) -> _SourceResult:
        """Read one role API with the profile's country when available."""
        pages = self._pages(ROLE_SOURCE_PREFIX + source.name) if source.quick_listings and self.include_listings else None
        options = {"on_page": pages.accept} if pages else {}
        with self._client() as client:
            country = profile_home_country(self.profile.get("criteria")) or ""
            status, rows = role_source_rows(source, self.role_terms, client, self.timeout, country=country, **options)
        matched = pages.matched if pages else matching_feed_rows(rows, self.profile)
        found = [listed_row(row, source.label) for row in matched]
        listings = pages.complete(status) if pages else []
        return _SourceResult(source.name, {**status, "results": len(found)} if rows else status, found, listings=listings)

    def open_index(self, _source: str) -> _SourceResult:
        """The public index of employer postings: links to read, for employers no board or web hit named."""
        status, rows = open_index_rows(self.profile, deadline=self.deadline)
        found = matching_rows(rows, self.profile, OPEN_INDEX)
        listings = []
        if self.include_listings:
            # The few postings whose page needs a browser come with their text, so they are not requested.
            pages = self._pages(OPEN_INDEX)
            pages.accept([row for row in rows if row.get("description")])
            listings = pages.complete(status)
        return _SourceResult(OPEN_INDEX, {**status, "results": len(found)} if rows else status, found, listings=listings)

    def local_feed(self, source: dict) -> _SourceResult:
        """One keyless feed, filtered by the profile and the role terms."""
        name = source["id"]
        pages = self._pages(name) if source.get("quick_listings") is True else None
        with self._client(reserve=posting_reserve(None) if pages else 0) as client:
            status, rows = local_feed_rows(source, client, self.timeout, on_page=pages.accept if pages else None)
        if pages:
            listings = pages.complete(status) if rows else []
            return _SourceResult(name, {**status, "results": len(listings)}, listings=listings)
        found = [d for d in matching_rows(rows, self.profile, name) if relevance(d["title"], self.terms) > 0]
        return _SourceResult(name, {**status, "results": len(found)}, found)

    def _pagination(self, seed, client) -> BoardPagination | None:
        if self.deadline is None or seed.ats not in {"workday", "icims"}:
            return None

        web_empty = self.web_finished_empty
        if web_empty is None:
            return BoardPagination()
        client.request_reserve = posting_reserve(seed.ats)

        def reserve_detail(postings: list, pages_left: int | None) -> bool:
            # One last known page can use the redirect allowance when the web search has no hits.
            # Keep the cost of the posting itself. Never wait here for the other discovery task.
            if pages_left == 1 and web_empty():
                client.request_reserve = posting_reserve(seed.ats, redirect=False)
            host = seed_request_host(seed)
            if not needs_detail_reserve(self.vendor_budget, host, seed.ats, pages_left):
                return False
            local = [clean_posting(p) for p in postings if _same_board_origin(p.apply_url, host)]
            return bool(profile_matches(local, self.profile))

        return BoardPagination(reserve_detail)

    def board(self, seed) -> _SourceResult:
        """Read one ATS board and return its matching dossiers and cached evidence."""
        status = {"status": "ok"}

        try:
            with self._client() as client:
                pagination = self._pagination(seed, client)
                postings = list_board(seed, client, self.timeout, pagination=pagination)
        except NETWORK_ERRORS as exc:
            return _SourceResult(seed_key(seed), {"status": "failed", "error": type(exc).__name__})
        except PAYLOAD_ERRORS as exc:
            return _SourceResult(seed_key(seed), {"status": "failed", "error": f"unexpected_payload: {type(exc).__name__}"})
        if pagination and pagination.partial:
            status["status"] = "partial"
            host = seed_request_host(seed)
            postings = [p for p in postings if _same_board_origin(p.apply_url, host)]
        dossiers, cache = board_dossiers(seed, postings, self.context, detail=self.detail, limit=None,  # ranked later
                                         unverified_employer=is_unconfirmed_board(seed, self.claims))
        dossiers = [d for d in dossiers if d["status"] != "closed"]
        for dossier in dossiers:
            dossier["source"] = seed_key(seed)
            if status["status"] == "partial":
                dossier["from_partial_board"] = True
        status.update(results=len(dossiers), listed=len(postings), prefiltered=len(postings) - len(cache))
        return _SourceResult(seed_key(seed), status, dossiers, cache)


def _ledger_ready() -> bool:
    return (home.ultron_home() / "ultron.sqlite3").exists()


def _pending(profile_slug: str, profile: dict) -> list[dict]:
    """Postings the watch recorded that match ``profile`` (the query's role when one is asked).

    A board posting keeps its board. Postings that do not match stay pending for a later, relevant search.
    """
    if not _ledger_ready():
        return []
    with closing(ledger.connect()) as conn:
        rows = watchlist.pending(conn, profile_slug)
    by_url = {row.get("normalized_url", ""): row for row in rows}
    postings = as_postings([{"title": row.get("ats_title", ""), "url": url, "location": row.get("ats_location", ""),
                             "remote": row.get("ats_remote_hint", "")} for url, row in by_url.items() if url])
    out = []
    for row in (by_url[posting.apply_url] for posting in profile_matches(postings, profile)):
        url = row.get("normalized_url", "")
        dossier = {"id": row.get("identity_key") or candidate_identity(row), "url": url,
                   "status": "listed", "title": row.get("ats_title", ""),
                   "company": employer_name(row.get("ats_company", ""), url),
                   "location": row.get("ats_location", ""), "remote": row.get("ats_remote_hint", ""),
                   "source": "watch"}
        if row.get("source_type") == "ats_api" and row.get("source_key"):
            dossier["board"] = row["source_key"]
        if row.get("unverified_employer") is True:
            dossier["unverified_employer"] = True
        if listing := listing_url(row.get("listing_url")):
            dossier["listing_url"] = listing  # the credited job source the watch found it on
            if link := row.get("application_url") or unchanged_application_url(listing, row.get("source_url")):
                dossier["url"] = link  # the link as its source gave it (Himalayas)
        out.append(dossier)
    return out


@contextmanager
def defer_watch_delivery() -> Iterator[list[Callable[[], None]]]:
    """Collect pending queue acknowledgments until the transport delivers its reply."""
    acknowledgments: list[Callable[[], None]] = []
    token = _WATCH_AFTER_DELIVERY.set(acknowledgments)
    try:
        yield acknowledgments
    finally:
        _WATCH_AFTER_DELIVERY.reset(token)


def mark_watch_served(profile_slug: str, dossiers: list[dict], *, origin: str = "search") -> None:
    """Mark as queued only the watch postings this answer returns; the rest stay pending."""
    keys = [d["id"] for d in dossiers if d["source"] == "watch"]
    if not keys or not _ledger_ready():
        return

    def acknowledge() -> None:
        with closing(ledger.connect()) as conn:
            watchlist.mark_queued(conn, profile_slug, keys, origin)

    pending = _WATCH_AFTER_DELIVERY.get()
    if pending is None:
        acknowledge()
    else:
        pending.append(acknowledge)


def profile_for_query(profile: dict, terms: list[str], *, retain_profile_roles: bool = False) -> dict:
    """Build the discovery vocabulary for an explicit query with optional profile coverage."""
    criteria = dict(profile.get("criteria") or {})
    if retain_profile_roles:
        for key in ("target_titles", "role_focus_terms"):
            criteria[key] = list(dict.fromkeys([*terms, *(criteria.get(key) or [])]))
        return {**profile, "criteria": criteria}
    criteria.update(target_titles=list(terms), role_focus_terms=list(terms), role_family_label=terms[0])
    # The profile's role vocabulary (packs, specialties, role signals) would match its usual role again.
    for key in ("must_have_terms", "vocabulary_packs", "specialties", "role_signal_terms"):
        criteria.pop(key, None)
    return {**profile, "criteria": criteria}


def listed_cache_row(dossier: dict, boards: set[str]) -> dict:
    """The inspect-cache row of a returned posting, so ``shortlist save`` can name it by ``id`` alone."""
    board = dossier.get("board") or (dossier["source"] if dossier["source"] in boards else "")
    job = {"apply_url": dossier["url"], "title": dossier["title"], "company": dossier["company"],
           "location": dossier["location"]}
    listing = listing_url(dossier.get("listing_url"), dossier["url"])
    url = dossier["url"] if keeps_application_link(listing) else normalize_url(dossier["url"])
    row = {"identity_key": dossier["id"], "status": dossier["status"], "url": url,
           "source_type": "ats_api" if board else "web_search", "source_key": board, "job": job}
    if dossier.get("unverified_employer") is True:
        row["unverified_employer"] = True
    if listing:
        row["listing_url"] = listing  # the source's own listing, credited when the posting is saved
    return row


def flag_memory(profile_slug: str, dossiers: list[dict], *, resolutions: dict[str, str] | None = None) -> None:
    """Memory flags; an aggregator listing ULTRON already followed takes its employer posting's flag."""
    links = known_resolutions() if resolutions is None else resolutions
    resolved = {}
    for dossier in dossiers:
        if target := links.get(dossier["url"]):
            resolved[dossier["id"]] = candidate_identity(web_candidate(target, {}, "search").model_dump())
    flags = memory_flags(profile_slug, [*(d["id"] for d in dossiers), *resolved.values()])
    for dossier in dossiers:
        own = flags[dossier["id"]]
        employer = flags.get(resolved.get(dossier["id"], ""), "new")
        dossier["memory"] = employer if own == "new" or employer in {"applied", "rejected"} else own


def _rank(dossiers: list[dict], terms: list[str]) -> list[dict]:
    """Watch postings first, then read postings, then by title relevance; one dossier per posting and per role.

    The same role posted on several sources (company and title alike) is kept once, preferring a read posting.
    """
    ordered = sorted(dossiers, key=lambda d: (d["source"] != "watch", d["status"] != "open",
                                              -relevance(d["title"], terms)))
    seen_ids: set[str] = set()
    seen_roles: set[tuple[str, str]] = set()
    out = []
    for dossier in ordered:
        role = (dossier["company"].casefold(), dossier["title"].casefold())
        if dossier["id"] in seen_ids or (role[0] and role in seen_roles):
            continue
        seen_ids.add(dossier["id"])
        seen_roles.add(role)
        out.append(dossier)
    return out


@dataclass(slots=True)
class SourceDiscovery:
    """Discovery results with provenance and the cache rows already read from boards."""

    dossiers: list[dict]
    cache: list[dict]
    sources: dict[str, dict]
    boards: set[str]
    listings: list[FeedPosting] = field(default_factory=list)


def search_seeds(run: dict) -> tuple[list, int, int]:
    """Keep every watched board and fill the exploration slots with eligible inventory boards."""
    watched = watch_seeds(run)
    target = max(DAY_ONE_BOARDS, min(len(watched) + MIN_EXPLORATION_BOARDS, MAX_SEARCH_BOARDS))
    wanted = target - len(watched)
    if wanted <= 0:
        return watched, len(watched), 0
    slug = run["profile_slug"]
    excluded = {seed_key(seed) for seed in watched} | blocked_seed_keys(slug)
    occupied = Counter(seed_request_host(seed) for seed in watched)
    per_host = max(1, int(run["settings"]["max_requests_per_host"]))
    inventory = profile_seeds(slug, run["profile_snapshot"], wanted, per_host,
                              exclude=excluded, occupied_hosts=occupied)
    return [*watched, *inventory], len(watched), len(inventory)


def discover_sources(run: dict, terms: list[str], gate: HostGate, vendor_budget: VendorBudget | None, *,
                     detail: bool = False, deadline: float | None = None,
                     role_terms: list[str] | None = None, include_listings: bool = False,
                     web_finished_empty: Callable[[], bool] | None = None) -> SourceDiscovery:
    """Discover pending watch postings, ATS boards and feeds with shared network budgets.

    ``role_terms`` are what the role APIs are asked (default: ``terms``). A ``web_finished_empty`` callback
    requests room for web hits and reports whether the parallel search finished without any.
    """
    searcher = _Searcher(run, terms, gate, vendor_budget, detail=detail, deadline=deadline,
                         role_terms=role_terms, include_listings=include_listings, web_finished_empty=web_finished_empty)
    profile_slug = run["profile_slug"]
    seeds, watched_count, inventory_count = search_seeds(run)
    boards_to_query = [(searcher.board, seed) for seed in seeds]
    feeds_to_query = [(searcher.open_index, OPEN_INDEX), *((searcher.role_source, source) for source in SOURCES)]
    feeds_to_query += [(searcher.local_feed, source) for source in local_feeds()]
    if include_listings:
        per_host = run["settings"]["max_requests_per_host"]
        if web_finished_empty is not None and vendor_budget is not None and vendor_budget.max_requests_per_host is not None:
            # Cache the complete bounded catalog instead of re-reading the same partial prefix each run.
            per_host = max(0, min(per_host, vendor_budget.max_requests_per_host - posting_reserve(None)))
        catalogs = quick_catalogs(run["profile_snapshot"], per_host)
        feeds_to_query.extend((searcher.local_feed, source) for source in catalogs)
    sources: dict[str, dict] = {}
    dossiers, cache, listings = [], [], []
    boards: dict[str, dict] = {}

    def read(job):
        return job[0](job[1])

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        pending = pool.submit(_pending, profile_slug, run["profile_snapshot"])
        if deadline is None:
            discovered = pool.map(read, boards_to_query + feeds_to_query)
        else:
            feeds = pool.map(read, feeds_to_query)
            boards_found = by_provider(pool, searcher.board, seeds, lambda seed: seed.ats)
            discovered = chain(feeds, boards_found)
        watched = pending.result()
        sources["watch"] = {"status": "ok", "results": len(watched)}
        dossiers.extend(watched)
        for result in discovered:
            (boards if ":" in result.name else sources)[result.name] = result.status
            dossiers.extend(result.found)
            cache.extend(result.cache)
            listings.extend(result.listings)
    sources["boards"] = {"queried": len(boards), "watched": watched_count, "inventory": inventory_count,
                         "failed": sum(1 for s in boards.values() if s["status"] == "failed"),
                         **{key: sum(s.get(key, 0) for s in boards.values())
                            for key in ("listed", "prefiltered", "results")}}
    if partial := sum(s["status"] == "partial" for s in boards.values()):
        sources["boards"]["partial"] = partial
    return SourceDiscovery(dossiers, cache, sources, {seed_key(seed) for seed in seeds}, listings)


def search_jobs(profile_slug: str, query: str = "", *, new_only: bool = False, limit: int = DEFAULT_LIMIT,
                preset: str = presets.DEFAULT_PRESET,
                select_response: Callable[[dict], dict] | None = None,
                vendor_budget: VendorBudget | None = None) -> dict[str, Any]:
    """Postings for ``profile_slug`` from the watch, ATS boards and role-searchable job APIs.

    ``query`` replaces the profile's target titles as the role query. ``new_only`` keeps postings the profile has
    never seen. Each result has its ``source``; ``open`` ones were read, ``listed`` ones can be read with
    ``inspect``.
    """
    run = run_context(profile_slug, preset)
    terms = query_terms(run["profile_snapshot"], query)
    role_terms = role_query_terms(run["profile_snapshot"], query)
    if query.strip():  # match titles against the asked role; location and eligibility rules stay the profile's
        run = {**run, "profile_snapshot": profile_for_query(run["profile_snapshot"], terms)}
    found = discover_sources(run, terms, HostGate(), vendor_budget or load_vendor_budget(run), role_terms=role_terms)
    dossiers = found.dossiers
    # Memory first: with new_only, a seen posting must not hide a new opening of the same role.
    flag_memory(profile_slug, dossiers)
    if new_only:
        dossiers = [d for d in dossiers if d["memory"] == "new"]
    ranked = _rank(dossiers, terms)
    board_rows = {(row["identity_key"], row["status"]): row for row in found.cache}
    rows = [
        board_rows.get((d["id"], d["status"])) or listed_cache_row(d, found.boards)
        for d in ranked if d.get("url")
    ]
    discard_pending(profile_slug, end_search=True, persist=lambda: cache_postings(profile_slug, rows))
    returned = ranked[:max(1, limit)]
    payload = {"profile": profile_slug, "queries": terms, "sources": found.sources, "results": len(ranked),
               "dossiers": returned}
    response = select_response(payload) if select_response is not None else payload
    mark_watch_served(profile_slug, response["dossiers"])
    return response
