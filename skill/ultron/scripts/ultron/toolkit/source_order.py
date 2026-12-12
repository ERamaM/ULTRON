"""Share a bounded discovery pool across independently paced sources."""

from __future__ import annotations

from collections import Counter, defaultdict, deque
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from urllib.parse import urlsplit

from ultron.infra.vendor_budget import VendorBudget
from ultron.stages.http_factory import vendor_for_host


def _posting_requests(provider: str | None) -> int:
    """Allow for a Workday page and its JSON detail. Other providers need one detail request."""
    return 2 if provider == "workday" else 1


def posting_reserve(provider: str | None, *, redirect: bool = True) -> int:
    """Leave room for one ordinary posting, including a possible redirect such as a locale change."""
    return _posting_requests(provider) + int(redirect)


def needs_detail_reserve(budget: VendorBudget | None, host: str, vendor: str, pages_left: int | None) -> bool:
    """Check whether another page of a long listing would spend the last affordable posting read."""
    if budget is None:
        return False
    remaining = budget.remaining(vendor)
    if budget.max_requests_per_host is not None:
        host_left = budget.max_requests_per_host - budget.host_requests.get(host, 0)
        remaining = host_left if remaining is None else min(remaining, host_left)
    if remaining is None:
        return False
    spare = remaining - posting_reserve(vendor)
    return spare == _posting_requests(vendor) and (pages_left is None or pages_left > spare)


def affordable_postings(rows: list[dict], budget: VendorBudget | None) -> list[dict]:
    """Plan spare reads with room for one follow-up opening, without charging the shared budget."""
    if not budget:
        return rows
    host_spend: Counter[str] = Counter(budget.host_requests)
    vendor_spend: Counter[str] = Counter(budget.requests)
    selected = []
    for row in rows:
        host = urlsplit(row["target"]).hostname or ""
        vendor = vendor_for_host(host)
        cost = _posting_requests(vendor)
        needed = cost + posting_reserve(vendor)
        if budget.max_requests_per_host is not None and host_spend[host] + needed > budget.max_requests_per_host:
            continue
        if vendor:
            if budget.max_requests is not None and vendor_spend[vendor] + needed > budget.max_requests:
                continue
            vendor_spend[vendor] += cost
        host_spend[host] += cost
        selected.append(row)
    return selected


def by_provider[Item, Result](
    pool: ThreadPoolExecutor, read: Callable[[Item], Result], items: list[Item], provider: Callable[[Item], str],
) -> Iterator[Result]:
    """Start work on idle providers first, then yield results in the caller's original priority order.

    Requests to one vendor share a gate, even across tenants. Choose when a worker becomes available so
    a fast provider keeps progressing while another is slow. The HTTP client still enforces every gate.
    """
    waiting: dict[str, deque[int]] = defaultdict(deque)
    for position, item in enumerate(items):
        waiting[provider(item)].append(position)
    active: Counter[str] = Counter()
    lock = Lock()

    def run(_: int) -> tuple[int, Result]:
        with lock:
            key = min(waiting, key=lambda group: (active[group], waiting[group][0]))
            index = waiting[key].popleft()
            if not waiting[key]:
                del waiting[key]
            active[key] += 1
        try:
            return index, read(items[index])
        finally:
            with lock:
                active[key] -= 1

    results = dict(pool.map(run, range(len(items))))
    return (results[index] for index in range(len(items)))
