"""URL and host checks for the sources excluded from automated access."""

from __future__ import annotations

from urllib.parse import urlsplit

from ultron.infra.urlpolicy import blocked_source_domains, domain_is_denied


def is_blocked_host(host: str) -> bool:
    """Whether the hostname matches an owner-configured blocked domain or family."""
    return domain_is_denied(host, blocked_source_domains())


def is_blocked_source(url: str) -> bool:
    """Whether ``url`` is on a blocked host (LinkedIn, Indeed, Glassdoor...), whoever supplied it."""
    try:
        host = urlsplit(str(url or "")).hostname or ""
    except ValueError:
        return False
    return is_blocked_host(host)
