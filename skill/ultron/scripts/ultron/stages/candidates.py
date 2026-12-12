"""``candidates add``: merge agent web-search results into the run's candidates."""

from __future__ import annotations

import hashlib
from dataclasses import asdict
from pathlib import Path
from urllib.parse import urlparse

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, infer_vendor_from_host
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.discovery.employer_links import EMPLOYER_INDEX, Opening, is_document_link
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.urls import feed_link_kind, is_aggregator_board, is_aggregator_host, is_aggregator_name
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.core.text_clean import clean_text
from ultron.infra.urlpolicy import URLRejected, admit_url
from ultron.seeds import Proposal, load_inventory
from ultron.stages.expansion import first_party_site, record_aggregator_employers
from ultron.storage import runs

# ``search_pass`` of an agent web hit: its query is one of the run's stored ``query_plan`` strings, or any other
# query the agent added (adaptive follow-ups such as employer-scoped searches, cold-start ``site:`` searches).
WEB_PLANNED_PASS = "web_planned"
WEB_ADAPTIVE_PASS = "web_adaptive"
# Employer names of dropped aggregator listings shown in the output; the sweep tries their own boards.
AGGREGATOR_COMPANIES_SHOWN = 20
# One explicit late batch, bounded independently of ordinary first-pass rescues.
MAX_EXTENSION_LINKS = 40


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
        runs.mark_stage(run_id, "candidates", web_inputs_changed=bool(result["added"] or result["seed_proposals"]))
        return result


def _record_aggregator_company(
    companies: dict[str, str], row: dict, drop: str, titles: RoleFamilyTitles, demand: dict[str, str],
) -> None:
    if drop != "aggregator":
        return
    # A reseller's own name on its hit (a posting "on behalf of a partner company") names no employer.
    name = clean_text(row.get("company"))
    if name and not is_aggregator_name(name):
        title = clean_text(row.get("title"))
        companies.setdefault(name, title)
        if title and titles.matches(title):
            demand.setdefault(name.casefold(), title)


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


def is_listing(candidate: CandidateUrl, posting_confirmed: bool) -> bool:
    """Return whether a hit points to a careers or board index instead of an individual vacancy."""
    kind = feed_link_kind(candidate.source_url)
    if kind != "company_page":
        return kind == "board_root"
    return not (
        posting_confirmed
        and candidate.ats_title
        and urlparse(candidate.source_url).path.strip("/")
        and not infer_vendor_from_host(candidate.domain)
    )


def _index_proposal(
    row: dict, url: str, sites: set[str], proposals: list[dict],
) -> str:
    """Record one explicitly submitted directory per employer, without promoting it to a posting."""
    company = clean_text(row.get("company"))
    parts = urlparse(url)
    if row["employer_index"] is not True or row.get("posting_confirmed") is True or not company:
        return "rejected"
    if not parts.path.strip("/") or parts.params or parts.port not in {None, 443} or urlparse(normalize_url(url)).query:
        return "rejected"
    page = parts._replace(query="", fragment="").geturl()
    site = first_party_site(page, company)
    if not site:
        return "rejected"
    if site in sites:
        return "duplicates"
    sites.add(site)
    proposals.append({**asdict(Proposal(company=company, careers_url=page)), "employer_index": True})
    return "listings"


def primary_candidates(rows: list[dict]) -> list[dict]:
    """Rows supplied directly or by a board or feed, excluding links discovery itself can rebuild."""
    return [row for row in rows if row.get("source_type") != EMPLOYER_INDEX]


def unmatched_openings(rows: list[dict], seen: set[str]) -> list[dict]:
    """Retain a derived candidate only until the run has a direct source for its posting."""
    return [row for row in rows if row.get("source_type") == EMPLOYER_INDEX and candidate_identity(row) not in seen]


def employer_candidates(
    pages: list[tuple[str, tuple[Opening, ...]]], titles: RoleFamilyTitles, seen: set[str], *, per_site: int,
    documents: bool = False,
) -> list[CandidateUrl]:
    """Unverified links that name this role family, without inherited board evidence or query attribution."""
    candidates = []
    for company, openings in pages:
        count = 0
        for url, title in openings:
            if count >= per_site:
                break
            if documents != is_document_link(url):
                continue
            key = canonical_job_identity(url).identity_key
            if key in seen or not titles.matches(title) or hit_drop_reason(url):
                continue
            seen.add(key)
            count += 1
            query_id = hashlib.sha256(key.encode()).hexdigest()[:16]
            candidates.append(CandidateUrl(
                query_id=f"employer:{query_id}", query="", source_url=url, normalized_url=url, domain=domain_of(url),
                hit_title=title, company_hint=company, source_type=EMPLOYER_INDEX, source_key=EMPLOYER_INDEX,
                source_label="Employer careers page",
            ))
    return candidates


