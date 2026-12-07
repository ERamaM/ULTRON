"""Sites whose terms forbid automated access (``blocked_final_domains``): ULTRON never sends them a request."""

from __future__ import annotations

import functools
from urllib.parse import urlsplit

import yaml

from ultron.core.data_paths import data_dir


@functools.cache
def blocked_source_domains() -> tuple[str, ...]:
    """The ``blocked_final_domains`` of the bundled ``domain_rules.yaml``, lowercased."""
    rules = yaml.safe_load((data_dir() / "domain_rules.yaml").read_text(encoding="utf-8")) or {}
    return tuple(str(domain).strip().lower() for domain in rules.get("blocked_final_domains") or [] if str(domain).strip())


def is_blocked_host(host: str) -> bool:
    """Whether ``host`` is a blocked domain or a subdomain of one."""
    host = str(host or "").strip().lower().rstrip(".")
    return bool(host) and any(host == d or host.endswith(f".{d}") for d in blocked_source_domains())


def is_blocked_source(url: str) -> bool:
    """Whether ``url`` is on a blocked host (LinkedIn, Indeed, Glassdoor...), whoever supplied it."""
    try:
        host = urlsplit(str(url or "")).hostname or ""
    except ValueError:
        return False
    return is_blocked_host(host)
