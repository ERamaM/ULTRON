"""Gather inspectable candidates from web search, watch, boards, and public feeds."""

import os
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import parse_qsl, unquote, urlsplit

from ultron.core import presets
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.employer_routes import possible_employer_detail, requisition_detail
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.feeds.attribution import keeps_application_link, listing_url
from ultron.core.feeds.urls import has_employer_job_path, looks_like_company_jobs_url
from ultron.core.ranker.lexical import LexicalRanker
from ultron.core.web_search import searxng
from ultron.core.web_search.cascade import provider_mode, search_web
from ultron.core.web_search.dedup import deduplicate_hits
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.core.web_search.query_builder import DEFAULT_QUICK_QUERIES, build_queries, relaxed_queries
from ultron.infra.net import HostGate
from ultron.infra.searxng import json_health, prepare_search
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.candidates import candidate_identity
from ultron.stages.http_factory import load_vendor_budget
from ultron.stages.role_feeds import known_resolutions, query_terms, remember_resolutions, role_query_terms
from ultron.stages.scout_finds import memory_flags
from ultron.stages.scout_resolve import classify_find
from ultron.toolkit.aggregators import aggregator_company, lookup_query, matches_lookup, title_company
from ultron.toolkit.compact_evidence import select_evidence_response
from ultron.toolkit.inspect import (
    InspectionSession,
    board_aliases,
    cache_postings,
    cached_postings,
    gather_metadata_path,
    inspection_candidate,
    run_context,
    save_gather_metadata,
    with_application_link,
)
from ultron.toolkit.search import (
    DEFAULT_LIMIT,
    discover_sources,
    flag_memory,
    listed_cache_row,
    mark_watch_served,
    profile_for_query,
)

MAX_LIMIT = 100
DEFAULT_QUERIES = DEFAULT_QUICK_QUERIES
MAX_QUERIES = 40
MAX_INSPECTIONS = 120
MAX_COMPANY_PROBES = 20
MAX_LOOKUPS = 8
DISCOVERY_SECONDS = 28.0
TOTAL_SECONDS = 60.0
MAX_AGGREGATOR_TARGETS = 12
MAX_AGGREGATOR_HOST_TARGETS = 3
MAX_EXTRA_TARGETS = 12
MAX_EXTRA_HOST_TARGETS = 2
_SOURCE_ORDER = {"ats_posting": 0, "listed": 1, "employer_page": 2, "aggregator": 3}
# Hosts that never hold a posting; job sites whose terms forbid automated access are rejected by
# ``is_blocked_source`` (``blocked_final_domains``) instead.
_NOISE_HOSTS = frozenset({
    "facebook.com", "instagram.com", "youtube.com", "twitter.com", "x.com", "google.com",
    "wikipedia.org", "wiktionary.org", "dictionary.com", "dictionary.cambridge.org", "collinsdictionary.com",
    "rae.es", "fundeu.es", "payscale.com",
})
_NOISE_PATHS = frozenset({"login", "signin", "sign-in", "privacy", "register", "signup", "search", "auth", "oauth"})


_CAREER_INDEXES = frozenset({
    "career", "careers", "job", "jobs", "search", "job-search", "vacancies", "positions", "openings",
    "opportunities", "all-jobs", "search-results", "apply", "join-us", "emploi", "empleo", "vacantes", "ofertas",
    "trabaja-con-nosotros", "oferta-de-empleo", "todas", "todos",
})
# Verified search-result routes on recruiting portals that also publish individual postings.
_PORTAL_INDEX_PREFIXES = {"spainjobs.io": "/es/empleos/t/"}
_EDITORIAL_PATHS = frozenset({"news", "blog", "articles", "press", "noticias", "actualidad", "job-fair", "job-fairs"})
_LOCAL_CAREER_PATHS = frozenset({"empleo", "trabajo", "vacantes", "emploi", "stellenangebote"})
_POSTING_KEYS = frozenset({"jobid", "job_id", "job", "gh_jid", "req", "requisitionid", "postingid", "vacancyid", "positionid"})


def _blocked(memo: str, *, new_only: bool) -> bool:
    return memo in {"rejected", "applied"} or (new_only and memo != "new")


def _identity(url: str, aliases: dict[str, str] | None = None) -> str:
    return candidate_identity(inspection_candidate(url, "web_search", aliases or {}).model_dump())


