"""``candidates add``: merge agent web-search results into the run's candidates."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, infer_vendor_from_host
from ultron.core.discovery.portal_hints import PORTAL_SOURCE_PREFIX, portal_hint, portal_of
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.urls import feed_link_kind
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.core.text_clean import clean_text
from ultron.infra.urlpolicy import URLRejected, admit_url
from ultron.seeds import Proposal, company_key, is_unconfirmed, load_inventory
from ultron.storage import runs


def candidate_identity(candidate: dict) -> str:
    """Return the canonical identity key string for a raw candidate row mapping."""
    return canonical_job_identity(
        candidate.get("source_url") or candidate.get("normalized_url") or "",
        source_type=candidate.get("source_type") or "",
        source_key=candidate.get("source_key") or "",
    ).identity_key


def add_candidates(run_id: str, path: Path) -> dict:
    """Append deduplicated web-search candidate URLs from ``path`` into a sweep run.

    Scout runs resolve and judge finds in ``stages.scout_finds``; ``ultron candidates add`` picks the right one.
    A posting URL on a job portal ULTRON does not fetch (``core.discovery.portal_hints``) is never a candidate: the
    employer it names becomes a company proposal, verified by ``discover ats`` like the other search proposals.
    """
    run = runs.load_run(run_id)
    rows = runs.read_jsonl(path)
    out_dir = runs.run_dir(run_id)
    existing = runs.read_jsonl(out_dir / "candidates.jsonl")
    seen = {candidate_identity(row) for row in existing}
    inventory = load_inventory(run["profile_slug"])
    known_seeds = {seed_identity(s.ats, s.board_identifier) for s in inventory}
    prior = runs.read_jsonl(out_dir / "seed_proposals_from_search.jsonl")
    proposed = {(r.get("ats"), r.get("board")) for r in prior}
    # Companies already known or proposed: a portal hint for them adds nothing.
    # Unconfirmed (guessed) boards do not count: their ownership was never proven, so the lead stays useful.
    companies = ({company_key(s.company) for s in inventory if not is_unconfirmed(s)}
                 | {company_key(str(r.get("company") or "")) for r in prior})
    companies.discard("")

    added: list[CandidateUrl] = []
    duplicates = rejected = listings = portal_hints = 0
    new_proposals: list[dict] = []
    for row in rows:
        url = str(row.get("url") or "").strip() if isinstance(row, dict) else ""
        if url and portal_of(url):
            portal_hints += 1
            proposal = _portal_proposal(row, url, companies)
            if proposal is not None:
                new_proposals.append(proposal)
            continue
        try:
            admit_url(url)
        except URLRejected:
            rejected += 1
            continue
        title = clean_text(row.get("title"))
        company = clean_text(row.get("company"))
        normalized = normalize_url(url)
        candidate = CandidateUrl(
            query_id=f"web:{len(existing) + len(added) + 1:03d}",
            query=str(row.get("query") or "").strip(),
            source_url=url,
            normalized_url=normalized,
            domain=domain_of(normalized),
            ats_title=title,
            ats_company=company,
            source_type="web_search",
            source_key="web_search",
            source_label="Web search",
            hit_title=title,
            company_hint=company,
        )
        identity = candidate_identity(candidate.model_dump())
        if identity in seen:
            duplicates += 1
            continue
        seen.add(identity)
        # A board root or careers index is not a posting: its board is proposed below, the page is not fetched.
        listing = feed_link_kind(url) in {"board_root", "company_page"}
        if listing:
            listings += 1
        else:
            added.append(candidate)
        if infer_vendor_from_host(candidate.domain):
            seed = extract_seed_from_url(url, company)
            if seed is None or (listing and seed.ats == "workday"):
                # A Workday site's search page names a large employer, not a board with the profile's roles
                # (campaign E12: 259 Workday requests on Samsung, Santander, 3M... boards with nothing relevant).
                continue
            key = (seed.ats, seed.board_identifier)
            if key not in proposed and seed_identity(*key) not in known_seeds:
                proposed.add(key)
                new_proposals.append(asdict(Proposal(
                    company=company or seed.company, ats=seed.ats, board=seed.board_identifier, careers_url=url,
                )))
    runs.append_jsonl(out_dir / "candidates.jsonl", added)
    if new_proposals:
        runs.append_jsonl(out_dir / "seed_proposals_from_search.jsonl", new_proposals)
    runs.mark_stage(run_id, "candidates")
    return {"added": len(added), "duplicates": duplicates, "rejected": rejected, "listings": listings,
            "portal_hints": portal_hints, "seed_proposals": len(new_proposals)}


def _portal_proposal(row: dict, url: str, companies: set[str]) -> dict | None:
    """The company proposal for a portal posting row, or ``None`` when it names no new employer.

    The portal URL is not kept as a careers URL, so verification never requests it. The posting title is kept as
    ``portal_title``, outside the proposal fields: a title on a public portal is no proof that a guessed board
    with the company's name is the company's (anyone can copy it), so ownership needs the usual evidence.
    """
    hint = portal_hint(url, company=clean_text(row.get("company")), title=clean_text(row.get("title")))
    key = company_key(hint.company) if hint is not None else ""
    if not key or key in companies:
        return None
    companies.add(key)
    return {**asdict(Proposal(company=hint.company)), "portal_title": hint.title, "source": PORTAL_SOURCE_PREFIX + hint.portal}
