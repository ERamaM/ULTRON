"""Concurrent verification of many proposals with the outcome a serial pass would give.

``verify_proposals`` runs ``verify_proposal`` for up to ``VERIFY_WORKERS`` proposals at a time on the run's shared
``HttpClient``, which keeps per-host and per-vendor spacing, pauses, breakers and request caps exact across threads.
Results are returned in input order. Proposals that name a careers page (``careers_url``) are tried first, then the
others; within each group proposals that name no ATS board come before those that do, then input order. A named page
is the strongest lead, and domain-only proposals ahead of it once spent the call's page budget (campaign ab-fin5:
Spacelift, team.blue and MGID left at ``page_budget_exhausted``). A named board needs its careers page only when the
board misses, so a wrong board no longer spends the page budget before proposals that have only their page (A/B
session ab-sc2: five named Workday boards that missed competed for the page budget).
The careers-page hop budget is the only state proposals share inside a call: a proposal asks for a page hop only once
every proposal tried before it has finished, so the hops go to the same proposals as in a serial pass whatever order
the threads run in. While no request cap or breaker is reached, the results therefore match a serial pass; once one
is, which requests got in before it depends on thread timing.

Only the first ``DOMAIN_ONLY_FULL_GUESSES`` proposals of a call that name nothing but a company and its domain get
every slug guess; later ones guess only their domain slug on the vendors outside ``LOW_YIELD_VENDORS``
(``domain_slug_guesses``), then the careers-page hop as usual. In A/B session ab-mat1, 25 domain-only proposals of a
materials profile (and 14 retried) spent about 830 vendor requests on slug guesses and verified no board.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor

from ultron.infra.net import HttpClient
from ultron.seeds.guesses import domain_slug_guesses
from ultron.seeds.page_hops import PageHops
from ultron.seeds.proposal import Proposal
from ultron.seeds.verify import VerifyResult, verify_proposal

# Proposals verified at the same time. Requests to one vendor still go one at a time at its spacing.
VERIFY_WORKERS = 8
# Domain-only proposals of one call that get every slug guess, in input order; the rest guess their domain slug only.
DOMAIN_ONLY_FULL_GUESSES = 8


def is_domain_only(p: Proposal) -> bool:
    """Whether ``p`` names a company and its domain and nothing else (no board, page, posting or title)."""
    return bool(p.domain.strip()) and not any(
        value.strip() for value in (p.ats, p.board, p.careers_url, p.source_url, p.title))


def names_board(p: Proposal) -> bool:
    """Whether ``p`` names an ATS board (``ats`` + ``board``): its careers page is only a fallback for that board."""
    return bool(p.ats.strip() and p.board.strip())


def capped_guesses(
    proposals: Sequence[Proposal], guesses: Sequence[list[tuple[str, str]] | None] | None = None,
) -> list[list[tuple[str, str]] | None]:
    """The ``guesses`` entry of each proposal: the caller's, else, for a domain-only proposal after the first
    ``DOMAIN_ONLY_FULL_GUESSES`` of the call, its domain-slug guesses on the main vendors (``None``: every guess)."""
    entries: list[list[tuple[str, str]] | None] = list(guesses) if guesses is not None else [None] * len(proposals)
    domain_only = 0
    for index, proposal in enumerate(proposals):
        if entries[index] is not None or not is_domain_only(proposal):
            continue
        domain_only += 1
        if domain_only > DOMAIN_ONLY_FULL_GUESSES:
            entries[index] = domain_slug_guesses(proposal.domain)
    return entries


class OrderedPageHops:
    """A ``PageHops`` budget shared by the proposals of one call, granted in input order.

    ``take(index, host)`` answers at once when the budget is already spent (it never grows back); otherwise it waits
    until every proposal before ``index`` has finished, so the hops it took are known, then takes from the budget.
    """

    def __init__(self, hops: PageHops, count: int) -> None:
        self._hops = hops
        self._done = [False] * count
        self._prefix = 0  # every proposal before this index has finished
        self._closed = False
        self._cond = threading.Condition()

    def _spent(self, host: str) -> bool:
        used = self._hops.used
        return sum(used.values()) >= self._hops.total or used.get(host, 0) >= self._hops.per_host

    def take(self, index: int, host: str) -> bool:
        """Take one page hop for proposal ``index`` on ``host``, as a serial pass would at that proposal."""
        with self._cond:
            if self._spent(host):
                return False
            self._cond.wait_for(lambda: self._closed or self._prefix >= index)
            return not self._closed and self._hops.take(host)

    def finish(self, index: int) -> None:
        """Record that proposal ``index`` will take no more page hops."""
        with self._cond:
            self._done[index] = True
            while self._prefix < len(self._done) and self._done[self._prefix]:
                self._prefix += 1
            self._cond.notify_all()

    def close(self) -> None:
        """Grant no more hops and release every waiting proposal: the call failed, so earlier ones may never run."""
        with self._cond:
            self._closed = True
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
    """Verify ``proposals`` concurrently, those naming a careers page first and, within each group, those naming no ATS
    board before those that do; results in input order.

    ``guesses``, when given, holds one entry per proposal: the ``guesses`` passed to ``verify_proposal`` for it.
    Without one (``None``), a domain-only proposal past the call's first ``DOMAIN_ONLY_FULL_GUESSES`` guesses only its
    domain slug (``capped_guesses``).
    ``include_content`` is passed to every ``verify_proposal``.

    Once a verification reports ``budget_exhausted`` (the run's global request budget ran out), proposals that have
    not started yet are not tried: their entry is ``None``. Proposals already running finish with their own result.
    """
    hops = OrderedPageHops(page_hops if page_hops is not None else PageHops(), len(proposals))
    entries = capped_guesses(proposals, guesses)
    out_of_budget = threading.Event()
    # Turn ``n`` verifies proposal ``order[n]``: page hops and threads follow the turns, results the input.
    order = sorted(range(len(proposals)), key=lambda index: (not proposals[index].careers_url.strip(),
                                                              names_board(proposals[index]), index))

    def run(turn: int) -> VerifyResult | None:
        index = order[turn]
        try:
            if out_of_budget.is_set():
                return None
            result = verify_proposal(
                proposals[index], client=client, timeout=timeout, verify_only=verify_only,
                page_hops=hops.turn(turn), guesses=entries[index],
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
        try:
            for turn, result in enumerate(pool.map(run, range(len(proposals)))):
                results[order[turn]] = result
        except BaseException:
            # The pool cancels proposals that have not started, so they never finish their turn.
            hops.close()
            raise
    return results
