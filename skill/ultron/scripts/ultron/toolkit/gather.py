"""Gather inspectable candidates from web search, watch, boards, and public feeds."""

import os
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from ultron.core import presets
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.feeds.attribution import keeps_application_link, listing_url
from ultron.core.ranker.lexical import LexicalRanker, review_role
from ultron.core.web_search import searxng
from ultron.core.web_search.cascade import provider_mode, search_phrases, search_web
from ultron.core.web_search.dedup import deduplicate_hits
from ultron.core.web_search.models import WebSearchResult
from ultron.core.web_search.query_builder import (
    DEFAULT_QUICK_QUERIES,
    MAX_QUERIES,
    build_queries,
    follow_up_queries,
    relaxed_queries,
)
from ultron.infra.net import HostGate
from ultron.infra.searxng import json_health, prepare_search
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.candidates import candidate_identity
from ultron.stages.http_factory import load_vendor_budget
from ultron.stages.role_feeds import known_resolutions, query_terms, remember_resolutions, role_query_terms
from ultron.stages.scout_finds import memory_flags
from ultron.toolkit import gather_links
from ultron.toolkit.aggregators import lookup_query, matches_lookup
from ultron.toolkit.compact_evidence import select_evidence_response
from ultron.toolkit.evidence_cache import confirmed_closures, recent_gather_rows
from ultron.toolkit.feed_dossiers import Catalog
from ultron.toolkit.gather_more import (
    ReviewPool,
    blocked_by_memory,
    more_candidates,
    remaining_limit,
    watch_matches,
)
from ultron.toolkit.gather_session import (
    GatherBatch,
    begin_batch,
    gather_metadata_path,
    plan_batch,
    save_gather_metadata,
    web_coverage,
)
from ultron.toolkit.inspect import (
    InspectionSession,
    board_aliases,
    cache_postings,
    cached_postings,
    inspection_candidate,
    run_context,
    with_application_link,
)
from ultron.toolkit.search import (
    DEFAULT_LIMIT,
    SourceDiscovery,
    discover_sources,
    flag_memory,
    mark_watch_served,
    profile_for_query,
)
from ultron.toolkit.source_order import affordable_postings

MAX_LIMIT = 100
DEFAULT_QUERIES = DEFAULT_QUICK_QUERIES
MAX_INSPECTIONS = 120
MAX_COMPANY_PROBES = 20
MAX_LOOKUPS = 8
DISCOVERY_SECONDS = 28.0
TOTAL_SECONDS = 60.0


def _identity(url: str, aliases: dict[str, str] | None = None) -> str:
    return candidate_identity(inspection_candidate(url, "web_search", aliases or {}).model_dump())


def _candidate_pool(local: list[dict], web: WebSearchResult, aliases: dict[str, str]) -> tuple[list[dict], list[dict]]:
    open_rows, inspect = {}, {}
    combined = [*local, *gather_links.web_candidates(web)]
    for row in sorted(combined, key=lambda item: bool(item.get("from_partial_board"))):
        url = normalize_url(row["url"])
        if (kind := gather_links.classify(url, allow_root_detail=bool(row.get("needs_confirmation")))) == "rejected":
            continue
        identity = _identity(url, aliases) if url in aliases or "id" not in row else row["id"]
        # A source that asks for its application link unchanged (Himalayas) keeps it as given in the dossier.
        link = row["url"] if keeps_application_link(row.get("listing_url")) else url
        if row["status"] == "open" and kind != "aggregator":
            open_rows.setdefault(identity, {**row, "id": identity, "url": link})
            continue
        item = {**row, "id": identity, "url": link, "kind": kind}
        if item.get("from_partial_board"):
            item["status"] = "unread"  # only an actual detail read can supply a dossier
        if url not in inspect:
            inspect[url] = item
        elif row["status"] == "unread" and not row.get("needs_confirmation"):
            current = inspect[url]
            current["company"] = current.get("company") or item["company"]
            current["snippet"] = item["snippet"]
    for row in inspect.values():
        if row["source"] == "watch" and row["id"] in open_rows:
            open_rows[row["id"]]["source"] = "watch"
    return list(open_rows.values()), [row for row in inspect.values() if row["id"] not in open_rows]


