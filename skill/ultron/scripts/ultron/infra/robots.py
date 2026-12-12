"""Bounded robots.txt policies for automatic, same-site requests."""

from __future__ import annotations

import math
from urllib.parse import urlsplit

from protego import Protego

from ultron.infra.http_errors import HttpError
from ultron.infra.net import USER_AGENT, HttpClient
from ultron.infra.urlpolicy import URLRejected

ROBOTS_BYTES = 512_000


def request_interval(robots: Protego) -> float | None:
    """Minimum spacing in seconds, or None when this client's schedule cannot honor the rules."""
    rate = robots.request_rate(USER_AGENT)
    if robots.visit_time(USER_AGENT) is not None or (rate and (rate.start_time or rate.end_time or rate.requests <= 0)):
        return None
    interval = max(robots.crawl_delay(USER_AGENT) or 0, rate.seconds / rate.requests if rate else 0)
    return interval if math.isfinite(interval) and 0 <= interval <= 60 else None


def _rules(client: HttpClient, host: str) -> Protego | None:
    try:
        text = client.request_text(
            f"https://{host}/robots.txt", max_bytes=ROBOTS_BYTES, require_complete=True,
            follow_redirects=False, retry_rate_limited=False,
        )
    except HttpError as exc:
        # A missing file sets no additional restrictions on an explicitly permitted site.
        return Protego.parse("") if exc.status_code in {404, 410} else None
    except URLRejected:
        return None
    if text.lstrip().startswith("<"):
        return None
    try:
        robots = Protego.parse(text)
        interval = request_interval(robots)
    except (ValueError, OverflowError):
        return None
    if interval is None:
        return None
    client.require_host_interval(host, interval)
    return robots


class RobotsCache:
    """One robots.txt decision per HTTPS host for a single fetch stage, including failed lookups."""

    def __init__(self) -> None:
        self._hosts: dict[str, Protego | None] = {}

    def unavailable(self, url: str) -> bool:
        """Distinguish a failed policy lookup for the whole host from a disallowed path."""
        host = urlsplit(url).hostname
        return bool(host and host in self._hosts and self._hosts[host] is None)

    def allows(self, client: HttpClient, url: str) -> bool:
        """Check the specific URL before fetching it, keeping the run's ordinary request limits."""
        parsed = urlsplit(url)
        host = parsed.hostname
        if not host or parsed.scheme != "https" or parsed.port not in {None, 443}:
            return False
        if host not in self._hosts:
            self._hosts[host] = _rules(client, host)
        robots = self._hosts[host]
        return robots is not None and robots.can_fetch(url, USER_AGENT)
