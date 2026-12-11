"""``candidates add``: merge agent web-search results into the run's candidates."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, infer_vendor_from_host
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.urls import feed_link_kind, is_aggregator_board, is_aggregator_host, is_aggregator_name
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.core.text_clean import clean_text
from ultron.infra.urlpolicy import URLRejected, admit_url
from ultron.seeds import Proposal, load_inventory
from ultron.stages.expansion import record_aggregator_employers
from ultron.storage import runs

# ``search_pass`` of an agent web hit: its query is one of the run's stored ``query_plan`` strings, or any other
# query the agent added (adaptive follow-ups such as employer-scoped searches, cold-start ``site:`` searches).
WEB_PLANNED_PASS = "web_planned"
WEB_ADAPTIVE_PASS = "web_adaptive"
# Employer names of dropped aggregator listings shown in the output; the sweep tries their own boards.
AGGREGATOR_COMPANIES_SHOWN = 20


def candidate_identity(candidate: dict) -> str:
    """Return the canonical identity key string for a raw candidate row mapping."""
    return canonical_job_identity(
        candidate.get("source_url") or candidate.get("normalized_url") or "",
        source_type=candidate.get("source_type") or "",
        source_key=candidate.get("source_key") or "",
    ).identity_key


def web_search_pass(query: str, plan: set[str]) -> str:
    """Tag an agent web hit as planned (its query is in the stored plan) or adaptive; empty without a query."""
    if not query:
        return ""
    return WEB_PLANNED_PASS if query in plan else WEB_ADAPTIVE_PASS


def hit_drop_reason(url: str) -> str:
    """Why a web hit is not a candidate: ``blocked``, ``rejected``, ``aggregator`` or ``""`` (keep it).

    ``blocked``: a site whose terms forbid automated access (LinkedIn, Indeed, Glassdoor...). ``rejected``: not a
    safe public http(s) URL. ``aggregator``: a job board's copy of a posting, which the filter always discards as
    outside the ATS allowlist, so it is never fetched; so is an aggregator's own ATS board (``is_aggregator_board``),
    which hides the employer.
    """
    if is_blocked_source(url):
        return "blocked"
    try:
        admit_url(url)
    except URLRejected:
        return "rejected"
    aggregator = is_aggregator_host(domain_of(normalize_url(url))) or is_aggregator_board(url)
    return "aggregator" if aggregator else ""


def add_candidates(run_id: str, path: Path) -> dict:
    """Append deduplicated web-search candidate URLs from ``path`` into a sweep run.

    Scout runs resolve and judge finds in ``stages.scout_finds``; ``ultron candidates add`` picks the right one.
    """
    run = runs.load_run(run_id)
    rows = runs.read_jsonl(path)
    with runs.lock_candidate_inputs(run_id) as out_dir:
        result = _add_candidates(run, out_dir, rows)
        runs.mark_stage(run_id, "candidates")
        return result


def _record_aggregator_company(companies: dict[str, str], row: dict, drop: str) -> None:
    if drop != "aggregator":
        return
    # A reseller's own name on its hit (a posting "on behalf of a partner company") names no employer.
    name = clean_text(row.get("company"))
    if name and not is_aggregator_name(name):
        companies.setdefault(name, clean_text(row.get("title")))


def _search_proposal(
    candidate: CandidateUrl, listing: bool, known_seeds: set[tuple[str, str]], proposed: set[tuple[str, str]],
) -> dict | None:
    if not infer_vendor_from_host(candidate.domain):
        return None
    seed = extract_seed_from_url(candidate.source_url, candidate.ats_company)
    # A Workday search page names a large employer without evidence it hires the profile's roles.
    if seed is None or (listing and seed.ats == "workday"):
        return None
    key = (seed.ats, seed.board_identifier)
    if key in proposed or seed_identity(*key) in known_seeds:
        return None
    proposed.add(key)
    return asdict(Proposal(
        company=candidate.ats_company or seed.company, ats=seed.ats, board=seed.board_identifier,
        careers_url=candidate.source_url,
    ))


def _is_listing(candidate: CandidateUrl, posting_confirmed: bool) -> bool:
    kind = feed_link_kind(candidate.source_url)
    if kind != "company_page":
        return kind == "board_root"
    return not (
        posting_confirmed
        and candidate.ats_title
        and urlparse(candidate.source_url).path.strip("/")
        and not infer_vendor_from_host(candidate.domain)
    )


def _add_candidates(run: dict, out_dir: Path, rows: list[dict]) -> dict:
    existing = runs.read_jsonl(out_dir / "candidates.jsonl")
    seen_candidates = {candidate_identity(row) for row in existing}
    # A later hit can confirm an opening at a URL initially seen as an index.
    seen_listings: set[str] = set()
    known_seeds = {seed_identity(s.ats, s.board_identifier) for s in load_inventory(run["profile_slug"])}
    proposals_path = out_dir / runs.SEARCH_PROPOSALS_FILE
    previous_proposals = runs.read_jsonl(proposals_path)
    proposed = {(r.get("ats"), r.get("board")) for r in previous_proposals}
    plan = {str(query).strip() for query in run.get("query_plan") or []}

    added: list[CandidateUrl] = []
    duplicates = listings = 0
    dropped = dict.fromkeys(("blocked", "rejected", "aggregator"), 0)
    aggregator_companies: dict[str, str] = {}  # employer name -> the hit's title
    new_proposals: list[dict] = []
    for row in rows:
        url = str(row.get("url") or "").strip() if isinstance(row, dict) else ""
        drop = hit_drop_reason(url)
        if drop:
            dropped[drop] += 1
            _record_aggregator_company(aggregator_companies, row, drop)
            continue
        title = clean_text(row.get("title"))
        company = clean_text(row.get("company"))
        normalized = normalize_url(url)
        query = str(row.get("query") or "").strip()
        candidate = CandidateUrl(
            query_id=f"web:{len(existing) + len(added) + 1:03d}",
            query=query,
            source_url=url,
            normalized_url=normalized,
            domain=domain_of(normalized),
            ats_title=title,
            ats_company=company,
            source_type="web_search",
            source_key="web_search",
            source_label="Web search",
            search_pass=web_search_pass(query, plan),
            hit_title=title,
            company_hint=company,
        )
        identity = candidate_identity(candidate.model_dump())
        listing = _is_listing(candidate, row.get("posting_confirmed") is True)
        if identity in seen_candidates or (listing and identity in seen_listings):
            duplicates += 1
        elif listing:
            seen_listings.add(identity)
            listings += 1
        else:
            seen_candidates.add(identity)
            added.append(candidate)
        # A retry can still owe the board proposal for a previously saved candidate.
        if proposal := _search_proposal(candidate, listing, known_seeds, proposed):
            new_proposals.append(proposal)
    # Proposals are independently valid leads. Publish them first so retry needs only to add missing candidates.
    if new_proposals:
        runs.write_jsonl(proposals_path, [*previous_proposals, *new_proposals])
    if added or not (out_dir / "candidates.jsonl").is_file():
        runs.write_jsonl(out_dir / "candidates.jsonl", [*existing, *added])
    record_aggregator_employers(out_dir, aggregator_companies)  # the sweep tries their own boards
    return {"added": len(added), "duplicates": duplicates, "rejected": dropped["rejected"], "listings": listings,
            "blocked": dropped["blocked"], "seed_proposals": len(new_proposals), "aggregator_listings": dropped["aggregator"],
            "aggregator_companies": sorted(aggregator_companies, key=str.casefold)[:AGGREGATOR_COMPANIES_SHOWN]}
