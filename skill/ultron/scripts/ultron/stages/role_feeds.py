"""Role-searchable job APIs and keyless feeds, queried with a local cache: shared by ``search`` and the watch.

Each source is asked once per role query (Himalayas: up to 3 pages per query, at most 15 page requests per search)
and every page's rows are cached under ``<ULTRON_HOME>/toolkit/cache`` for the source's ``ttl_hours``. The HTTP
client charges every API request to a limited source (``request_limits``), so ULTRON never sends more than the
source's terms allow; a refused request is reported, and cached answers served.
Rows come back normalized (``title``, ``company_name``, ``url``, ``location``, ``posted``, ``source``); API keys
never reach error records.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable

from ultron.core.ats.clients import AtsClientError
from ultron.core.feeds.collectors import COLLECTORS
from ultron.core.feeds.role_search import SOURCES, RoleSource, SourceRequest
from ultron.infra import home
from ultron.infra.fs import atomic_write_text
from ultron.infra.net import HostBlocked, HttpError, RequestBudgetExceeded, URLRejected
from ultron.stages.feed_sources import load_sources
from ultron.stages.request_limits import CACHE_DIR, QUOTA_STATE_ERROR, RATE_LIMITED, QuotaStateError, RateLimited

LOCAL_FEEDS = ("arbeitnow", "hn_who_is_hiring")
FEED_TTL_HOURS = 6.0
MAX_TERMS = 3
MAX_ROLE_TERMS = 6  # role API terms; each source sends only its own ``max_terms`` of them
NETWORK_ERRORS = (AtsClientError, HostBlocked, HttpError, URLRejected, RequestBudgetExceeded)
PAYLOAD_ERRORS = (ValueError, KeyError, TypeError, AttributeError)
_WORD_RE = re.compile(r"[a-z0-9+#&]+")


def query_terms(profile: dict, query: str = "") -> list[str]:
    """The role queries to send: the user's query, else the profile's first target titles (or focus terms)."""
    if query.strip():
        return [query.strip()[:100]]
    criteria = profile.get("criteria") or {}
    titles = [str(t).strip() for t in (criteria.get("target_titles") or []) if str(t).strip()]
    focus = [str(t).strip() for t in (criteria.get("role_focus_terms") or []) if str(t).strip()]
    return list(dict.fromkeys(titles or focus))[:MAX_TERMS]


def role_query_terms(profile: dict, query: str = "") -> list[str]:
    """The role API terms: the user's query, else target titles then focus terms without seniority, unique.

    At most ``MAX_ROLE_TERMS``; "FP&A Manager" and "fp&a manager" count once.
    """
    if query.strip():
        return api_terms([query.strip()[:100]])
    criteria = profile.get("criteria") or {}
    terms = [str(t).strip() for key in ("target_titles", "role_focus_terms") for t in (criteria.get(key) or [])]
    return api_terms([t for t in terms if t])[:MAX_ROLE_TERMS]


# Seniority and filler words: role APIs match a query literally, so they are left out of what is sent.
_SENIORITY = frozenset({"senior", "sr", "junior", "jr", "lead", "staff", "principal", "mid", "head", "of", "the",
                        "and", "level", "ii", "iii", "iv"})


def api_terms(terms: list[str]) -> list[str]:
    """The role words of each term without seniority or filler ("Senior AI Engineer" -> "AI Engineer").

    Unique regardless of case; the first spelling is kept.
    """
    out: dict[str, str] = {}
    for term in terms:
        words = [w for w in str(term).split() if w.casefold().strip(".,") not in _SENIORITY]
        if words:
            out.setdefault(" ".join(words).casefold(), " ".join(words))
    return list(out.values()) or list(terms)


def _words(text: str) -> set[str]:
    return set(_WORD_RE.findall(str(text or "").casefold()))


def relevance(title: str, terms: list[str]) -> float:
    """How closely ``title`` matches the best of ``terms`` (share of a term's words in the title, 0 to 1)."""
    words = _words(title)
    scores = [len(words & wanted) / len(wanted) for term in terms if (wanted := _words(term))]
    return max(scores, default=0.0)


def _cache_path(name: str, key: str):
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    return home.ultron_home().joinpath(*CACHE_DIR, f"{name}-{digest}.json")


class IncompleteFetch(Exception):
    """A source answered with errors: its rows (maybe partial) are used but never cached as a complete answer."""

    def __init__(self, rows: list[dict], errors: int) -> None:
        super().__init__(f"{errors} errors")
        self.rows, self.errors = rows, errors


def _fresh(path, ttl_hours: float) -> dict | None:
    """The cached page at ``path`` while younger than ``ttl_hours``; ``None`` when missing, stale or corrupt."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(data["fetched_at"]) < ttl_hours * 3600:
            return {"rows": list(data["rows"]), "more": data.get("more") is True}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None  # a corrupt entry is fetched again
    return None


def cached_page(name: str, key: str, ttl_hours: float, fetch: Callable[[], dict]) -> tuple[dict, str]:
    """A page (``rows``, ``more``) from the cache while fresh (``cached``), else from ``fetch()`` (``ok``), cached."""
    path = _cache_path(name, key)
    if (page := _fresh(path, ttl_hours)) is not None:
        return page, "cached"
    page = fetch()
    try:
        atomic_write_text(path, json.dumps({"fetched_at": time.time(), **page}, ensure_ascii=False))
    except OSError:
        pass  # an unwritable cache folder costs the cache, not the answer
    return page, "ok"


def cached_rows(name: str, key: str, ttl_hours: float, fetch: Callable[[], list[dict]]) -> tuple[list[dict], str]:
    """Rows from the cache while fresh (``cached``), else from ``fetch()`` (``ok``), which is then cached."""
    page, status = cached_page(name, key, ttl_hours, lambda: {"rows": fetch()})
    return page["rows"], status


def _source_status(statuses: set[str], errors: list[str]) -> dict:
    if not errors:
        return {"status": "cached" if statuses == {"cached"} else "ok"}
    if not statuses and set(errors) == {RATE_LIMITED}:
        return {"status": RATE_LIMITED, "error": RATE_LIMITED}
    return {"status": "partial" if statuses else "failed", "error": errors[0]}


def _error_name(exc: Exception) -> str:
    """How a failed role API page is reported."""
    if isinstance(exc, RateLimited):
        return RATE_LIMITED
    if isinstance(exc, QuotaStateError):
        return QUOTA_STATE_ERROR
    if isinstance(exc, PAYLOAD_ERRORS):
        return f"unexpected_payload: {type(exc).__name__}"
    return type(exc).__name__


class _Walk:
    """The pages one role API answered for a search, at most ``source.max_requests`` of them."""

    def __init__(self, source: RoleSource, client, timeout: int) -> None:
        self.source, self.client, self.timeout = source, client, timeout
        self.rows: list[dict] = []
        self.statuses: set[str] = set()
        self.errors: list[str] = []
        self.left = source.max_requests

    def _page(self, term: str, req: SourceRequest) -> tuple[list[dict], bool, str]:
        def fetch() -> dict:
            payload = self.client.request_json(req.url, timeout=self.timeout, allowed_domains=(req.host,))
            return {"rows": self.source.parse(payload), "more": bool(self.source.more(payload))}
        page, status = cached_page(self.source.name, f"{req.url}|{term}", self.source.ttl_hours, fetch)
        return page["rows"], page["more"], status

    def _ends_walk(self, exc: Exception) -> bool:
        """Whether no further page can be asked: the source said 429, or the run client's budget is spent.

        A spent client budget cuts the walk like ``max_requests`` does, so it is an error only when no page was read.
        """
        if isinstance(exc, HostBlocked) or (isinstance(exc, HttpError) and exc.status_code == 429):
            self.errors.append(_error_name(exc))
        elif not (isinstance(exc, RequestBudgetExceeded) and exc.scope in ("global", "host")):
            return False
        elif not self.statuses:
            self.errors.append(_error_name(exc))
        self.left = 0
        return True

    def round(self, requests: list[tuple[str, SourceRequest]]) -> list[str]:
        """Read one page per request while requests are left; the terms whose page says more pages follow."""
        following = []
        for term, req in requests[:max(0, self.left)]:
            self.left -= 1
            try:
                got, more, status = self._page(term, req)
            except (*NETWORK_ERRORS, *PAYLOAD_ERRORS) as exc:
                if self._ends_walk(exc):
                    break
                self.errors.append(_error_name(exc))
                continue  # a refused or failed page ends its term's walk, not the others'
            self.rows.extend(got)
            self.statuses.add(status)
            if more:
                following.append(term)
        return following


def role_source_rows(source: RoleSource, terms: list[str], client, timeout: int, *, country: str = "") -> tuple[dict, list]:
    """Ask one role API for its first ``max_terms`` terms: ``(status, rows)``; without keys a keyed one is skipped.

    A keyed source without keys reports ``not_configured``. ``country`` narrows the sources that filter by country (Himalayas). Pages are read breadth-first: page 1 of every
    term, then page 2 of the terms whose page 1 was full, up to ``max_pages``, so the ``max_requests`` bound cuts the
    deepest pages first. A term that fails does not cost the others: their rows are kept and the source reports
    ``partial``. A request its source's limit does not allow yet is not sent (``rate_limited``) and ends that term;
    cached pages are still served. A 429 from the source, or a spent run client budget, ends the whole walk.
    """
    requests = [(term, req) for term in api_terms(terms)[:source.max_terms]
                if (req := source.build(term, country)) is not None]
    if not requests:
        return {"status": "not_configured" if source.keyed else "no_query"}, []
    walk, page = _Walk(source, client, timeout), 1
    while requests:
        terms_left = walk.round(requests)
        page += 1
        if page > source.max_pages:
            break
        requests = [(term, source.build(term, country, page)) for term in terms_left]
    return _source_status(walk.statuses, walk.errors), walk.rows


def local_feed_rows(source: dict, client, timeout: int) -> tuple[dict, list]:
    """One keyless feed with no role query, read whole: ``(status, rows)``; the caller filters the rows."""
    def fetch() -> list[dict]:
        rows, errors = COLLECTORS[source["parser"]](client, source, timeout)
        clean = [{"title": r.get("headline") or r.get("title", ""), "company_name": r.get("company_name", ""),
                  "url": r.get("url", ""), "location": r.get("location") or r.get("headline", ""), "posted": "",
                  "description": str(r.get("description") or "")[:2000], "source": source["id"]}
                 for r in rows if r.get("url")]
        if errors:  # the collectors report failed pages instead of raising
            raise IncompleteFetch(clean, len(errors))
        return clean
    try:
        rows, status = cached_rows(source["id"], source["url"], FEED_TTL_HOURS, fetch)
    except IncompleteFetch as exc:
        return {"status": "partial" if exc.rows else "failed", "error": "feed_errors"}, exc.rows
    except RateLimited:
        return {"status": RATE_LIMITED, "error": RATE_LIMITED}, []
    except QuotaStateError:
        return {"status": "failed", "error": QUOTA_STATE_ERROR}, []
    except NETWORK_ERRORS as exc:
        return {"status": "failed", "error": type(exc).__name__}, []
    except PAYLOAD_ERRORS as exc:
        return {"status": "failed", "error": f"unexpected_payload: {type(exc).__name__}"}, []
    return {"status": status}, rows


RESOLUTION_FILE = "aggregator_links.json"
RESOLUTION_TTL_DAYS = 14


def _resolution_path():
    return home.ultron_home().joinpath(*CACHE_DIR, RESOLUTION_FILE)


def known_resolutions() -> dict[str, str]:
    """Aggregator listing URLs already followed, mapped to their employer posting URL (``""``: no link found)."""
    path = _resolution_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    cutoff = time.time() - RESOLUTION_TTL_DAYS * 86400
    return {url: item["to"] for url, item in data.items()
            if isinstance(item, dict) and float(item.get("at", 0)) >= cutoff and isinstance(item.get("to"), str)}


def remember_resolutions(found: dict[str, str]) -> None:
    """Record aggregator listing URL -> employer posting URL (``""`` when the page links to none)."""
    if not found:
        return
    path = _resolution_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    now = time.time()
    data.update({url: {"to": target, "at": now} for url, target in found.items()})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def local_feeds() -> list[dict]:
    """The bundled keyless feeds ``search`` and the watch filter locally."""
    return [source for source in load_sources() if source["id"] in LOCAL_FEEDS]


def keyless_sources() -> list[RoleSource]:
    """The role APIs that need no key (the watch uses only these)."""
    return [source for source in SOURCES if not source.keyed]