def _web_employer_kind(url: str, host: str, segments: list[str], hit: SearchHit | None) -> str:
    parts = urlsplit(url)
    prefix = _PORTAL_INDEX_PREFIXES.get(host.removeprefix("www."))
    if (prefix and parts.path.lower().startswith(prefix)) or _EDITORIAL_PATHS.intersection(segments):
        return "rejected"
    host_label = host.partition(".")[0]
    join_posting = host_label == "join" and len(segments) == 1 and "-" in segments[0]
    career_url = (looks_like_company_jobs_url(url) or has_employer_job_path(url)
                  or bool(_LOCAL_CAREER_PATHS.intersection(segments)) or host_label in _LOCAL_CAREER_PATHS
                  or join_posting)
    posting_key = any(key.casefold() in _POSTING_KEYS and value for key, value in parse_qsl(parts.query))
    if segments[0] and career_url and (segments[-1] not in _CAREER_INDEXES or posting_key):
        return "employer_page"
    return "tentative" if hit is not None and possible_employer_detail(hit) else "rejected"


def _classify(
    url: str, *, web_result: bool = False, hit: SearchHit | None = None, allow_root_detail: bool = False,
) -> str:
    kind = classify_find(url).outcome
    if kind == "rejected":
        return kind
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".")
    segments = unquote(parts.path).lower().strip("/").split("/")
    if is_blocked_source(url) or any(host == noise or host.endswith("." + noise) for noise in _NOISE_HOSTS):
        return "rejected"
    if any(segment in _NOISE_PATHS for segment in segments):
        return "rejected"
    if web_result and kind == "employer_page":
        return _web_employer_kind(url, host, segments, hit)
    if kind == "ats_posting" or parts.path.strip("/"):
        return kind
    return kind if allow_root_detail and kind == "employer_page" and requisition_detail(url) else "rejected"


def _web_candidates(web: WebSearchResult) -> list[dict]:
    rows = []
    for hit in web.hits:
        kind = _classify(hit.url, web_result=True, hit=hit)
        if kind == "rejected":
            continue
        row = {"url": hit.url, "title": hit.title, "snippet": hit.snippet,
               "company": aggregator_company(hit.url) or title_company(hit.title), "source": "web",
               "status": "unread"}
        if kind == "tentative":
            row["needs_confirmation"] = True
        rows.append(row)
    return rows


def _candidate_pool(local: list[dict], web: WebSearchResult, aliases: dict[str, str]) -> tuple[list[dict], list[dict]]:
    open_rows, inspect = {}, {}
    for row in [*local, *_web_candidates(web)]:
        url = normalize_url(row["url"])
        if (kind := _classify(url, allow_root_detail=bool(row.get("needs_confirmation")))) == "rejected":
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


def _inspection_order(row: dict) -> int:
    if row["kind"] == "aggregator":
        return _SOURCE_ORDER["aggregator"]
    return _SOURCE_ORDER["listed" if row["status"] == "listed" and row["kind"] != "ats_posting" else row["kind"]]


def _rank_targets(prepared: list[dict], ranker: LexicalRanker) -> list[dict]:
    # Keep the original ranking population intact. Additional, less certain routes can only fill spare slots.
    regular = [row for row in prepared if not row.get("needs_confirmation")]
    ranked = sorted(ranker.ordered(regular), key=_inspection_order)
    extras = [row for row in prepared if row.get("needs_confirmation")]
    hosts: Counter[str] = Counter()
    for row in ranker.ordered(extras):
        host = urlsplit(row["target"]).hostname or ""
        if hosts[host] >= MAX_EXTRA_HOST_TARGETS:
            continue
        hosts[host] += 1
        ranked.append(row)
        if len(ranked) >= len(regular) + MAX_EXTRA_TARGETS:
            break
    return ranked


