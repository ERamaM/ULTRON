"""Board leads from earlier runs: ATS boards and employer domains ULTRON already saw in its allowed sources.

Every run leaves employers behind in its run folder: web-search hits and feed postings on an ATS board, search
proposals that name a board, and feed company hints with the company's domain. Many were never verified, because
they came from another profile's run or did not fit that run's role family. ``discover ats`` (through
``stages.expansion``) verifies a few of them per run, after the run's own proposals, and stores the boards found
for the run's profile; the board catalog then offers the confirmed ones to every other profile (``stages.board_catalog``).

Only public ATS board endpoints of supported vendors are requested, through the run's vendor clients: a named board
is checked on its vendor, and a domain is guessed by its slug on vendors that have found boards (``LOW_YIELD_VENDORS``
only for ``DEFERRED_LEADS_PER_RUN`` leads, after every other lead). No careers page, aggregator page or lead source
is opened (``PageHops(total=0)``), and a row with any link to a blocked source (``core.discovery.blocked_sources``)
is dropped whole: an employer found on a site whose terms forbid automated access is never followed.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ultron import seeds as seed_store
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.ats.vendors import SUPPORTED_ATS_NAMES
from ultron.core.discovery.blocked_sources import is_blocked_host, is_blocked_source
from ultron.core.feeds.urls import is_aggregator_host
from ultron.infra import home
from ultron.infra.net import HttpClient
from ultron.seeds.guesses import domain_slug_guesses
from ultron.stages.feed_sources import load_sources
from ultron.storage import board_catalog, ledger, runs

# Most recent run folders read for leads.
HARVEST_RUNS = 30
# Leads verified per run: named boards (one or two requests each), then domains (one request or a few per vendor),
# then domains guessed on the low-yield vendors too.
BOARD_LEADS_PER_RUN = 20
# Domain guesses spend the run's shared vendor budget (about 13 requests a lead) and only find unconfirmed boards.
DOMAIN_LEADS_PER_RUN = 4
DEFERRED_LEADS_PER_RUN = 2
LEAD_SOURCE_TYPE = "catalog_lead"
_LEAD_SOURCE_LABEL = "Board lead from an earlier run"
_URL_FIELDS = ("source_url", "careers_url", "url")
# Verification outcomes that never checked the lead: it is not counted as tried.
_UNCHECKED = frozenset({
    "budget_exhausted", "host_blocked", "host_budget_exhausted", "page_budget_exhausted", "vendor_budget_exhausted",
})
_WEB_SOURCE_TYPE = "web_search"
_FEED_PREFIX = "feed:"
# Sites the owner forbids that ``domain_rules.yaml`` does not block (yet): a lead linking one is dropped too.
FORBIDDEN_LEAD_DOMAINS = ("welcometothejungle.com", "welcometothejungle.co", "infojobs.net", "remote.es")


@dataclass(frozen=True, slots=True)
class BoardLead:
    """A board (``ats`` + ``board``) or an employer domain to verify, keyed ``board:<seed id>`` or ``domain:<name>``."""

    key: str
    company: str
    ats: str = ""
    board: str = ""
    domain: str = ""

    def proposal(self) -> seed_store.Proposal:
        """The verification proposal: the board, or only the company and its domain (never a page to open)."""
        return seed_store.Proposal(company=self.company, domain=self.domain, ats=self.ats, board=self.board)


@dataclass
class LeadVerification:
    """Boards the leads found (stored for the run's profile) and their postings, by seed id."""

    verified: int = 0
    stored: list = field(default_factory=list)
    prefetched: dict[str, list] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)


