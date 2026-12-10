"""Verify SuccessFactors custom domains from their DNS CNAME chains."""

from __future__ import annotations

import re
import socket
import threading

import dns.exception
import dns.name
import dns.resolver

SUCCESSFACTORS_VENDOR = "sap_successfactors"
_SUCCESSFACTORS_SUFFIX = ".jobs2web.com"
_MAX_CNAME_HOPS = 4
_DNS_QUERY_TIMEOUT = 2.0
_SYSTEM_LOOKUP_TIMEOUT = 3.0
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.ASCII)


def successfactors_host(value: str) -> str | None:
    """Normalize a bare ASCII DNS hostname, excluding IP addresses and URL syntax."""
    if len(value) > 254 or not value.isascii():
        return None
    host = value.removesuffix(".").lower()
    labels = host.split(".")
    if len(host) > 253 or len(labels) < 2 or labels[-1].isdigit():
        return None
    return host if all(_HOST_LABEL.fullmatch(label) for label in labels) else None


def resolve_cname(host: str) -> str | None:
    """Query the absolute DNS name for its single direct CNAME, if present."""
    name = dns.name.from_text(f"{host}.")
    answer = dns.resolver.resolve(name, "CNAME", search=False, lifetime=_DNS_QUERY_TIMEOUT, raise_on_no_answer=False)
    if answer.canonical_name != name:
        raise ValueError("unexpected CNAME answer")
    if answer.rrset is None:
        return None
    if answer.rrset.name != name or len(answer.rrset) != 1:
        raise ValueError("unexpected CNAME answer")
    return answer.rrset[0].target.to_text()


class _NoNameserverAnswered(Exception):
    """No configured nameserver answered a CNAME query in time."""


def _system_proof(host: str) -> bool:
    """Whether the system resolver's canonical name for ``host`` is another name strictly below jobs2web.com.

    The canonical name ends the host's CNAME chain, so this is the same proof read through the platform resolver.
    """
    resolved = _bounded_canonical_name(host)
    canonical = successfactors_host(resolved) if resolved else None
    return canonical is not None and canonical != host and canonical.endswith(_SUCCESSFACTORS_SUFFIX)


def _bounded_canonical_name(host: str, timeout: float = _SYSTEM_LOOKUP_TIMEOUT) -> str | None:
    """The system resolver's canonical name for ``host``, or None when it fails or takes longer than ``timeout``.

    The platform lookup has no timeout of its own, so it runs on a daemon thread that is abandoned at the deadline.
    """
    result: list[str] = []

    def lookup() -> None:
        try:
            result.append(socket.gethostbyname_ex(host)[0])
        except (OSError, UnicodeError):
            return  # an unresolvable host leaves ``result`` empty, which rejects the proof

    worker = threading.Thread(target=lookup, name="successfactors-dns", daemon=True)
    worker.start()
    worker.join(timeout)
    return result[0] if result else None


def proves_successfactors_host(host: str) -> bool:
    """Require a bounded, nonempty CNAME chain terminating below jobs2web.com.

    When no nameserver answers (dnspython on Windows also reads the nameservers of idle network adapters, which
    can use up the whole query lifetime: session ab-mat1), the system resolver's alias chain is read instead.
    """
    try:
        return _dns_proof(host)
    except _NoNameserverAnswered:
        current = successfactors_host(host)
        return current is not None and _system_proof(current)


def _dns_proof(host: str) -> bool:
    current = successfactors_host(host)
    visited: set[str] = set()
    for _ in range(_MAX_CNAME_HOPS + 1):
        if current is None or current in visited:
            return False
        try:
            target = resolve_cname(current)
        except (dns.resolver.LifetimeTimeout, dns.resolver.NoNameservers) as exc:
            raise _NoNameserverAnswered from exc
        except (dns.exception.DNSException, OSError, ValueError):
            return False
        if target is None:
            return bool(visited) and current.endswith(_SUCCESSFACTORS_SUFFIX)
        visited.add(current)
        current = successfactors_host(target)
    return False