def web_candidate(row: dict, url: str, plan: set[str], number: int) -> CandidateUrl:
    """Build a direct posting candidate from an admitted search hit."""
    title = clean_text(row.get("title"))
    company = clean_text(row.get("company"))
    normalized = normalize_url(url)
    query = str(row.get("query") or "").strip()
    return CandidateUrl(
        query_id=f"web:{number:03d}",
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


def _add_candidates(run: dict, out_dir: Path, rows: list[dict]) -> dict:
    previous = runs.read_jsonl(out_dir / "candidates.jsonl")
    existing = primary_candidates(previous)
    hints = {candidate_identity(r): r.get("hit_title") for r in previous if r.get("source_type") == EMPLOYER_INDEX}
    seen_candidates = {candidate_identity(row) for row in existing}
    # A later hit can confirm an opening at a URL initially seen as an index.
    seen_listings: set[str] = set()
    known_seeds = {seed_identity(s.ats, s.board_identifier) for s in load_inventory(run["profile_slug"])}
    proposals_path = out_dir / runs.SEARCH_PROPOSALS_FILE
    previous_proposals = runs.read_jsonl(proposals_path)
    proposed = {(r.get("ats"), r.get("board")) for r in previous_proposals}
    sites = {first_party_site(str(r.get("careers_url") or ""), str(r.get("company") or ""))
             for r in previous_proposals if r.get("employer_index") is True}
    plan = {str(query).strip() for query in run.get("query_plan") or []}

    added: list[CandidateUrl] = []
    counts = dict.fromkeys(("blocked", "rejected", "aggregator", "duplicates", "listings"), 0)
    aggregator_companies: dict[str, str] = {}  # employer name -> the hit's title
    demand: dict[str, str] = {}
    titles = RoleFamilyTitles.from_profile(run["profile_snapshot"])
    new_proposals: list[dict] = []
    for row in rows:
        url = str(row.get("url") or "").strip() if isinstance(row, dict) else ""
        drop = hit_drop_reason(url)
        if drop:
            counts[drop] += 1
            _record_aggregator_company(aggregator_companies, row, drop, titles, demand)
            continue
        if "employer_document" in row or is_document_link(url):
            counts["rejected"] += 1
            continue
        if "employer_index" in row:
            counts[_index_proposal(row, url, sites, new_proposals)] += 1
            continue
        candidate = web_candidate(row, url, plan, len(existing) + len(added) + 1)
        identity = candidate_identity(candidate.model_dump())
        listing = is_listing(candidate, row.get("posting_confirmed") is True)
        if identity in seen_candidates or (listing and identity in seen_listings):
            counts["duplicates"] += 1
        elif listing:
            seen_listings.add(identity)
            counts["listings"] += 1
        else:
            seen_candidates.add(identity)
            if not candidate.hit_title and hints.get(identity):
                candidate.hit_title = hints[identity]
            added.append(candidate)
        # A retry can still owe the board proposal for a previously saved candidate.
        if proposal := _search_proposal(candidate, listing, known_seeds, proposed):
            new_proposals.append(proposal)
    # Proposals are independently valid leads. Publish them first so retry needs only to add missing candidates.
    if new_proposals:
        runs.write_jsonl(proposals_path, [*previous_proposals, *new_proposals])
    if added or not (out_dir / "candidates.jsonl").is_file():
        runs.write_jsonl(out_dir / "candidates.jsonl", [*existing, *added, *unmatched_openings(previous, seen_candidates)])
    record_aggregator_employers(out_dir, aggregator_companies, demand=demand)
    return {"added": len(added), "duplicates": counts["duplicates"], "rejected": counts["rejected"],
            "listings": counts["listings"],
            "blocked": counts["blocked"], "seed_proposals": len(new_proposals), "aggregator_listings": counts["aggregator"],
            "aggregator_companies": sorted(aggregator_companies, key=str.casefold)[:AGGREGATOR_COMPANIES_SHOWN]}