def _target_plan(rows: list[dict], ranker: LexicalRanker, limit: int, known: dict[str, str]) -> list[dict]:
    # A cached employer URL counts as a direct candidate. Only uncached aggregators spend the aggregator allowance.
    prepared = []
    for row in rows:
        target = row["url"] if row.get("needs_confirmation") else known.get(row["url"]) or row["url"]
        kind = row["kind"] if target == row["url"] else _classify(target)
        if kind in _SOURCE_ORDER:
            prepared.append({**row, "target": target, "kind": kind})
    ordered = _rank_targets(prepared, ranker)
    unique, identities = {}, set()
    host_counts: Counter[str] = Counter()
    aggregator_count = 0
    for row in ordered:
        target = row["target"]
        if target in unique or row["id"] in identities:
            continue
        if row["kind"] == "aggregator":
            host = (urlsplit(target).hostname or "").removeprefix("www.")
            if aggregator_count >= MAX_AGGREGATOR_TARGETS or host_counts[host] >= MAX_AGGREGATOR_HOST_TARGETS:
                continue
            host_counts[host] += 1
            aggregator_count += 1
        unique[target] = row
        identities.add(row["id"])
        if len(unique) >= limit:
            break
    return list(unique.values())

def _lookup_targets(unresolved: list[dict], original: dict[str, dict], ranker: LexicalRanker,
                    deadline: float) -> dict[str, dict]:
    query_rows = {}
    for dossier in ranker.ordered([original[row["url"]] for row in unresolved if row["url"] in original]):
        query = lookup_query(dossier.get("company") or "", dossier.get("title") or "")
        if query:
            query_rows.setdefault(query, dossier)
        if len(query_rows) >= MAX_LOOKUPS:
            break
    if not query_rows:
        return {}
    hits, _ = searxng.search(list(query_rows), deadline=deadline)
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
        if _classify(url, allow_root_detail=allow_root) in {"aggregator", "rejected"}:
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
    watched = [row for row in returned if row.get("source") == "watch"]
    returned_ids = {row["id"] for row in watched}
    returned_urls = {row.get("found_at") or row["url"] for row in watched}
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