def _lookup_targets(unresolved: list[dict], original: dict[str, dict], ranker: LexicalRanker,
                    deadline: float, extra_queries: list[str]) -> dict[str, dict]:
    query_rows = {}
    for dossier in ranker.ordered([original[row["url"]] for row in unresolved if row["url"] in original]):
        query = lookup_query(dossier.get("company") or "", dossier.get("title") or "")
        if query:
            query_rows.setdefault(query, dossier)
        if len(query_rows) >= MAX_LOOKUPS:
            break
    if not query_rows:
        return {}
    hits, count = searxng.search(list(query_rows), deadline=deadline, variants=extra_queries)
    extra_queries.extend(list(query_rows)[:count])
    variants = {variant: row for query, row in query_rows.items() for variant in (query, *relaxed_queries(query))}
    targets = {}
    have_listing = set()
    for hit in deduplicate_hits(hits):
        row = variants.get(hit.query)
        if row and row["url"] not in have_listing and matches_lookup(hit.url, hit.title, row["company"], row["title"]):
            targets[hit.url] = row
            have_listing.add(row["url"])
    return targets


def _canonical(row: dict, *, detail_titles: dict[str, str] | None = None) -> bool:
    requested = row.get("found_at") or row["url"]
    confirmed = bool(detail_titles and requested in detail_titles and row.get("status") == "open")
    for url in (row["url"], row.get("apply_url") or row["url"]):
        allow_root = confirmed and normalize_url(url) == requested
        if gather_links.classify(url, allow_root_detail=allow_root) in {"aggregator", "rejected"}:
            return False
    return True


def _inherit_sources(rows: list[dict], by_url: dict[str, dict]) -> None:
    for row in rows:
        origin = by_url.get(row.get("found_at")) or by_url.get(row["url"])
        if origin is not None and (not origin.get("from_partial_board") or row.get("via") == "partial_board"):
            row["source"] = origin["source"]
            if listing := listing_url(origin.get("listing_url"), origin["url"]):
                row.update(with_application_link({**row, "listing_url": listing}, origin["url"], listing))
                if row.get("found_at") == row["url"]:
                    del row["found_at"]  # the application link is the URL shown, so nothing else was read
            if origin["url"] != row["url"] and not row.get("found_at"):
                row["found_at"] = origin["url"]


def _mark_gather_watch(profile: str, returned: list[dict], candidates: list[dict]) -> None:
    mark_watch_served(profile, watch_matches(returned, candidates), origin="gather")


def _inspect_lookups(
    inspector: InspectionSession, targets: dict[str, dict], rows: list[dict], caches: list[dict],
) -> tuple[int, set[str]]:
    if not targets:
        return 0, set()
    result = inspector.inspect([(url, row["company"]) for url, row in targets.items()])
    resolved = set()
    accepted = set()
    for row in result.dossiers:
        origin = targets.get(row.get("found_at") or row["url"])
        if (origin and row["status"] == "open" and _canonical(row)
                and matches_lookup(row["url"], row["title"], origin["company"], origin["title"])):
            row["found_at"] = origin["url"]
            row["source"] = origin["source"]
            row["via"] = "targeted_ats_search"
            inspector.resolutions[origin["url"]] = row["url"]
            resolved.add(origin["url"])
            accepted.add(row["id"])
            rows.append(row)
    caches.extend(row for row in result.cache if row["identity_key"] in accepted)
    return result.requests, resolved


def _inspect_spare_targets(
    inspector: InspectionSession, targets: list[dict], rows: list[dict], caches: list[dict], deadline: float,
) -> tuple[int, int]:
    attempted = requests = 0
    # Incomplete board listings have no priority over web hits, including those needing confirmation.
    for flag in ("needs_confirmation", "from_partial_board"):
        if time.monotonic() >= deadline:
            break
        seen = {url for row in rows for url in (row["url"], row.get("found_at"))}
        pending = [r for r in targets if r.get(flag) and r["target"] not in seen]
        partial = flag == "from_partial_board"
        if pending and partial and inspector.protect_follow_up:
            pending = affordable_postings(pending, inspector.vendor_budget)
        if not pending:
            continue
        result = inspector.inspect([(r["target"], r["company"]) for r in pending], direct_only=partial)
        if partial:
            for row in result.dossiers:
                row["via"] = "partial_board"
        rows.extend(result.dossiers)
        caches.extend(result.cache)
        attempted += len(pending)
        requests += result.requests
    return attempted, requests


@dataclass(slots=True)
class _Readings:
    rows: list[dict]
    caches: list[dict]
    unresolved: list[dict]
    attempted: int
    requests: int


