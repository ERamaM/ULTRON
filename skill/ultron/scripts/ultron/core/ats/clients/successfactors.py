"""Read the robots-permitted sitemap and job pages of DNS-verified SAP career sites."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import islice
from threading import Lock
from urllib.parse import unquote, urlsplit

from defusedxml import ElementTree as ET
from protego import Protego

from ultron.core.ats.board_policy import VendorScopedClient
from ultron.core.ats.clients.base import AtsClientError, AtsPosting
from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR, successfactors_host
from ultron.infra.http_errors import HostBlocked, HttpError
from ultron.infra.net import USER_AGENT, HttpClient
from ultron.infra.urlpolicy import URLRejected

_ROBOTS_BYTES = 512_000
_SITEMAP_BYTES = 2_000_000
_JOB_BYTES = 5_000_000
_MAX_ENTRIES = 1_500
_MAX_CACHED_BOARDS = 32


@dataclass(frozen=True, slots=True)
class _Listing:
    url: str
    title: str


def _job_url(url: str, host: str) -> bool:
    if len(url) > 2_048 or any(ord(char) <= 32 or ord(char) == 127 for char in url):
        return False
    try:
        parts = urlsplit(url)
        path = unquote(parts.path, errors="strict")
    except ValueError:
        return False
    if parts.scheme != "https" or parts.netloc.casefold() != host or parts.query or parts.fragment:
        return False
    if not parts.path.startswith("/job/") or any(char in path for char in "\\%?#;"):
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in path):
        return False
    segments = path.rstrip("/").split("/")[2:]
    return (bool(segments) and all(segments) and not any(segment in {".", ".."} for segment in segments)
            and parts.path.count("/") == path.count("/"))


def _polite_interval(robots: Protego) -> float:
    rate = robots.request_rate(USER_AGENT)
    if robots.visit_time(USER_AGENT) is not None or (rate and (rate.start_time or rate.end_time or rate.requests <= 0)):
        raise AtsClientError("successfactors_robots_schedule")
    interval = max(robots.crawl_delay(USER_AGENT) or 0, rate.seconds / rate.requests if rate else 0)
    if not math.isfinite(interval) or interval > 60:
        raise AtsClientError("successfactors_robots_schedule")
    return interval


def _parse_sitemap(text: str, host: str, robots: Protego) -> dict[str, _Listing]:
    try:
        root = ET.fromstring(text, forbid_dtd=True)
    except (ET.ParseError, ValueError) as exc:
        raise AtsClientError("unparseable_board") from exc
    if root.tag.rsplit("}", 1)[-1] != "urlset":
        raise AtsClientError("unparseable_board")
    listings = {}
    for entry in islice(root.iterfind("{*}url"), _MAX_ENTRIES):
        url = (entry.findtext("{*}loc") or "").strip()
        if not _job_url(url, host) or not robots.can_fetch(url, USER_AGENT):
            continue
        slug = urlsplit(url).path.strip("/").split("/")[1]
        title = (entry.findtext("{*}title") or unquote(slug).replace("-", " ")).strip()
        if title:
            listings.setdefault(urlsplit(url).path.rstrip("/"), _Listing(url, title))
    return listings


def _listings(client: VendorScopedClient, timeout: float | None) -> dict[str, _Listing]:
    host = client.exact_host
    origin = f"https://{host}"
    rules = client.request_text(f"{origin}/robots.txt", timeout=timeout, max_bytes=_ROBOTS_BYTES)
    if not rules.strip() or "<html" in rules[:512].casefold():
        raise AtsClientError("invalid_successfactors_robots")
    robots = Protego.parse(rules)
    sitemap = f"{origin}/sitemap.xml"
    if not all(robots.can_fetch(url, USER_AGENT) for url in (sitemap, f"{origin}/job/")):
        raise AtsClientError("successfactors_robots_disallows_board")
    client.require_host_interval(_polite_interval(robots))
    text = client.request_text(sitemap, timeout=timeout, max_bytes=_SITEMAP_BYTES)
    return _parse_sitemap(text, host, robots)


def fetch_successfactors_jobs(
    board_identifier: str, timeout: int = 20, *, client: VendorScopedClient,
) -> list[AtsPosting]:
    """List sitemap job URLs with title hints. The fetch stage reads the actual posting."""
    if client.exact_host != successfactors_host(board_identifier):
        raise URLRejected("successfactors_origin_not_allowed")
    return [AtsPosting(title=listing.title, apply_url=listing.url) for listing in _listings(client, timeout).values()]


class SuccessFactorsPages:
    """Cache admitted board listings while one fetch client is checking their posting pages."""

    def __init__(self, known_hosts: Iterable[str] = ()) -> None:
        self.known_hosts = frozenset(host for value in known_hosts if (host := successfactors_host(value)))
        self._lock = Lock()
        self._boards: dict[tuple[int, str], tuple[VendorScopedClient, dict[str, _Listing]]] = {}

    def request(self, board: str, url: str, client: HttpClient) -> tuple[str, str]:
        """Read a job page only when the verified board currently lists it and robots allows it."""
        host = successfactors_host(board)
        if host is None or not _job_url(url, host):
            raise URLRejected("invalid_successfactors_posting")
        key = (id(client), host)
        with self._lock:
            cached = self._boards.get(key)
        if cached is None:
            scoped = VendorScopedClient(client, SUCCESSFACTORS_VENDOR, board=host)
            try:
                cached = (scoped, _listings(scoped, None))
            except HostBlocked:
                raise
            except HttpError as exc:
                raise AtsClientError("successfactors_board_unavailable", status_code=exc.status_code) from exc
            with self._lock:
                if len(self._boards) >= _MAX_CACHED_BOARDS:
                    self._boards.pop(next(iter(self._boards)))
                cached = self._boards.setdefault(key, cached)
        scoped, listings = cached
        listing = listings.get(urlsplit(url).path.rstrip("/"))
        if listing is None:
            raise URLRejected("successfactors_posting_not_listed")
        html = scoped.request_text(listing.url, max_bytes=_JOB_BYTES)
        return listing.url, html
