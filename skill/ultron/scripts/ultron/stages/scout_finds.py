"""``candidates add`` in scout runs: resolve every find, and take verified finds as the agent judged them.

A find is a JSONL row with a ``url``. A row with a ``verdict`` is a verified find: the agent opened the posting and
judged it, so ULTRON only normalizes it, removes duplicates and flags it against memory (``scout_verified``). A
row without one is an unverified find: it is fetched, filtered and queued like any other candidate.

Either way, a supported ATS posting keeps its URL, an employer page is kept as an ``employer_page`` posting, and
an aggregator page is resolved to the employer posting it links to or stored as ``unresolved_aggregator``.
"""

from __future__ import annotations

from contextlib import closing
from dataclasses import asdict
from typing import Any

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, infer_vendor_from_host
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.attribution import credited_source, listing_url, unchanged_application_url
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.core.text_clean import clean_text
from ultron.infra import home
from ultron.infra.vendor_budget import VendorBudget
from ultron.seeds import Proposal, load_inventory
from ultron.seeds.inventory import confirmed_board_claims, inventory_rows, is_unconfirmed_board, make_seed_id
from ultron.stages import scout_verified
from ultron.stages.candidates import candidate_identity
from ultron.stages.http_factory import HOST_BLOCK_THRESHOLD, client_for_run
from ultron.stages.scout_resolve import EMPLOYER_PAGE, Resolution, classify_find, is_recruiter, resolve_aggregator
from ultron.storage import ledger, runs, scout_memory

UNRESOLVED_FILE = "unresolved_finds.jsonl"
BLOCKED_FLAGS = {"rejected": "already_rejected", "applied": "already_applied"}


def web_candidate(url: str, row: dict, query_id: str, source_type: str = "web_search", search_pass: str = "") -> CandidateUrl:
    """The candidate row of a find at ``url``; ``source_type`` is ``web_search`` or ``employer_page``.

    A ``listing_url`` in ``row`` on a job source whose terms ask for credit is kept, and names the source.
    """
    title, company = clean_text(row.get("title")), clean_text(row.get("company"))
    normalized = normalize_url(url)
    listing = listing_url(row.get("listing_url"))
    label = credited_source(listing) or ("Employer page" if source_type == EMPLOYER_PAGE else "Web search")
    return CandidateUrl(
        query_id=query_id, query=str(row.get("query") or "").strip(), source_url=url, normalized_url=normalized,
        domain=domain_of(normalized), ats_title=title, ats_company=company, ats_location=clean_text(row.get("location")),
        source_type=source_type, source_key=source_type, source_label=label, hit_title=title, company_hint=company,
        search_pass=search_pass, listing_url=listing,
        application_url=unchanged_application_url(listing, row.get("application_url") or url),
    )


def seed_proposal(url: str, company: str, known: set, proposed: set) -> dict | None:
    """A seed proposal for the supported ATS board of ``url`` when it is neither known nor proposed yet."""
    if not infer_vendor_from_host(domain_of(normalize_url(url))) or is_recruiter(company):
        return None
    seed = extract_seed_from_url(url, company)
    if seed is None:
        return None
    key = (seed.ats, seed.board_identifier)
    if key in proposed or seed_identity(*key) in known:
        return None
    proposed.add(key)
    return asdict(Proposal(company=company or seed.company, ats=seed.ats, board=seed.board_identifier, careers_url=url))


def _listing_result(row: dict, evidence: dict) -> Resolution:
    """Only the judged vacancy delivered by Quick can use the feed reading in place of a page."""
    url = str(row.get("url") or "").strip()
    job = evidence.get("job") or {}
    display = evidence.get("feed_display") or {}
    if (url != evidence.get("url") or row.get("listing_url") != evidence.get("listing_url")
            or any(clean_text(row.get(key)) not in {clean_text(job.get(key)), clean_text(display.get(key))}
                   for key in ("company", "title"))):
        return Resolution("rejected", reason="missing_or_changed_feed_evidence")
    return Resolution("feed_listing", url=url, source_type=evidence["source_type"])


def _resolve(row: dict, run: dict, client_box: list, vendor_budget: VendorBudget | None) -> Resolution:
    url = str(row.get("url") or "").strip()
    found = classify_find(url)
    if found.outcome != "aggregator":
        return found
    if not client_box:
        options = {"vendor_budget": vendor_budget} if vendor_budget is not None else {}
        client_box.append(client_for_run(run, block_threshold=HOST_BLOCK_THRESHOLD, **options))
    return resolve_aggregator(url, client_box[0], run["settings"]["ats_api_timeout"], clean_text(row.get("company")))


