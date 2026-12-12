"""Classify Quick discovery links and bound the web targets sent for inspection."""

from collections import Counter
from urllib.parse import parse_qsl, unquote, urlsplit

from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.employer_routes import possible_employer_detail, requisition_detail
from ultron.core.feeds.urls import has_employer_job_path, looks_like_company_jobs_url
from ultron.core.ranker.lexical import LexicalRanker
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.scout_resolve import classify_find
from ultron.toolkit.aggregators import aggregator_company, title_company
from ultron.toolkit.inspect import is_board_url
from ultron.toolkit.source_order import affordable_postings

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


def classify(
    url: str, *, web_result: bool = False, hit: SearchHit | None = None, allow_root_detail: bool = False,
) -> str:
    """Require a posting route or a corroborated employer detail before inspecting a web hit."""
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


def web_candidates(web: WebSearchResult) -> list[dict]:
    """Turn admissible web hits into unread candidates with attribution clues."""
    rows = []
    for hit in web.hits:
        kind = classify(hit.url, web_result=True, hit=hit)
        if kind == "rejected":
            continue
        row = {"url": hit.url, "title": hit.title, "snippet": hit.snippet,
               "company": aggregator_company(hit.url) or title_company(hit.title), "source": "web",
               "status": "unread"}
        if kind == "tentative":
            row["needs_confirmation"] = True
        rows.append(row)
    return rows


def _inspection_order(row: dict) -> int:
    if row["kind"] == "aggregator":
        return _SOURCE_ORDER["aggregator"]
    return _SOURCE_ORDER["listed" if row["status"] == "listed" and row["kind"] != "ats_posting" else row["kind"]]


def _rank_targets(prepared: list[dict], ranker: LexicalRanker, spare_budget: VendorBudget | None) -> list[dict]:
    # Keep the original ranking population intact. Additional, less certain routes can only fill spare slots.
    regular = [row for row in prepared if not row.get("needs_confirmation") and not row.get("from_partial_board")]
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
    partial = ranker.ordered([row for row in prepared if row.get("from_partial_board")])
    ranked.extend(affordable_postings(partial, spare_budget))
    return ranked


def _prepare(rows: list[dict], known: dict[str, str], postings_only: bool) -> list[dict]:
    prepared = []
    for row in rows:
        direct = row.get("needs_confirmation") or row.get("from_partial_board")
        target = row["url"] if direct else known.get(row["url"]) or row["url"]
        kind = row["kind"] if target == row["url"] else classify(target)
        if row.get("from_partial_board") and kind != "ats_posting":
            continue
        if (postings_only or row.get("from_partial_board")) and kind == "ats_posting" and is_board_url(target):
            continue
        if kind in _SOURCE_ORDER:
            prepared.append({**row, "target": target, "kind": kind})
    return prepared


def target_plan(rows: list[dict], ranker: LexicalRanker, limit: int, known: dict[str, str], *,
                postings_only: bool = False, spare_budget: VendorBudget | None = None) -> list[dict]:
    """Prioritize direct postings and cap unresolved aggregator targets, including per-host limits."""
    ordered = _rank_targets(_prepare(rows, known, postings_only), ranker, spare_budget)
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
