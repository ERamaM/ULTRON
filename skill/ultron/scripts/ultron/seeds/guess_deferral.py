"""Slug guesses on low-yield vendors: tried last for a proposal, and only a few unless evidence points to the vendor.

In measured deep runs, verification sent 555-640 of its 1,000-1,190 requests to slug guesses on these
vendors and found no board with them. ``verify_proposal`` therefore tries their guesses only after the other vendors'
guesses and the careers-page hop, at most ``LOW_YIELD_GUESS_CAP`` of them per proposal. A vendor that the proposal's
own domain or URLs, or a link on its careers page, point to keeps every guess.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from urllib.parse import urlparse

from ultron.core.ats.registry import infer_vendor_from_host
from ultron.seeds.proposal import Proposal

LOW_YIELD_VENDORS = frozenset({"homerun", "breezy", "jobvite", "bamboohr", "jazzhr", "factorial"})
# Low-yield guesses a proposal may still send without evidence: the first slug on each low-yield vendor.
LOW_YIELD_GUESS_CAP = len(LOW_YIELD_VENDORS)


def split_guesses(pairs: Iterable[tuple[str, str]]) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """``(main, low_yield)`` guesses, each in the order given."""
    main: list[tuple[str, str]] = []
    low_yield: list[tuple[str, str]] = []
    for pair in pairs:
        (low_yield if pair[0] in LOW_YIELD_VENDORS else main).append(pair)
    return main, low_yield


def _host_vendor(url_or_host: str) -> str | None:
    text = (url_or_host or "").strip()
    if not text:
        return None
    try:
        host = urlparse(text).hostname if "://" in text else text.split("/")[0]
    except ValueError:
        return None
    return infer_vendor_from_host((host or "").lower())


def evidenced_vendors(p: Proposal, page_links: Sequence[str] = ()) -> frozenset[str]:
    """Low-yield vendors that the proposal's domain or URLs, or the links of its careers page, point to."""
    vendors = {_host_vendor(value) for value in (p.domain, p.careers_url, p.source_url, *page_links)}
    return frozenset(vendor for vendor in vendors if vendor in LOW_YIELD_VENDORS)


def deferred_guesses(low_yield: Sequence[tuple[str, str]], evidence: frozenset[str]) -> list[tuple[str, str]]:
    """The low-yield guesses to send: every guess on an evidenced vendor, then the first guess on each other vendor
    (its most literal slug), at most ``LOW_YIELD_GUESS_CAP`` of those."""
    backed = [pair for pair in low_yield if pair[0] in evidence]
    others: list[tuple[str, str]] = []
    for pair in low_yield:
        if pair[0] not in evidence and len(others) < LOW_YIELD_GUESS_CAP and all(o[0] != pair[0] for o in others):
            others.append(pair)
    return [*backed, *others]