def memory_flags(profile_slug: str, keys: list[str]) -> dict[str, str]:
    """The scout-memory flag of each identity key (``new`` for every key before the first ledger exists)."""
    if not keys or not (home.ultron_home() / "ultron.sqlite3").exists():
        return dict.fromkeys(keys, "new")
    with closing(ledger.connect()) as conn:
        return scout_memory.flags(conn, profile_slug, keys)


class _Batch:
    """The state one ``candidates add`` call builds before it writes the run files."""

    def __init__(self, run_id: str, run: dict) -> None:
        self.run, self.out_dir = run, runs.run_dir(run_id)
        self.candidates = runs.read_jsonl(self.out_dir / "candidates.jsonl")
        self.by_identity = {candidate_identity(row): row for row in self.candidates}
        inventory = load_inventory(run["profile_slug"])
        self.known = {seed_identity(seed.ats, seed.board_identifier) for seed in inventory}
        claims = confirmed_board_claims(inventory_rows(None))
        self.unconfirmed = {make_seed_id(seed.ats, seed.board_identifier) for seed in inventory
                            if is_unconfirmed_board(seed, claims)}
        self.proposals_path = self.out_dir / runs.SEARCH_PROPOSALS_FILE
        self.previous_proposals = runs.read_jsonl(self.proposals_path)
        self.proposed = {(r.get("ats"), r.get("board")) for r in self.previous_proposals}
        self.added = 0
        self.unresolved: list[dict] = []
        self.proposals: list[dict] = []
        self.verified: list[dict] = []

    def add_candidate(self, candidate: CandidateUrl, identity: str, *, judged: bool) -> bool:
        """Add ``candidate`` unless the run has it; a verified find marks an existing one as judged."""
        if proposal := seed_proposal(candidate.source_url, candidate.ats_company, self.known, self.proposed):
            self.proposals.append(proposal)
        existing = self.by_identity.get(identity)
        if existing is not None:
            if candidate.unverified_employer:
                existing["unverified_employer"] = True
            if judged:
                existing["search_pass"] = scout_verified.JUDGED_PASS
            return False
        row = candidate.model_dump(mode="json")
        self.candidates.append(row)
        self.by_identity[identity] = row
        self.added += 1
        return True


def _first_pass(
    rows: list, run: dict, batch: _Batch, boards: dict[str, str], vendor_budget: VendorBudget | None,
    unverified_identities: frozenset[str], listings: dict[str, dict],
) -> list[dict]:
    """Validate, resolve and identify every row; nothing is written yet.

    ``boards`` maps posting URLs to the ``vendor:board`` that listed them (trusted, from ULTRON's own records), so
    a posting on an employer's domain keeps its board identity.
    """
    client_box: list = []
    items = []
    for number, raw in enumerate(rows, start=1):
        row = raw if isinstance(raw, dict) else {}
        item: dict[str, Any] = {"row": number, "url": str(row.get("url") or ""), "_row": row}
        if scout_verified.is_verified(row):
            try:
                item["_judgment"] = scout_verified.judgment(row)
            except scout_verified.InvalidFind as exc:
                items.append({**item, "outcome": "invalid", "reason": str(exc)})
                continue
        key = str(row.get("id") or "")
        if "_judgment" in item and key in listings:
            result = _listing_result(row, listings[key])
        else:
            result = _resolve(row, run, client_box, vendor_budget)
        item["outcome"] = result.outcome
        if result.reason:
            item["reason"] = result.reason
        if result.outcome == "unresolved_aggregator":
            batch.unresolved.append({"row": number, "url": item["url"], "outcome": result.outcome,
                                     "reason": result.reason, "company": clean_text(row.get("company")),
                                     "title": clean_text(row.get("title"))})
        if result.url:
            judged = "_judgment" in item
            # A listing ULTRON read from a credited source (its cache) or the find's own URL there keeps the credit.
            item["_candidate"] = web_candidate(
                result.url, {**row, "listing_url": listing_url(row.get("listing_url"), item["url"])}, f"scout:{len(batch.candidates) + number:03d}", result.source_type,
                scout_verified.JUDGED_PASS if judged else "",
            )
            if result.outcome == "feed_listing":
                item["_candidate"].application_url = result.url
            if board := boards.get(item["_candidate"].normalized_url):
                item["_candidate"].source_type, item["_candidate"].source_key = "ats_api", board
            candidate = item["_candidate"]
            item["identity_key"] = identity = candidate_identity(candidate.model_dump())
            existing = batch.by_identity.get(identity, {})
            if not board and batch.unconfirmed and (seed := extract_seed_from_url(result.url, "")):
                board = make_seed_id(seed.ats, seed.board_identifier)
            candidate.unverified_employer = (board in batch.unconfirmed or existing.get("unverified_employer") is True
                                             or identity in unverified_identities
                                             or (bool(unverified_identities) and
                                                 canonical_job_identity(item["url"]).identity_key in unverified_identities))
            item["canonical_url"] = candidate.normalized_url
        items.append(item)
    return items


