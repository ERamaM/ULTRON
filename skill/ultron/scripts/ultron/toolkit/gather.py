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
from ultron.core.ranker.lexical import LexicalRanker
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
    listed_cache_row,
    mark_watch_served,
    profile_for_query,
)

MAX_LIMIT = 100
DEFAULT_QUERIES = DEFAULT_QUICK_QUERIES
MAX_INSPECTIONS = 120
MAX_COMPANY_PROBES = 20
MAX_LOOKUPS = 8
DISCOVERY_SECONDS = 28.0
TOTAL_SECONDS = 60.0


def _blocked(memo: str, *, new_only: bool) -> bool:
    return memo in {"rejected", "applied"} or (new_only and memo != "new")


def _identity(url: str, aliases: dict[str, str] | None = None) -> str:
    return candidate_identity(inspection_candidate(url, "web_search", aliases or {}).model_dump())


def _candidate_pool(local: list[dict], web: WebSearchResult, aliases: dict[str, str]) -> tuple[list[dict], list[dict]]:
    open_rows, inspect = {}, {}
    for row in [*local, *gather_links.web_candidates(web)]:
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
        if origin is not None:
            row["source"] = origin["source"]
            if listing := listing_url(origin.get("listing_url"), origin["url"]):
                row.update(with_application_link({**row, "listing_url": listing}, origin["url"], listing))
                if row.get("found_at") == row["url"]:
                    del row["found_at"]  # the application link is the URL shown, so nothing else was read
            if origin["url"] != row["url"] and not row.get("found_at"):
                row["found_at"] = origin["url"]


def _persist(profile: str, returned: list[dict], caches: list[dict], boards: set[str]) -> None:
    cache = {(row["identity_key"], row["status"], normalize_url(row["url"])): row for row in caches}
    rows = []
    for dossier in returned:
        key = (dossier["id"], dossier["status"], normalize_url(dossier["url"]))
        row = cache.get(key)
        if row is not None and dossier.get("listing_url"):
            row = {**row, "listing_url": dossier["listing_url"]}  # the credited source it was found on
            row = with_application_link(row, dossier.get("application_url") or dossier["url"], dossier["listing_url"])
        rows.append(row if row is not None else listed_cache_row(dossier, boards))
    cache_postings(profile, rows)


def _mark_gather_watch(profile: str, returned: list[dict], candidates: list[dict]) -> None:
    watched = [row for row in returned if row.get("source") == "watch" or row.get("listing_url")]
    returned_ids = {row["id"] for row in watched}
    returned_urls = {normalize_url(row.get("found_at") or row["url"]) for row in watched}
    originals = [row for row in candidates if row["source"] == "watch"
                 and (row["id"] in returned_ids or normalize_url(row["url"]) in returned_urls)]
    mark_watch_served(profile, originals, origin="gather")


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
    if not inspector.detail_titles or time.monotonic() >= deadline:
        return 0, 0
    seen = {row["url"] for row in rows}
    extra = [(r["target"], r["company"]) for r in targets if r.get("needs_confirmation") and r["target"] not in seen]
    if not extra:
        return 0, 0
    result = inspector.inspect(extra)
    rows.extend(result.dossiers)
    caches.extend(result.cache)
    return len(extra), result.requests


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
    locations = [(url, row["company"]) for url, row in origins.items() if not row.get("needs_confirmation")]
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
    return [row for row in verified if not batch.shown(row) and not _blocked(row["memory"], new_only=batch.new_only)]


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
        sources = discover_sources(run, terms, gate, budget, detail=detail, deadline=deadline,
                                   role_terms=role_query_terms(profile, query), include_listings=True)
        return web_task.result(), sources


def _queries(profile: dict, query: str, limit: int, mode: str, follow_up: list[str] | None) -> list[str]:
    if follow_up is None:
        return build_queries(profile, limit, query=query if query.strip() else None)
    if query.strip() or mode in {"none", "multi"}:
        raise ValueError("use follow_up without query and with one web provider")
    return follow_up_queries(follow_up, limit)


