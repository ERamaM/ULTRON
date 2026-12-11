"""Spec §5.7 / FR-1: ATS board identifiers are validated per vendor and API calls stay on the vendor's hosts."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from ultron.core.ats.successfactors_host import SUCCESSFACTORS_VENDOR, proves_successfactors_host, successfactors_host
from ultron.core.ats.vendors import VENDOR_DATA_BY_NAME, domain_matches
from ultron.core.discovery.blocked_sources import is_blocked_host
from ultron.infra.net import HttpClient
from ultron.infra.urlpolicy import URLRejected, admit_url

# These APIs include descriptions for every job in the board (Greenhouse when asked with ``content=true``: a large
# board such as OKX's lists about 9 MB).
_DESCRIPTION_HEAVY_BOARD_MAX_BYTES = 20_000_000
_DESCRIPTION_HEAVY_VENDORS = frozenset({"ashby", "lever", "greenhouse"})

# Vendors whose board identifier is ``host[/path]`` (the client calls that host directly).
HOST_STYLE_VENDORS = frozenset({"workday", "icims", "taleo"})
_SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*", re.ASCII)
_ASHBY_BOARD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:%20[A-Za-z0-9._-]+)*", re.ASCII)
_HOST_RE = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", re.ASCII)
_SEGMENT_RE = re.compile(r"[A-Za-z0-9._~-]+", re.ASCII)


def vendor_domains(vendor: str) -> tuple[str, ...]:
    """Host suffixes the vendor's API calls may reach (``()`` for an unknown vendor)."""
    item = VENDOR_DATA_BY_NAME.get(str(vendor or "").strip().lower())
    return item.all_domains if item else ()


def board_is_valid(vendor: str, board: str) -> bool:
    """``board`` is safe to build the vendor's URLs from: a plain slug, or a vendor host plus a clean path."""
    vendor = str(vendor or "").strip().lower()
    domains = vendor_domains(vendor)
    if not domains or not isinstance(board, str) or ".." in board:
        return False
    if vendor == SUCCESSFACTORS_VENDOR:
        return successfactors_host(board) is not None
    if vendor == "ashby":
        return bool(_ASHBY_BOARD_RE.fullmatch(board))
    if vendor not in HOST_STYLE_VENDORS:
        return bool(_SLUG_RE.fullmatch(board))
    host, _, path = board.partition("/")
    host = host.lower()
    if not _HOST_RE.fullmatch(host) or not any(domain_matches(host, d) for d in domains):
        return False
    segments = path.strip("/").split("/") if path.strip("/") else []
    return all(_SEGMENT_RE.fullmatch(segment) for segment in segments)


class VendorScopedClient:
    """Client view for one vendor: every request (and, on ``HttpClient``, every redirect hop) must stay on
    the vendor's host suffixes. Budgets and throttling are the wrapped client's."""

    def __init__(self, client, vendor: str, *, board: str = "") -> None:
        self._client = client
        self.exact_host = ""
        if vendor == SUCCESSFACTORS_VENDOR:
            host = successfactors_host(board)
            if host is not None and is_blocked_host(host):
                raise URLRejected("blocked_source")
            if host is None or not proves_successfactors_host(host):
                raise URLRejected("unverified_successfactors_host")
            self.exact_host = host
            if isinstance(client, HttpClient):
                client.require_scoped_hosts((host,))
                client.register_scoped_vendor(host, SUCCESSFACTORS_VENDOR)
        self._json_max_bytes = _DESCRIPTION_HEAVY_BOARD_MAX_BYTES if vendor in _DESCRIPTION_HEAVY_VENDORS else None
        self.allowed_domains = (self.exact_host,) if self.exact_host else vendor_domains(vendor)

    def _admit(self, url: str) -> dict:
        # The real client resolves and validates every address before sending.
        admitted = admit_url(url, allowed_domains=self.allowed_domains)
        if self.exact_host and (admitted.hostname != self.exact_host or admitted.port != 443
                                or urlsplit(admitted.url).scheme != "https"):
            raise URLRejected("successfactors_origin_not_allowed")
        return {"allowed_domains": self.allowed_domains} if isinstance(self._client, HttpClient) else {}

    def request_json(self, url: str, method: str = "GET", json_body=None, timeout: float | None = None):
        """Admit ``url`` against vendor domains and delegate a JSON request."""
        if self.exact_host:
            raise URLRejected("unsupported_successfactors_request")
        extra = self._admit(url)
        if extra and self._json_max_bytes is not None:
            extra["max_bytes"] = self._json_max_bytes
        return self._client.request_json(url, method=method, json_body=json_body, timeout=timeout, **extra)

    def require_host_interval(self, interval: float) -> None:
        """Keep the exact board host within its published request rate."""
        if self.exact_host and isinstance(self._client, HttpClient):
            self._client.require_host_interval(self.exact_host, interval)

    def request_text(self, url: str, timeout: float | None = None, *, max_bytes: int | None = None) -> str:
        """Admit ``url`` against vendor domains and delegate a text request."""
        extra = self._admit(url)
        if extra and self.exact_host:
            extra.update(follow_redirects=False, max_bytes=max_bytes, require_complete=True,
                         exact_host=self.exact_host, retry_rate_limited=False)
        return self._client.request_text(url, timeout=timeout, **extra)