def _store(item: dict, batch: _Batch) -> None:
    """Record one resolved find: a verified find with its judgment, an unverified one as a candidate."""
    candidate, identity, flag = item["_candidate"], item["identity_key"], item["memory"]
    judgment = item.get("_judgment")
    if judgment is None:
        if not batch.add_candidate(candidate, identity, judged=False):
            item["outcome"] = "duplicate"
        return
    if flag in BLOCKED_FLAGS:
        item["outcome"] = BLOCKED_FLAGS[flag]
        return
    batch.add_candidate(candidate, identity, judged=True)
    board = candidate.source_key if candidate.source_type == "ats_api" else ""  # only ever set from trusted records
    # A source that asks for its application link unchanged (Himalayas) keeps the link as given.
    link = candidate.application_url or candidate.normalized_url
    # The posting read keys the find (``identity``); a kept link stores it beside, so the ledger keys it the same.
    posting = candidate.source_url if candidate.application_url else ""
    batch.verified.append({**judgment, "identity_key": identity, "apply_url": link, "posting_url": posting,
                           "source_type": candidate.source_type, "source_key": board, "memory": flag,
                           "listing_url": candidate.listing_url,
                           "unverified_employer": candidate.unverified_employer})
    item.update(outcome="verified", judged=True)


def _summary(items: list[dict], batch: _Batch, verified: dict[str, dict]) -> dict:
    report = [{k: v for k, v in item.items() if not k.startswith("_")} for item in items]
    outcomes: dict[str, int] = {}
    memory: dict[str, int] = {}
    for item in report:
        outcomes[item["outcome"]] = outcomes.get(item["outcome"], 0) + 1
        if "memory" in item:
            memory[item["memory"]] = memory.get(item["memory"], 0) + 1
    return {"added": batch.added, "outcomes": outcomes, "memory": memory, "seed_proposals": len(batch.proposals),
            "verified": scout_verified.verdict_counts(verified), "rows": report}


def add_scout_finds(
    run_id: str, run: dict, rows: list, *, boards: dict[str, str] | None = None,
    vendor_budget: VendorBudget | None = None, unverified_identities: frozenset[str] = frozenset(),
    listings: dict[str, dict] | None = None,
) -> dict:
    """Resolve the agent's finds in a scout run and report the outcome and memory flag of every row.

    Verified finds (rows with a ``verdict``) are stored in ``judged_finds.jsonl`` and never fetched or queued; a
    verified find the user rejected or applied to is reported and left out. Unverified finds become candidates
    as before. Aggregator finds that do not resolve go to ``unresolved_finds.jsonl`` and are never exported.
    Every new supported board is proposed as a seed (never one of a staffing agency) for ``discover ats``.
    ``boards`` (trusted posting URL -> ``vendor:board``) keeps the board identity of postings ULTRON listed.
    The trusted cache may also supply canonical identities of postings with unconfirmed board ownership.
    Only a recent full feed posting from that cache can substitute for resolving an aggregator.
    """
    with runs.lock_candidate_inputs(run_id):
        batch = _Batch(run_id, run)
        items = _first_pass(rows, run, batch, boards or {}, vendor_budget, unverified_identities, listings or {})
        flags = memory_flags(run["profile_slug"], [item["identity_key"] for item in items if "identity_key" in item])
        for item in items:
            if "identity_key" in item:
                item["memory"] = flags[item["identity_key"]]
                _store(item, batch)
        if batch.proposals:
            runs.write_jsonl(batch.proposals_path, [*batch.previous_proposals, *batch.proposals])
        runs.write_jsonl(batch.out_dir / "candidates.jsonl", batch.candidates)
        runs.append_jsonl(batch.out_dir / UNRESOLVED_FILE, batch.unresolved)
        verified = scout_verified.store_verified(batch.out_dir, batch.verified)
        runs.mark_stage(run_id, "candidates")
        return _summary(items, batch, verified)
