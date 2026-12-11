"""Concurrent ATS board sweep for ``discover ats``: one serial lane per vendor, the lanes in parallel.

Each vendor's boards are listed one after another in their own lane, so the vendor's spacing, pause, breaker and
Workday page allowance behave exactly as in a serial sweep, while a vendor that is slow, paused or blocked (Personio
throttles often) only stalls its own lane. The run's ``HttpClient`` is shared by every lane: it serializes requests
per host and per vendor and charges its global budget under a lock. The sweep only lists boards; ``discover ats``
turns the outcomes into candidates in selection order, so its output does not depend on thread timing.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field

from ultron.core.ats.clients import AtsClientError, fetch_vendor_jobs
from ultron.infra.http_errors import HostBlocked, HttpError, RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import URLRejected

# Vendor lanes listed at the same time. Lanes beyond it start as soon as one ends (in selection order).
MAX_LANES = 8
# A deferred board waits out at most this much of its vendor's pause before its one retry (campaign C25: Workable's
# second pause, 260 s, was still running when its 25 deferred boards came back, so all were skipped unqueried).
MAX_PAUSE_WAIT_SECONDS = 300.0
# Once every lane is done or only waiting out its vendor's pause, the stage waits at most this much longer. A pause
# that outlasts it skips the lane's remaining boards as ``vendor_paused_timeout``: no request was sent, so they are not
# counted as attempts and stay eligible next run.
PAUSED_LANE_GRACE_SECONDS = 30.0


class SweepState:
    """Shared by the lanes of one sweep: notices when only lanes waiting out a vendor pause are left.

    From that moment the waiting lanes share one grace period (``grace`` seconds on ``clock``).
    """

    def __init__(self, lanes: int, *, grace: float = PAUSED_LANE_GRACE_SECONDS,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._lanes = lanes
        self._finished = 0
        self._waiting = 0
        self._grace = grace
        self._clock = clock
        self._deadline: float | None = None
        self.only_pauses_left = threading.Event()

    def _update(self) -> None:
        if self._finished + self._waiting < self._lanes:
            self._deadline = None
            self.only_pauses_left.clear()
        elif self._deadline is None:
            self._deadline = self._clock() + self._grace
            self.only_pauses_left.set()

    def lane_finished(self) -> None:
        """Record that one lane has no board left."""
        with self._lock:
            self._finished += 1
            self._update()

    @contextmanager
    def waiting(self) -> Iterator[None]:
        """Count the calling lane as waiting out a pause while the block runs."""
        with self._lock:
            self._waiting += 1
            self._update()
        try:
            yield
        finally:
            with self._lock:
                self._waiting -= 1
                self._update()

    def grace_left(self) -> float | None:
        """Seconds left of the grace period, or ``None`` while some lane still has boards to list."""
        with self._lock:
            return None if self._deadline is None else max(0.0, self._deadline - self._clock())


@dataclass(slots=True)
class BoardFetch:
    """What listing one board produced: its raw postings, or the error record that replaces them.

    ``queried`` is False only for a board skipped before any request was attempted (global budget already spent).
    ``offer_recovery`` asks ``discover ats`` to offer the board to first-party board recovery.
    """

    postings: list | None = None
    error: dict | None = None
    queried: bool = True
    offer_recovery: bool = False


def defer_paused(client, vendor: str, seed, deferred: set[str]) -> bool:
    """Whether to retry ``seed`` after the other boards: its vendor is paused (not blocked) and it was not deferred."""
    budget = client.vendor_budget
    if budget is None or vendor in budget.blocked or vendor not in budget.paused_until or seed.seed_id in deferred:
        return False
    deferred.add(seed.seed_id)
    return True


def wait_out_pause(client, vendor: str, seed, deferred: set[str], sweep: SweepState) -> bool:
    """Before the retry of a deferred board, sleep through what is left of its vendor's pause when that is short.

    Returns False when the pause outlasts the grace period ``sweep`` gives once only paused lanes are left: the
    board is then skipped instead of retried.
    """
    budget = client.vendor_budget
    if budget is None or seed.seed_id not in deferred:
        return True
    remaining = budget.pause_remaining(vendor)
    allowance = client.vendor_allowance(vendor)
    # No request can follow the pause when the vendor's allowance or the client's global budget is spent: no wait
    # (Codex review of #211).
    spent = client.requests_made >= client.max_requests or (allowance is not None and allowance <= 0)
    if not remaining or remaining > MAX_PAUSE_WAIT_SECONDS or spent:
        return True
    with sweep.waiting():
        return _wait_within_grace(client, budget, vendor, remaining, sweep)


def _wait_within_grace(client, budget, vendor: str, remaining: float, sweep: SweepState) -> bool:
    """Wait out ``remaining`` seconds of pause, giving up once only paused lanes are left and the grace is shorter."""
    while True:
        grace = sweep.grace_left()
        if grace is not None:
            if remaining > grace:
                return False
            client.wait(remaining)
            return True
        # Other lanes are still listing boards: wait with them, but wake up as soon as they are done.
        if not sweep.only_pauses_left.wait(remaining):
            return True
        remaining = budget.pause_remaining(vendor) or 0.0
        if remaining <= 0:
            return True


def _budget_error(seed, exc: RequestBudgetExceeded, budget_spent: threading.Event) -> dict:
    """The error record of a board whose request a budget refused; a global refusal ends every lane's requests."""
    if exc.scope == "host":
        return {"seed_id": seed.seed_id, "error": "host_budget_exhausted", "host": exc.host, "skipped": True}
    if exc.scope == "vendor":
        return {"seed_id": seed.seed_id, "error": "vendor_budget_exhausted", "vendor": exc.vendor, "skipped": True}
    budget_spent.set()
    return {"seed_id": seed.seed_id, "error": "request_budget_exhausted", "skipped": True}


