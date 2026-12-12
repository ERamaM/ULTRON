"""Shared ATS client types, URL helpers, and HTML card-listing parsers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import NoReturn, Protocol
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded

# Errors raised before any request (a spent budget, a blocked host or vendor): clients re-raise them untouched, never
# as a board failure and never followed by a fallback request, so callers can report the board as unchecked.
UNCHECKED_ERRORS = (RequestBudgetExceeded, HostBlocked)


@dataclass(slots=True)
class AtsPosting:
    """Normalized job posting returned by an ATS board client."""
    title: str
    apply_url: str
    location: str = ""
    remote_hint: str = ""
    posted_at: str | None = None
    raw_payload: dict | None = None
    # The posting's text when the board API already returns it (Ashby, Lever), else "".
    description: str = ""
    provider_job_key: str = ""
    # Public board corresponding to the actual API request, for an unambiguous Ashby or Lever listing.
    listing_board: str = ""


@dataclass(slots=True)
class BoardPagination:
    """Let a caller stop between pages and identify an incomplete result for a single board."""

    reserve_detail: Callable[[list[AtsPosting], int | None], bool] | None = None
    partial: bool = False

    def before_next_page(self, postings: list[AtsPosting], remaining: int | None = None) -> bool:
        """Stop when the caller needs the remaining allowance to inspect an existing lead."""
        self.partial = bool(postings and self.reserve_detail and self.reserve_detail(postings, remaining))
        return self.partial

    def interrupted(self, exc: Exception) -> bool:
        """Retain completed pages only on a deadline or an intentional request reserve."""
        self.partial = isinstance(exc, RequestBudgetExceeded) and (exc.timed_out or exc.reserved)
        return self.partial


def unique_listing_urls(jobs: list, field: str) -> set[str]:
    """URLs listed just once, with no second posting claiming the same id, even among hidden or malformed rows."""
    urls = Counter()
    ids = Counter()
    pairs = []
    for row in jobs:
        if not isinstance(row, dict):
            continue
        url = str(row.get(field) or "").strip()
        key = url.partition("?")[0].partition("#")[0].rstrip("/").lower()
        job_id = str(row.get("id") or "").strip().lower()
        urls[key] += 1
        ids[job_id] += 1
        pairs.append((url, key, job_id))
    return {url for url, key, job_id in pairs if urls[key] == 1 and (not job_id or ids[job_id] == 1)}


class AtsClientError(RuntimeError):
    """Raised when an ATS board response or identifier fails vendor validation."""
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class AtsHTTPClient(Protocol):
    """Transport used by the ATS clients (satisfied by ``ultron.infra.net.HttpClient``).

    Failure contract: transport errors surface as ``ultron.infra.http_errors.HttpError`` (with
    ``status_code``) and are NOT wrapped in ``AtsClientError``; callers catch both.
    """

    def request_json(
        self,
        url: str,
        method: str = "GET",
        json_body: dict | None = None,
        timeout: float | None = None,
    ) -> dict | list:
        """Send a request to ``url`` and return the decoded JSON body."""

    def request_text(self, url: str, timeout: float | None = None) -> str:
        """GET ``url`` and return the response body as text."""


def regional_failure(failures: list[Exception]) -> Exception:
    """The failure to raise when every regional host of a board failed, tried in order (primary host first).

    A 404 only says the board is not on that host: another host's error status (a 503 outage) wins over it, so a
    live board with a transient outage is never reported as removed. Otherwise the primary host's failure is kept.
    """
    return next(
        (exc for exc in failures if isinstance(exc, HttpError) and exc.status_code != 404),
        failures[0],
    )


def refuse_browser_fallback() -> NoReturn:
    """ULTRON has no headless browser: where MARK III rendered a page in one, fail the board."""
    raise AtsClientError("browser_fallback_unavailable")


def locator_url(locator: str, *parts: str) -> str:
    """Build an ``https://`` URL from a board locator and optional path segments."""
    base = str(locator or "").strip()
    if not base:
        return ""
    if not base.startswith(("http://", "https://")):
        base = f"https://{base.lstrip('/')}"
    for part in parts:
        clean = str(part or "").strip("/")
        if clean:
            base = f"{base.rstrip('/')}/{clean}"
    return base


def locator_has_host(locator: str) -> bool:
    """Return True if ``locator`` contains a dotted hostname."""
    clean = str(locator or "").strip()
    if not clean:
        return False
    if clean.startswith(("http://", "https://")):
        return "." in urlparse(clean).netloc
    return "." in clean.split("/", 1)[0]


def location_text(value: object) -> str:
    """Extract a comma-separated location string from a string or mapping."""
    if isinstance(value, dict):
        name = str(value.get("name") or "").strip()
        if name:
            return name
        parts = [str(value.get(key) or "").strip() for key in ("city", "state", "region", "country")]
        return ", ".join(part for part in parts if part)
    return str(value or "").strip()


def _card_location(title_el, title_class: str, location_class: str) -> str:
    """The location text of a title's own card: the climb stops where an ancestor holds another card's title."""
    scope = title_el.parent
    for _ in range(6):
        if scope is None or not hasattr(scope, "select_one"):
            return ""
        if len(scope.select(f'[class*="{title_class}"]', limit=2)) > 1:
            return ""  # the list container: any location below it may belong to another card
        loc_el = scope.select_one(f'[class*="{location_class}"]')
        if loc_el is not None:
            return loc_el.get_text(" ", strip=True)
        scope = scope.parent
    return ""


def parse_card_listings(
    html: str,
    title_class: str,
    *,
    location_class: str | None = None,
) -> list[dict[str, str]]:
    """Extract job-card listings from board HTML.

    Finds elements whose class attribute contains ``title_class``, resolves the
    nearest anchor for the href, and optionally looks for a sibling/ancestor
    element whose class contains ``location_class``.
    """
    if not html:
        return []
    soup = BeautifulSoup(html, "html.parser")
    listings: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for title_el in soup.select(f'[class*="{title_class}"]'):
        title = title_el.get_text(" ", strip=True)
        if not title:
            continue
        anchor = None
        if title_el.name == "a" and title_el.get("href"):
            anchor = title_el
        if anchor is None:
            anchor = title_el.find("a", href=True)
        if anchor is None:
            anchor = title_el.find_parent("a", href=True)
        href = str(anchor.get("href") or "").strip() if anchor is not None else ""
        if not href:
            continue
        location = _card_location(title_el, title_class, location_class) if location_class else ""
        key = (title, href)
        if key in seen:
            continue
        seen.add(key)
        listings.append({"title": title, "href": href, "location": location})
    return listings


def extract_between(chunk: str, start_marker: str, end_marker: str) -> str | None:
    """Return the substring between the first ``start_marker`` and ``end_marker``."""
    start = chunk.find(start_marker)
    if start == -1:
        return None
    start += len(start_marker)
    end = chunk.find(end_marker, start)
    if end == -1:
        return None
    return chunk[start:end]
