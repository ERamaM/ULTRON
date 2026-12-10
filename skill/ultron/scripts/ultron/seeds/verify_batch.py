"""Concurrent verification of many proposals with the outcome a serial pass would give.

``verify_proposals`` runs ``verify_proposal`` for up to ``VERIFY_WORKERS`` proposals at a time on the run's shared
``HttpClient``, which keeps per-host and per-vendor spacing, pauses, breakers and request caps exact across threads.
Results are returned in input order. Proposals that name a careers page (``careers_url``) are tried first, then the
others, each group in input order: a named page is the strongest lead, and domain-only proposals ahead of it once
spent the call's page budget (campaign ab-fin5: Spacelift, team.blue and MGID left at ``page_budget_exhausted``).
The careers-page hop budget is the only state proposals share inside a call: a proposal asks for a page hop only once
every proposal tried before it has finished, so the hops go to the same proposals as in a serial pass whatever order
the threads run in. While no request cap or breaker is reached, the results therefore match a serial pass; once one
is, which requests got in before it depends on thread timing.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from ultron.infra.net import HttpClient
from ultron.seeds.page_hops import PageHops
from ultron.seeds.proposal import Proposal
from ultron.seeds.verify import VerifyResult, verify_proposal

# Proposals verified at the same time. Requests to one vendor still go one at a time at its spacing.
VERIFY_WORKERS = 8


class OrderedPageHops:
    """A ``PageHops`` budget shared by the proposals of one call, granted in input order.

    ``take(index, host)`` answers at once when the budget is already spent (it never grows back); otherwise it waits
    until every proposal before ``index`` has finished, so the hops it took are known, then takes from the budget.
    """

    def __init__(self, hops: PageHops, count: int) -> None:
        self._hops = hops
        self._done = [False] * count
        self._prefix = 0  # every proposal before this index has finished
        self._cond = threading.Condition()

    def _spent(self, host: str) -> bool:
        used = self._hops.used
        return sum(used.values()) >= self._hops.total or used.get(host, 0) >= self._hops.per_host

    def take(self, index: int, host: str) -> bool:
        """Take one page hop for proposal ``index`` on ``host``, as a serial pass would at that proposal."""
        with self._cond:
            if self._spent(host):
                return False
            self._cond.wait_for(lambda: self._prefix >= index)
            return self._hops.take(host)

    def finish(self, index: int) -> None:
        """Record that proposal ``index`` will take no more page hops."""
        with self._cond:
            self._done[index] = True
            while self._prefix < len(self._done) and self._done[self._prefix]:
                self._prefix += 1
            self._cond.notify_all()

    def turn(self, index: int) -> HopTurn:
        """The page-hop budget as proposal ``index`` sees it."""
        return HopTurn(self, index)


class HopTurn:
    """The ``take(host)`` view of an ``OrderedPageHops`` for one proposal (what ``verify_proposal`` calls)."""

    def __init__(self, hops: OrderedPageHops, index: int) -> None:
        self._hops = hops
        self._index = index

    def take(self, host: str) -> bool:
        """Take one page hop on ``host`` for this proposal."""
        return self._hops.take(self._index, host)


def verify_proposals(
    proposals: Sequence[Proposal], *, client: HttpClient, timeout: int, verify_only: bool = False,
    page_hops: PageHops | None = None, workers: int = VERIFY_WORKERS,
    guesses: Sequence[list[tuple[str, str]] | None] | None = None, include_content: bool = False,
) -> list[VerifyResult | None]:
    """Verify ``proposals`` concurrently, those naming a careers page first; results in input order.

    ``guesses``, when given, holds one entry per proposal: the ``guesses`` passed to ``verify_proposal`` for it.
    ``include_content`` is passed to every ``verify_proposal``.

    Once a verification reports ``budget_exhausted`` (the run's global request budget ran out), proposals that have
    not started yet are not tried: their entry is ``None``. Proposals already running finish with their own result.
    """
    hops = OrderedPageHops(page_hops if page_hops is not None else PageHops(), len(proposals))
    out_of_budget = threading.Event()
    # Turn ``n`` verifies proposal ``order[n]``: page hops and threads follow the turns, results the input.
    order = sorted(range(len(proposals)), key=lambda index: (not proposals[index].careers_url.strip(), index))

    def run(turn: int) -> VerifyResult | None:
        index = order[turn]
        try:
            if out_of_budget.is_set():
                return None
            result = verify_proposal(
                proposals[index], client=client, timeout=timeout, verify_only=verify_only,
                page_hops=hops.turn(turn), guesses=None if guesses is None else guesses[index],
                include_content=include_content,
            )
        finally:
            hops.finish(turn)
        if result.reason == "budget_exhausted":
            out_of_budget.set()
        return result

    if not proposals:
        return []
    results: list[VerifyResult | None] = [None] * len(proposals)
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(proposals)))) as pool:
        for turn, result in enumerate(pool.map(run, range(len(proposals)))):
            results[order[turn]] = result
    return results