@dataclass(slots=True)
class _Lane:
    """One vendor's boards, listed in selection order with that vendor's deferral and Workday page split."""

    client: object
    timeout: float
    preferred_locations: Sequence[str]
    budget_spent: threading.Event
    items: list[tuple[int, object]]
    sweep: SweepState
    deferred: set[str] = field(default_factory=set)
    workday_left: int = 0
    gave_up: bool = False
    in_family: Callable[[str], bool] | None = None

    def run(self) -> dict[int, BoardFetch]:
        """List every board of the lane; a paused vendor's boards are retried once, after the lane's other boards."""
        try:
            return self._run()
        finally:
            self.sweep.lane_finished()

    def _run(self) -> dict[int, BoardFetch]:
        self.workday_left = sum(1 for _index, seed in self.items if seed.ats == "workday")
        queue = deque(self.items)
        out: dict[int, BoardFetch] = {}
        while queue:
            index, seed = queue.popleft()
            skip = self._skip_reason(seed)
            if skip is not None:
                # Like a board its vendor's breaker refused, a board left behind by a pause may move to another board.
                paused = skip["error"] == "vendor_paused_timeout" and seed.ats in self.client.vendors_blocked()
                out[index] = BoardFetch(error=skip, queried=False, offer_recovery=paused)
                continue
            result = self._fetch(seed)
            if result is None:  # deferred: its share of the Workday pages waits for the retry
                self.workday_left += seed.ats == "workday"
                queue.append((index, seed))
                continue
            out[index] = result
        return out

    def _skip_reason(self, seed) -> dict | None:
        """The skip record of a board that gets no request, after waiting out its vendor's pause when allowed."""
        if self.budget_spent.is_set():
            return {"seed_id": seed.seed_id, "error": "request_budget_exhausted", "skipped": True}
        if seed.seed_id in self.deferred and (
            self.gave_up or not wait_out_pause(self.client, seed.ats, seed, self.deferred, self.sweep)
        ):
            self.gave_up = True  # the rest of the lane is deferred boards of the same paused vendor
            return {"seed_id": seed.seed_id, "error": "vendor_paused_timeout", "vendor": seed.ats, "skipped": True}
        return None

    def _options(self, seed) -> dict:
        if seed.ats == "greenhouse":
            return {"include_content": True}  # fetch then builds Greenhouse-hosted postings with no request
        if seed.ats != "workday":
            return {}
        options: dict = {"preferred_locations": self.preferred_locations, "in_family": self.in_family}
        allowance = self.client.vendor_allowance("workday")
        if allowance is not None:
            options["max_pages"] = max(1, allowance // max(1, self.workday_left))
        self.workday_left -= 1
        return options

    def _fetch(self, seed) -> BoardFetch | None:
        """List one board; ``None`` when it is deferred until its vendor's pause is over."""
        try:
            postings = fetch_vendor_jobs(seed.ats, seed.board_identifier, client=self.client, timeout=self.timeout,
                                         **self._options(seed))
        except RequestBudgetExceeded as exc:
            return BoardFetch(error=_budget_error(seed, exc, self.budget_spent))
        except AtsClientError as exc:
            return BoardFetch(error={"seed_id": seed.seed_id, "error": str(exc)})
        except HttpError as exc:
            return self._http_failure(seed, exc)
        except URLRejected as exc:
            return BoardFetch(error={"seed_id": seed.seed_id, "error": f"url_rejected: {exc}"})
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            return BoardFetch(error={"seed_id": seed.seed_id, "error": f"unexpected_payload: {exc!r}"})
        return BoardFetch(postings=list(postings))

    def _http_failure(self, seed, exc: HttpError) -> BoardFetch | None:
        """The outcome of a board whose request was blocked or failed (``None``: retried after the pause)."""
        client = self.client
        if isinstance(exc, VendorBlocked):
            if defer_paused(client, exc.vendor, seed, self.deferred):
                return None
            # Hosts of this vendor (any tenant) answered 429/403 too often in this run: no request was sent.
            return BoardFetch(error={"seed_id": seed.seed_id, "error": "vendor_blocked", "vendor": exc.vendor,
                                     "host": exc.host, "skipped": True},
                              offer_recovery=exc.vendor in client.vendors_blocked())
        if isinstance(exc, HostBlocked):
            # The host kept answering 429/403: no request was sent for this board.
            return BoardFetch(error={"seed_id": seed.seed_id, "error": "host_blocked",
                                     "host": str(exc).split(": ", 1)[-1], "skipped": True}, offer_recovery=True)
        # The rate-limited answer that started a vendor pause: this board is retried after the others too.
        if exc.status_code == 429 and defer_paused(client, seed.ats, seed, self.deferred):
            return None
        return BoardFetch(error={"seed_id": seed.seed_id, "error": f"http_error: {exc} (status={exc.status_code})"},
                          offer_recovery=exc.status_code == 404 or seed.ats in client.vendors_blocked())


def sweep_boards(
    items: Sequence[tuple[int, object]], client, *, timeout: float, preferred_locations: Sequence[str] = (),
    max_lanes: int = MAX_LANES, budget_spent: threading.Event | None = None,
    paused_lane_grace: float | None = None, in_family: Callable[[str], bool] | None = None,
) -> dict[int, BoardFetch]:
    """List the boards of ``items`` (``(index, seed)`` pairs), one lane per vendor, up to ``max_lanes`` at a time.

    Returns each board's outcome by its index. ``budget_spent`` is set once the client's global request budget is
    spent; the boards no lane had reached by then are skipped. Once only lanes waiting out a vendor pause are left,
    they get ``paused_lane_grace`` seconds more (default ``PAUSED_LANE_GRACE_SECONDS``); boards whose pause outlasts it are skipped (``vendor_paused_timeout``).
    A failure no outcome covers ends the sweep with that exception once the running lanes have finished.
    """
    spent = budget_spent if budget_spent is not None else threading.Event()
    lanes: dict[str, list[tuple[int, object]]] = {}
    for index, seed in items:
        lanes.setdefault(str(seed.ats or "").strip().lower(), []).append((index, seed))
    if not lanes:
        return {}
    grace = PAUSED_LANE_GRACE_SECONDS if paused_lane_grace is None else paused_lane_grace
    sweep = SweepState(len(lanes), grace=grace)
    work: list[Callable[[], dict[int, BoardFetch]]] = [
        _Lane(client, timeout, preferred_locations, spent, lane, sweep, in_family=in_family).run
        for lane in lanes.values()
    ]
    out: dict[int, BoardFetch] = {}
    with ThreadPoolExecutor(max_workers=max(1, min(max_lanes, len(work))), thread_name_prefix="ats-lane") as pool:
        futures = [pool.submit(run) for run in work]
        for future in futures:
            out.update(future.result())
    return out