def _host_of(value: str) -> str:
    try:
        return (urlsplit(value if "://" in value else f"//{value}").hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_forbidden_host(host: str) -> bool:
    """Whether ``host`` is a blocked source or one of ``FORBIDDEN_LEAD_DOMAINS`` (or a subdomain of one)."""
    host = str(host or "").strip().lower().rstrip(".")
    return is_blocked_host(host) or any(host == d or host.endswith(f".{d}") for d in FORBIDDEN_LEAD_DOMAINS)


def _links_blocked_source(row: Mapping[str, Any]) -> bool:
    urls = [str(row.get(name) or "") for name in _URL_FIELDS]
    return any(is_blocked_source(url) or is_forbidden_host(_host_of(url)) for url in urls if url)


def board_lead(company: str, ats: str, board: str) -> BoardLead | None:
    """The lead for a named board of a supported vendor, or ``None`` (unsupported vendor, blocked board host)."""
    ats, board = str(ats or "").strip().lower(), str(board or "").strip()
    if not ats or not board or ats not in SUPPORTED_ATS_NAMES or is_forbidden_host(_host_of(board)):
        return None
    try:
        key = seed_store.make_seed_id(ats, board)
    except ValueError:
        return None
    return BoardLead(f"board:{key}", company.strip() or board, ats=ats, board=board)


def domain_lead(company: str, domain: str) -> BoardLead | None:
    """The lead for an employer's own domain, or ``None`` (blocked, aggregator, ATS or unusable domain)."""
    reg = seed_store.registrable_domain(domain)
    if not reg or not company.strip() or is_forbidden_host(reg) or is_aggregator_host(reg):
        return None
    if is_direct_supported_ats_host(reg) or not domain_slug_guesses(reg):
        return None
    return BoardLead(f"domain:{reg}", company.strip(), domain=reg)


def allowed_candidate_source(source_type: object, feeds: frozenset[str]) -> bool:
    """Whether a candidate's ``source_type`` is web search or one of the enabled bundled ``feeds``.

    A retired or disabled feed (Working Nomads, Reed...) never seeds a lead, whatever URL its candidate carries.
    """
    text = str(source_type or "")
    return text == _WEB_SOURCE_TYPE or (text.startswith(_FEED_PREFIX) and text.removeprefix(_FEED_PREFIX) in feeds)


def enabled_feed_ids() -> frozenset[str]:
    """Ids of the enabled bundled feeds."""
    return frozenset(str(source["id"]) for source in load_sources())


def row_lead(row: object, feeds: frozenset[str] = frozenset()) -> BoardLead | None:
    """The lead of one proposal or candidate row, or ``None``; a row linking a blocked source never gives one.

    A proposal names a board (``ats`` + ``board``) or a domain. A web-search candidate, or a candidate of one of the
    enabled ``feeds``, gives the board of its own ATS URL; other candidates (those ``discover ats`` built from a
    board, already swept, included) give none.
    """
    if not isinstance(row, dict) or _links_blocked_source(row):
        return None
    company = str(row.get("company") or row.get("company_hint") or row.get("ats_company") or "").strip()
    if "source_type" in row:
        if not allowed_candidate_source(row.get("source_type"), feeds):
            return None
        seed = extract_seed_from_url(str(row.get("source_url") or ""), company)
        return board_lead(company, seed.ats, seed.board_identifier) if seed is not None else None
    if row.get("ats") or row.get("board"):
        return board_lead(company, str(row.get("ats") or ""), str(row.get("board") or ""))
    return domain_lead(company, str(row.get("domain") or ""))


def _run_rows(run_id: str) -> Iterable[object]:
    folder = runs.run_dir(run_id)
    for name in (seed_store.SEARCH_PROPOSALS_FILE, seed_store.FEED_PROPOSALS_FILE, "candidates.jsonl"):
        path = folder / name
        if path.is_file():
            yield from runs.read_jsonl(path)


def harvest_board_leads(run_ids: Iterable[str], *, known_boards: frozenset[str], known_companies: frozenset[str],
                        skip: frozenset[str] = frozenset()) -> tuple[list[BoardLead], list[BoardLead]]:
    """``(board leads, domain leads)`` from the run folders of ``run_ids``, most-seen first, each lead once.

    Boards already in the inventory (``known_boards``, seed ids), domains of companies already in it
    (``known_companies``, company keys) and the ``skip`` lead keys are left out.
    """
    seen: dict[str, tuple[BoardLead, int]] = {}
    feeds = enabled_feed_ids()
    for run_id in run_ids:
        try:
            rows = list(_run_rows(run_id))
        except (OSError, runs.RunNotFoundError):
            continue
        for row in rows:
            lead = row_lead(row, feeds)
            if lead is None or lead.key in skip:
                continue
            if lead.ats and lead.key.removeprefix("board:") in known_boards:
                continue
            if lead.domain and seed_store.company_key(lead.company) in known_companies:
                continue
            first, count = seen.get(lead.key, (lead, 0))
            seen[lead.key] = (first, count + 1)
    ranked = [lead for lead, _count in sorted(seen.values(), key=lambda item: -item[1])]
    return [lead for lead in ranked if lead.ats], [lead for lead in ranked if lead.domain]


def _ledger_ready() -> bool:
    return (home.ultron_home() / "ultron.sqlite3").exists()


def _skipped_leads() -> frozenset[str]:
    if not _ledger_ready():
        return frozenset()
    try:
        with closing(ledger.connect()) as conn:
            return board_catalog.leads_to_skip(conn)
    except sqlite3.Error:
        return frozenset()


def record_lead_outcomes(outcomes: Mapping[str, str], *, seeds_saved: bool) -> None:
    """Remember the checked leads, so a lead without a board waits before a retry.

    Call it once the boards the leads found were saved: when the seed file could not be saved (``seeds_saved`` false),
    verified leads are not recorded, so a later run verifies and stores them again.
    """
    kept = outcomes if seeds_saved else {key: status for key, status in outcomes.items() if status != "verified"}
    if not kept or not _ledger_ready():
        return
    try:
        with closing(ledger.connect()) as conn, conn:
            board_catalog.record_lead_attempts(conn, kept)
    except sqlite3.Error:
        return


def _as_lead_seed(result: seed_store.VerifyResult):
    """The seed to store for a lead's result: a verified board relabelled as a lead, or a tagged guessed board."""
    if result.status == "verified" and result.seed is not None:
        return result.seed.model_copy(update={"source_type": LEAD_SOURCE_TYPE, "source_label": _LEAD_SOURCE_LABEL})
    return seed_store.stored_seed(result)


def _lead_reason(out: LeadVerification, result: seed_store.VerifyResult) -> str:
    """Add the board ``result`` found (or the tagged guessed board) to ``out``; the lead's outcome."""
    seed = _as_lead_seed(result)
    if seed is not None:
        out.stored.append(seed)
    if result.status == "verified" and result.seed is not None:
        out.verified += 1
        if result.seed.ats != "workday":  # Workday verification only samples pages
            out.prefetched[result.seed.seed_id] = list(result.jobs)
        return "verified"
    # The careers page is never opened (no page hops): a lead whose guesses found nothing found no board.
    return "no_board_found" if result.reason == "page_budget_exhausted" else result.reason


def _check_leads(out: LeadVerification, leads: list[BoardLead], guesses: list[list[tuple[str, str]] | None], *,
                 client: HttpClient, timeout: int) -> tuple[list[str], bool]:
    """Verify ``leads`` concurrently (``seeds.verify_batch``); ``(outcomes in lead order, budget_spent)``.

    Results are added to ``out`` in lead order. A lead left unstarted once the request budget ran out is
    ``budget_exhausted``.
    """
    # With Greenhouse postings' text: discover reuses the postings of a verified lead (see ``verify_search_proposals``).
    results = seed_store.verify_proposals(
        [lead.proposal() for lead in leads], client=client, timeout=timeout, verify_only=True,
        page_hops=seed_store.PageHops(total=0), guesses=guesses, include_content=True,
    )
    reasons = ["budget_exhausted" if result is None else _lead_reason(out, result) for result in results]
    return reasons, "budget_exhausted" in reasons


def verify_leads(leads: Iterable[BoardLead], *, client: HttpClient, timeout: int) -> tuple[LeadVerification, bool]:
    """Verify board and domain leads concurrently, results kept in lead order; ``(found, budget_spent)``.

    Domain leads are guessed on the vendors outside ``LOW_YIELD_VENDORS``; the first ``DEFERRED_LEADS_PER_RUN`` that
    found no board are then guessed on those vendors too, after every other lead.
    """
    out = LeadVerification()
    leads = list(leads)
    reasons, spent = _check_leads(out, leads, [domain_slug_guesses(lead.domain) if lead.domain else None
                                               for lead in leads], client=client, timeout=timeout)
    retry: list[BoardLead] = []
    for lead, reason in zip(leads, reasons):
        if lead.domain and reason == "no_board_found" and len(retry) < DEFERRED_LEADS_PER_RUN:
            retry.append(lead)  # not recorded yet: the low-yield vendors are still to try
        elif reason not in _UNCHECKED:
            out.outcomes[lead.key] = reason
    if spent or not retry:
        return out, spent
    reasons, spent = _check_leads(out, retry, [domain_slug_guesses(lead.domain, low_yield=True) for lead in retry],
                                  client=client, timeout=timeout)
    for lead, reason in zip(retry, reasons):
        if reason not in _UNCHECKED:
            out.outcomes[lead.key] = reason
    return out, spent


def collect_board_leads(known: Iterable[tuple[str, str]]) -> list[BoardLead]:
    """This run's leads to verify, from the ``HARVEST_RUNS`` latest runs: named boards first, then domains.

    ``known`` holds the ``seed_identity`` of boards already handled in this run; every inventory board, and the
    domain of every inventory company, is left out too.
    """
    rows = seed_store.inventory_rows(None)
    known_boards = frozenset({seed_store.make_seed_id(s.ats, s.board_identifier) for s in rows}
                             | {":".join(pair) for pair in known})
    companies = frozenset(seed_store.company_key(s.company) for s in rows)
    run_ids = [str(item.get("run_id") or "") for item in runs.list_runs()[:HARVEST_RUNS]]
    boards, domains = harvest_board_leads([r for r in run_ids if r], known_boards=known_boards,
                                          known_companies=companies, skip=_skipped_leads())
    return [*boards[:BOARD_LEADS_PER_RUN], *domains[:DOMAIN_LEADS_PER_RUN]]


def verify_board_leads(leads: list[BoardLead], *, client: HttpClient, timeout: int) -> LeadVerification:
    """Verify ``leads``; the caller saves the boards found, then records the outcomes (``record_lead_outcomes``)."""
    if not leads:
        return LeadVerification()
    found, _spent = verify_leads(leads, client=client, timeout=timeout)
    return found