def _read_targets(inspector: InspectionSession, targets: list[dict], opened: list[dict], sources: SourceDiscovery,
                  ranker: LexicalRanker, *, lookups: bool, batch: GatherBatch, deadline: float) -> _Readings:
    origins = {row["target"]: row for row in targets}
    locations = [(url, row["company"]) for url, row in origins.items()
                 if not row.get("needs_confirmation") and not row.get("from_partial_board")]
    result = inspector.inspect(locations)
    rows = [*opened, *result.dossiers]
    caches = [*sources.cache, *result.cache]
    failed = [row for row in result.dossiers if row["status"] == "unresolved_aggregator"]
    original = {row["url"]: row for row in targets}
    lookup_deadline = min(deadline - 2.0, time.monotonic() + 5.0)
    followed = (_lookup_targets(failed, original, ranker, lookup_deadline, batch.extra_queries)
                if lookups and lookup_deadline > time.monotonic() else {})
    extra_requests, resolved_urls = _inspect_lookups(inspector, followed, rows, caches)
    failed = [row for row in failed if row["url"] not in resolved_urls]
    extra_count, spare_requests = _inspect_spare_targets(inspector, targets, rows, caches, deadline)
    remember_resolutions(inspector.resolutions)
    _inherit_sources(rows, origins)
    unresolved = [{"url": row["url"], "company": row.get("company") or original.get(row["url"], {}).get("company", "")}
                  for row in failed]
    return _Readings(rows, caches, unresolved, len(locations) + len(followed) + extra_count,
                     result.requests + extra_requests + spare_requests)


def _reviewable(profile_slug: str, rows: list[dict], eligible: list[dict],
                detail_titles: dict[str, str], batch: GatherBatch) -> list[dict]:
    verified = [row for row in rows if row["status"] in {"open", "listed"}
                and _canonical(row, detail_titles=detail_titles)]
    blocked = [row for row in rows if row["status"] in {"closed", "skipped_memory"}]
    blocked_ids = {row.get("id") for row in blocked}
    blocked_urls = {url for row in blocked for url in (row["url"], row.get("found_at")) if url}
    verified.extend(row for row in eligible if row["status"] == "listed" and row["id"] not in blocked_ids
                    and row["url"] not in blocked_urls and _canonical(row))
    flag_memory(profile_slug, verified)
    return [row for row in verified if not batch.shown(row) and not blocked_by_memory(row["memory"], new_only=batch.new_only)]


def _append_board_details(ranked: list[dict], allowed: list[dict], ranker: LexicalRanker) -> None:
    """Only add a recovered detail after the ordinary list, preserving identity and role deduplication."""
    recovered = [d for d in allowed if d.get("via") == "partial_board" and d["status"] == "open"]
    if recovered:
        seen = {d["id"] for d in ranked}
        roles = {review_role(d) for d in ranked if d.get("company")}
        ranked.extend(d for d in ranker.review_order(recovered) if d["id"] not in seen and review_role(d) not in roles)


def _supplement(profile_slug: str, catalog: Catalog, readings: _Readings, ranked: list[dict],
                ranker: LexicalRanker, new_only: bool) -> tuple[list[dict], int]:
    additions = catalog.eligible(readings.caches, ranked)
    comparisons = catalog.eligible(readings.caches, ranked, comparison_only=True)
    if not additions and not comparisons:
        return [], 0
    supplement = [item.dossier for item in additions]
    reviewed = supplement + [item.dossier for item in comparisons]
    flag_memory(profile_slug, reviewed)
    allowed = [d for d in reviewed if not blocked_by_memory(d["memory"], new_only=new_only)]
    ordinary = [d for d in supplement if not blocked_by_memory(d["memory"], new_only=new_only)]
    if ordinary:
        ranked.extend(ranker.review_order(ordinary))
    readings.caches.extend(item.cache for item in additions + comparisons)
    readings.rows.extend(supplement)
    return allowed, len(supplement) - len(ordinary)


class SearxngUnavailableError(RuntimeError):
    """The selected search requires a working SearXNG service or approved fallback."""

    def __init__(self, detail: str, web_search: dict[str, Any]) -> None:
        """Retain the user-facing explanation and diagnostic metadata."""
        super().__init__(detail)
        self.detail = detail
        self.web_search = web_search


def _searxng_status(queries: list[str], mode: str, allow_fallback: bool) -> dict:
    if not queries or mode not in {"auto", "searxng", "multi"}:
        return {}
    status = prepare_search()
    if "json_healthy" not in status:
        healthy = json_health(timeout=1.5)
        status = {"json_healthy": healthy}
        if not healthy:
            status.update(
                reason="configured_url_unhealthy" if os.environ.get("ULTRON_SEARXNG_URL") else "auto_start_disabled",
                start_hint="Verify ULTRON_SEARXNG_URL serves /search?format=json or run ultron searxng up.",
            )
    if not status["json_healthy"] and (not allow_fallback or mode == "searxng"):
        fields = ("docker_available", "daemon_running", "state", "reason", "install_hint", "start_hint")
        guidance = ("Fix SearXNG before retrying this provider." if mode == "searxng" else
                    "Warn the user and ask whether to fix SearXNG first or continue without it (--allow-fallback).")
        raise SearxngUnavailableError(
            f"SearXNG web search is unavailable. {guidance}",
            {"status": "unavailable", "json_healthy": False, **{key: status[key] for key in fields if key in status}},
        )
    return status