def gather_candidates(profile_slug: str, query: str = "", *, limit: int = DEFAULT_LIMIT,
                      max_queries: int = DEFAULT_QUERIES, web_provider: str | None = None,
                      new_only: bool = False, detail: bool = False, allow_fallback: bool = False,
                      preset: str = presets.DEFAULT_PRESET,
                      select_response: Callable[[dict], dict] | None = None,
                      vendor_budget: VendorBudget | None = None, compact: bool = False) -> dict:
    """Cache ranked dossiers and mark only the watch postings selected for the response as served."""
    if not 1 <= limit <= MAX_LIMIT or not 1 <= max_queries <= MAX_QUERIES:
        raise ValueError("limit must be 1-100 and max_queries must be 1-40")
    run = run_context(profile_slug, preset)
    profile = run["profile_snapshot"]
    terms = query_terms(profile, query)
    queries = build_queries(profile, max_queries, query=query if query.strip() else None)
    if query.strip():
        run = {**run, "profile_snapshot": profile_for_query(profile, terms, retain_profile_roles=True)}
    mode = provider_mode(web_provider)
    docker_status = _searxng_status(queries, mode, allow_fallback)
    # Only a search that passed the SearXNG gate replaces the previous session's metadata.
    gather_metadata_path(profile_slug).unlink(missing_ok=True)
    if docker_status.get("json_healthy") is False:
        mode = "ddg"
    elif mode == "auto" and not allow_fallback:
        mode = "searxng"
    start = time.monotonic()
    gate, budget = HostGate(), vendor_budget or load_vendor_budget(run)
    discovery_deadline = start + DISCOVERY_SECONDS
    with ThreadPoolExecutor(max_workers=2) as pool:
        web_task = pool.submit(search_web, queries, mode, deadline=discovery_deadline)
        sources = discover_sources(run, terms, gate, budget, detail=detail, deadline=discovery_deadline,
                                   role_terms=role_query_terms(profile, query))
        web = web_task.result()

    aliases = board_aliases(cached_postings(profile_slug))
    aliases.update(board_aliases({row["identity_key"]: row for row in sources.cache}))
    opened, candidates = _candidate_pool(sources.dossiers, web, aliases)
    usable_web_urls = {normalize_url(row["url"]) for row in _web_candidates(web) if not row.get("needs_confirmation")}
    flag_memory(profile_slug, candidates)
    eligible = [row for row in candidates if not _blocked(row["memory"], new_only=new_only)]
    skipped = len(candidates) - len(eligible)
    ranker = LexicalRanker(profile, query=query)
    searx_enabled = web.provider_used in {"searxng", "multi"} and any(hit.provider == "searxng" for hit in web.hits)
    targets = _target_plan(eligible, ranker, MAX_INSPECTIONS - (MAX_LOOKUPS if searx_enabled else 0), known_resolutions())

    def skip(key: str) -> bool:
        return _blocked(memory_flags(profile_slug, [key])[key], new_only=new_only)

    deadline = start + TOTAL_SECONDS
    inspector = InspectionSession(run, detail, aliases, gate=gate, vendor_budget=budget,
                                  skip_identity=skip, max_fallbacks=MAX_COMPANY_PROBES, deadline=deadline,
                                  expand_workday=False,
                                  detail_titles={r["target"]: r["title"] for r in targets if r.get("needs_confirmation")})
    origins = {row["target"]: row for row in targets}
    locations = [(url, row["company"]) for url, row in origins.items() if not row.get("needs_confirmation")]
    result = inspector.inspect(locations)
    rows = [*opened, *result.dossiers]
    caches = [*sources.cache, *result.cache]
    failed = [row for row in result.dossiers if row["status"] == "unresolved_aggregator"]
    original = {row["url"]: row for row in targets}
    lookup_deadline = min(deadline - 2.0, time.monotonic() + 5.0)
    followed = (_lookup_targets(failed, original, ranker, lookup_deadline)
                if searx_enabled and lookup_deadline > time.monotonic() else {})
    extra_requests, resolved_urls = _inspect_lookups(inspector, followed, rows, caches)
    failed = [row for row in failed if row["url"] not in resolved_urls]
    extra_count, spare_requests = _inspect_spare_targets(inspector, targets, rows, caches, deadline)
    remember_resolutions(inspector.resolutions)
    _inherit_sources(rows, origins)
    verified = [row for row in rows if row["status"] in {"open", "listed"}
                and _canonical(row, detail_titles=inspector.detail_titles)]
    blocked = [row for row in rows if row["status"] in {"closed", "skipped_memory"}]
    blocked_ids = {row.get("id") for row in blocked}
    blocked_urls = {url for row in blocked for url in (row["url"], row.get("found_at")) if url}
    verified.extend(row for row in eligible if row["status"] == "listed" and row["id"] not in blocked_ids
                    and row["url"] not in blocked_urls and _canonical(row))
    flag_memory(profile_slug, verified)
    safe = [row for row in verified if not _blocked(row["memory"], new_only=new_only)]
    ranked = ranker.review_order(safe)
    returned = [{key: value for key, value in row.items() if key not in {"snippet", "kind"}}
                for row in ranked[:limit]]
    _persist(profile_slug, returned, caches, sources.boards)

    counts = Counter(row["status"] for row in rows)
    metadata = {**web.metadata(), **docker_status}
    metadata["provider"] = metadata.pop("provider_used")
    metadata["unique_urls"] = metadata.pop("unique_hits")
    usable_web = sum(row.get("source") == "web" or row["url"] in usable_web_urls for row in safe)
    metadata["usable_candidates"] = usable_web
    metadata["fallback_to_agent_web_search"] = web.status != "disabled" and not usable_web
    unresolved = [{"url": row["url"], "company": row.get("company") or original.get(row["url"], {}).get("company", "")}
                  for row in failed]
    inspected = {status: counts[status] for status in ("open", "listed", "closed", "failed", "unresolved_aggregator")}
    inspected["failed"] += counts["unusable"] + counts["rejected"]
    inspected["unresolved_aggregator"] = len(failed)
    inspected.update(attempted=len(locations) + len(followed) + extra_count,
                     skipped_memory=skipped + counts["skipped_memory"],
                     requests=result.requests + extra_requests + spare_requests, ranked=len(ranked),
                     candidate_limit_omitted=max(0, len(ranked) - limit))
    payload = {"profile": profile_slug, "queries": queries, "web_search": metadata, "sources": sources.sources,
               "inspected": inspected, "returned": len(returned), "dossiers": returned, "unresolved": unresolved}
    response = select_evidence_response(payload, caches, profile, compact=compact, detail=detail,
                                        select_response=select_response)
    save_gather_metadata(profile_slug, payload, response["dossiers"])
    _mark_gather_watch(profile_slug, response["dossiers"], sources.dossiers)
    return response