def gather_candidates(profile_slug: str, query: str = "", *, limit: int = DEFAULT_LIMIT,
                      max_queries: int = DEFAULT_QUERIES, web_provider: str | None = None,
                      new_only: bool = False, detail: bool = False, allow_fallback: bool = False,
                      preset: str = presets.DEFAULT_PRESET, follow_up: list[str] | None = None,
                      select_response: Callable[[dict], dict] | None = None,
                      vendor_budget: VendorBudget | None = None, compact: bool = False) -> dict:
    """Cache ranked dossiers and mark only the watch postings selected for the response as served."""
    if not 1 <= limit <= MAX_LIMIT or not 1 <= max_queries <= MAX_QUERIES:
        raise ValueError("limit must be 1-100 and max_queries must be 1-40")
    run = run_context(profile_slug, preset)
    profile = run["profile_snapshot"]
    mode = provider_mode(web_provider)
    queries = _queries(profile, query, max_queries, mode, follow_up)
    batch = plan_batch(run, vendor_budget, queries, follow_up=follow_up is not None, new_only=new_only)
    docker_status = _searxng_status(queries, mode, allow_fallback)
    budget = vendor_budget or load_vendor_budget(run)
    begin_batch(run, budget, batch)
    if docker_status.get("json_healthy") is False:
        mode = "ddg"
    elif mode == "auto" and not allow_fallback:
        mode = "searxng"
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
    eligible = [row for row in candidates if not _blocked(row["memory"], new_only=batch.new_only)]
    skipped = len(candidates) - len(eligible)
    ranker = LexicalRanker(profile, query=query)
    searx_enabled = (not batch.previous and web.provider_used in {"searxng", "multi"}
                     and any(hit.provider == "searxng" for hit in web.hits))
    slots = MAX_INSPECTIONS - (MAX_LOOKUPS if searx_enabled else 0)
    targets = gather_links.target_plan(eligible, ranker, slots, catalog.routes, postings_only=bool(batch.previous))

    def skip(key: str) -> bool:
        return batch.skip_identity(key) or _blocked(memory_flags(profile_slug, [key])[key], new_only=batch.new_only)

    deadline = start + TOTAL_SECONDS
    inspector = InspectionSession(run, detail, aliases, gate=gate, vendor_budget=budget,
                                  skip_identity=skip, max_fallbacks=0 if batch.previous else MAX_COMPANY_PROBES,
                                  deadline=deadline, expand_workday=False, postings_only=bool(batch.previous),
                                  detail_titles={r["target"]: r["title"] for r in targets if r.get("needs_confirmation")})
    readings = _read_targets(inspector, targets, opened, sources, ranker, lookups=searx_enabled,
                             batch=batch, deadline=deadline)
    rows, caches = readings.rows, readings.caches
    if batch.previous:
        recent = recent_gather_rows(gather_metadata_path(profile_slug), cache)
        cache_postings(profile_slug, confirmed_closures(rows, recent))
    safe = _reviewable(profile_slug, rows, eligible, inspector.detail_titles, batch)
    ranked = ranker.review_order(safe)
    additions = catalog.eligible(caches, ranked)
    supplement = [item.dossier for item in additions]
    if supplement:
        flag_memory(profile_slug, supplement)
        eligible_listings = [d for d in supplement if not _blocked(d["memory"], new_only=batch.new_only)]
        skipped += len(supplement) - len(eligible_listings)
        ranked.extend(ranker.review_order(eligible_listings))
        caches.extend(item.cache for item in additions)
        rows.extend(supplement)
    returned = [{key: value for key, value in row.items() if key not in {"snippet", "kind"}}
                for row in ranked[:limit]]
    _persist(profile_slug, returned, caches, sources.boards)

    counts = Counter(row["status"] for row in rows)
    usable_web = [row["id"] for row in safe if row.get("source") == "web" or row["url"] in usable_web_urls]
    metadata = web_coverage(web, docker_status, batch, usable_web, already_delivered)
    inspected = {status: counts[status] for status in ("open", "listed", "closed", "failed", "unresolved_aggregator")}
    if catalog.by_identity:
        inspected["feed_read"] = len(catalog.by_identity)
        inspected["closed"] += sum(item.dossier["status"] == "closed" for item in catalog.by_identity.values())
    inspected["failed"] += counts["unusable"] + counts["rejected"]
    inspected["unresolved_aggregator"] = len(readings.unresolved)
    inspected.update(attempted=readings.attempted,
                     skipped_memory=skipped + counts["skipped_memory"],
                     requests=readings.requests, ranked=len(ranked),
                     candidate_limit_omitted=max(0, len(ranked) - limit))
    payload = {"profile": profile_slug, "queries": queries, "web_search": metadata, "sources": sources.sources,
               "inspected": inspected, "returned": len(returned), "dossiers": returned, "unresolved": readings.unresolved}
    response = select_evidence_response(payload, caches, profile, compact=compact, detail=detail,
                                        select_response=select_response)
    save_gather_metadata(profile_slug, payload, response["dossiers"], batch=batch, web=web, usable=usable_web)
    _mark_gather_watch(profile_slug, response["dossiers"], sources.dossiers)
    return response