def _discover(run: dict, query: str, queries: list[str], mode: str, batch: GatherBatch, *,
              detail: bool, gate: HostGate, budget: VendorBudget, deadline: float) -> tuple[WebSearchResult, SourceDiscovery]:
    if batch.previous:
        provider = "searxng" if mode == "auto" else mode
        web = search_phrases(queries, provider, deadline=deadline)
        return web, SourceDiscovery([], [], {}, set())
    profile = run["profile_snapshot"]
    terms = query_terms(profile, query)
    if query.strip():
        run["profile_snapshot"] = profile_for_query(profile, terms, retain_profile_roles=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        web_task = pool.submit(search_web, queries, mode, deadline=deadline, variants=batch.extra_queries)

        def web_finished_empty() -> bool:
            return web_task.done() and not web_task.result().hits

        sources = discover_sources(run, terms, gate, budget, detail=detail, deadline=deadline,
                                   role_terms=role_query_terms(profile, query), include_listings=True,
                                   web_finished_empty=web_finished_empty if queries and mode != "none" else None)
        return web_task.result(), sources


def _queries(profile: dict, query: str, limit: int, mode: str, follow_up: list[str] | None) -> list[str]:
    if follow_up is None:
        return build_queries(profile, limit, query=query if query.strip() else None)
    if query.strip() or mode in {"none", "multi"}:
        raise ValueError("use follow_up without query and with one web provider")
    return follow_up_queries(follow_up, limit)


def _inspection_counts(readings: _Readings, catalog: Catalog, skipped: int, ranked: int, limit: int) -> dict:
    counts = Counter(row["status"] for row in readings.rows)
    inspected = {status: counts[status] for status in ("open", "listed", "closed", "failed", "unresolved_aggregator")}
    if catalog.by_identity:
        inspected["feed_read"] = len(catalog.by_identity)
        inspected["closed"] += sum(item.dossier["status"] == "closed" for item in catalog.by_identity.values())
    inspected["failed"] += counts["unusable"] + counts["rejected"]
    inspected["unresolved_aggregator"] = len(readings.unresolved)
    inspected.update(attempted=readings.attempted,
                     skipped_memory=skipped + counts["skipped_memory"],
                     requests=readings.requests, ranked=ranked,
                     candidate_limit_omitted=max(0, ranked - limit))
    return inspected


def _provider(mode: str, docker: dict, allow_fallback: bool) -> str:
    if docker.get("json_healthy") is False:
        return "ddg"
    if mode == "auto" and not allow_fallback:
        return "searxng"
    return mode


def gather_candidates(profile_slug: str, query: str = "", *, limit: int = DEFAULT_LIMIT,
                      max_queries: int = DEFAULT_QUERIES, web_provider: str | None = None,
                      new_only: bool = False, detail: bool = False, allow_fallback: bool = False,
                      preset: str = presets.DEFAULT_PRESET, follow_up: list[str] | None = None,
                      more: bool = False, select_response: Callable[[dict], dict] | None = None,
                      vendor_budget: VendorBudget | None = None, compact: bool = False) -> dict:
    """Cache ranked dossiers and mark only the watch postings selected for the response as served."""
    if not 1 <= limit <= MAX_LIMIT or not 1 <= max_queries <= MAX_QUERIES:
        raise ValueError("limit must be 1-100 and max_queries must be 1-40")
    if more and (query or new_only or follow_up is not None or web_provider or allow_fallback
                 or max_queries != DEFAULT_QUERIES):
        raise ValueError("use more with the same profile and preset and only limit, compact or detail")
    run = run_context(profile_slug, preset)
    if more:
        return more_candidates(run, vendor_budget, limit, compact=compact, detail=detail, select_response=select_response)
    profile = run["profile_snapshot"]
    mode = provider_mode(web_provider)
    queries = _queries(profile, query, max_queries, mode, follow_up)
    batch = plan_batch(run, vendor_budget, queries, follow_up=follow_up is not None, new_only=new_only)
    limit = remaining_limit(batch, limit)
    docker_status = _searxng_status(queries, mode, allow_fallback)
    budget = vendor_budget or load_vendor_budget(run)
    begin_batch(run, budget, batch)
    mode = _provider(mode, docker_status, allow_fallback)
    start = time.monotonic()
    gate = HostGate()
    web, sources = _discover(run, query, queries, mode, batch, detail=detail, gate=gate, budget=budget,
                             deadline=start + DISCOVERY_SECONDS)

    cache = cached_postings(profile_slug)
    aliases = board_aliases(cache)
    aliases.update(board_aliases({row["identity_key"]: row for row in sources.cache}))
    opened, candidates = _candidate_pool(sources.dossiers, web, aliases)
    catalog = Catalog(sources.listings, known_resolutions())
    candidates = catalog.reuse(candidates, opened, sources.cache)
    pool_size = len(candidates)
    if batch.previous:
        candidates = [row for row in candidates if not batch.shown(row)]
    already_delivered = pool_size - len(candidates)
    usable_web_urls = {normalize_url(row["url"]) for row in gather_links.web_candidates(web) if not row.get("needs_confirmation")}
    flag_memory(profile_slug, candidates, resolutions=catalog.routes)
    eligible = [row for row in candidates if not blocked_by_memory(row["memory"], new_only=batch.new_only)]
    skipped = len(candidates) - len(eligible)
    ranker = LexicalRanker(profile, query=query)
    searx_enabled = (not batch.previous and web.provider_used in {"searxng", "multi"}
                     and any(hit.provider == "searxng" for hit in web.hits))
    slots = MAX_INSPECTIONS - (MAX_LOOKUPS if searx_enabled else 0)
    protect_follow_up = not batch.previous and web.status != "disabled" and web.queries_run < MAX_QUERIES
    targets = gather_links.target_plan(eligible, ranker, slots, catalog.routes, postings_only=bool(batch.previous),
                                       spare_budget=budget if protect_follow_up else None)

    def skip(key: str) -> bool:
        return batch.skip_identity(key) or blocked_by_memory(memory_flags(profile_slug, [key])[key], new_only=batch.new_only)

    deadline = start + TOTAL_SECONDS
    inspector = InspectionSession(run, detail, aliases, gate=gate, vendor_budget=budget,
                                  skip_identity=skip, max_fallbacks=0 if batch.previous else MAX_COMPANY_PROBES,
                                  deadline=deadline, gather_boards=sources.boards, postings_only=bool(batch.previous),
                                  detail_titles={r["target"]: r["title"] for r in targets if r.get("needs_confirmation")},
                                  protect_follow_up=protect_follow_up,
                                  partial_titles={r["target"]: r["title"] for r in targets if r.get("from_partial_board")})
    readings = _read_targets(inspector, targets, opened, sources, ranker, lookups=searx_enabled,
                             batch=batch, deadline=deadline)
    rows, caches = readings.rows, readings.caches
    closed = []
    if batch.previous:
        recent = recent_gather_rows(gather_metadata_path(profile_slug), cache)
        closed = confirmed_closures(rows, recent)
    safe = _reviewable(profile_slug, rows, eligible, inspector.detail_titles, batch)
    pool = ReviewPool(sources, caches, cache)
    allowed = pool.allowed(profile_slug, safe, batch)
    skipped += len(safe) - len(allowed)
    ranked = ranker.review_order([row for row in allowed if row.get("via") != "partial_board"])
    eligible_listings, skipped_listings = _supplement(profile_slug, catalog, readings, ranked, ranker, batch.new_only)
    _append_board_details(ranked, allowed, ranker)
    skipped += skipped_listings
    ranked = [pool.display(row) for row in ranked]
    returned = ranked[:limit]

    usable_web = [row["id"] for row in allowed if row.get("source") == "web" or row["url"] in usable_web_urls]
    metadata = web_coverage(web, docker_status, batch, usable_web, already_delivered)
    inspected = _inspection_counts(readings, catalog, skipped, len(ranked), limit)
    payload = {"profile": profile_slug, "queries": queries, "web_search": metadata, "sources": sources.sources,
               "inspected": inspected, "returned": len(returned), "dossiers": returned, "unresolved": readings.unresolved}
    response = select_evidence_response(payload, caches, profile, compact=compact, detail=detail,
                                        select_response=select_response)
    delivered = response["dossiers"]
    closures = [*inspector.closures, *(r for r in rows if r["status"] == "closed")]
    selected, pending = pool.reserve(batch, ranked, allowed + eligible_listings, delivered, closures)
    save_gather_metadata(profile_slug, payload, delivered, batch=batch, web=web, usable=usable_web,
                         pending=pending, persist=lambda: cache_postings(profile_slug, closed + selected))
    _mark_gather_watch(profile_slug, delivered, sources.dossiers)
    return response
