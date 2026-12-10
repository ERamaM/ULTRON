"""Slug guesses on low-yield vendors: tried last for a proposal, and only a few unless evidence points to the vendor.

In measured deep runs, verification sent 555-640 of its 1,000-1,190 requests to slug guesses on these
vendors and found no board with them. ``verify_proposal`` therefore tries their guesses only after the other vendors'
guesses and the careers-page hop, at most ``LOW_YIELD_GUESS_CAP`` of them per proposal. A vendor that the proposal's
own domain or URLs, or a link on its careers page, point to keeps every guess.

Slug guesses for a name with no posting title also stop once the run has spent ``GUESS_VENDOR_SHARE`` of a vendor's
request cap (``LOW_YIELD_GUESS_SHARE`` for a low-yield vendor nothing points to), so guessing can never take the
requests that discover and fetch need for the boards already known. Names a fitting posting gave (feed hints and
aggregator leads, a capped few per run) are exempt: they come after the agent's seed rounds and would be cut first.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager, nullcontext
from urllib.parse import urlparse

from ultron.core.ats.registry import infer_vendor_from_host
from ultron.seeds.guesses import LOW_YIELD_VENDORS
from ultron.seeds.proposal import Proposal

# Low-yield guesses a proposal may still send without evidence: the first slug on each low-yield vendor.
LOW_YIELD_GUESS_CAP = len(LOW_YIELD_VENDORS)
# Share of a vendor's per-run request cap that the run may have spent when a slug guess is sent; past it, guesses on
# that vendor are skipped and only boards a proposal names or links are still verified. Verification may spend half
# the cap and discover a quarter more, so fetch keeps at least a quarter; in A/B session ab-fin5 (run x3) slug
# guesses took Greenhouse's whole verification half and 49 Greenhouse postings went unfetched. A low-yield vendor
# that nothing points to gets a smaller share: in that run domain-slug proposals sent 212 BambooHR, 202 Jobvite and
# 122 Homerun requests for 4 boards.
GUESS_VENDOR_SHARE = 0.3
LOW_YIELD_GUESS_SHARE = 0.15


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


def is_long_shot(vendor: str, evidence: frozenset[str] = frozenset()) -> bool:
    """Whether ``vendor`` is a low-yield vendor that nothing (``evidence``: vendors pointed to) points to."""
    return vendor in LOW_YIELD_VENDORS and vendor not in evidence


def guess_share(vendor: str, evidence: frozenset[str] = frozenset()) -> float:
    """The share of ``vendor``'s run cap up to which its slug guesses are sent (``evidence``: vendors pointed to)."""
    return LOW_YIELD_GUESS_SHARE if is_long_shot(vendor, evidence) else GUESS_VENDOR_SHARE


def has_guess_room(client: object, vendor: str, share: float) -> bool:
    """Whether the run has spent less than ``share`` of ``vendor``'s request cap (always, without a vendor cap)."""
    budget = getattr(client, "vendor_budget", None)
    cap = getattr(budget, "max_requests", None)
    if budget is None or not cap:
        return True
    return budget.requests.get(vendor, 0) < int(cap * share)


def guess_scope(client: object) -> AbstractContextManager[None]:
    """A scope for one slug guess: a 403 or 429 it meets stops the run's guesses on its vendor instead of striking the
    vendor's breaker, so guessing can never block a vendor for the boards the run already knows."""
    budget = getattr(client, "vendor_budget", None)
    return budget.guessing() if budget is not None else nullcontext()


def guesses_stopped(client: object, vendor: str) -> bool:
    """Whether a 403 or 429 met while guessing stopped the run's slug guesses on ``vendor``."""
    return vendor in getattr(getattr(client, "vendor_budget", None), "guess_stopped", ())
