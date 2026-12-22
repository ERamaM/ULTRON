"""``discover feeds``: structured job feeds as candidate, seed and company sources."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict
from types import SimpleNamespace
from urllib.parse import urlparse

from ultron.core.ats.clients import AtsClientError
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host, plausible_company_name
from ultron.core.ats.vendors import SUPPORTED_ATS_DOMAINS, domain_matches
from ultron.core.discovery.prefilter import (
    is_clearly_ineligible_at_discovery,
    passes_coarse_prefilter,
    posting_rank_score,
)
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.discovery.url_filter import domain_of, normalize_url
from ultron.core.feeds.attribution import credited_source, listing_url, unchanged_application_url
from ultron.core.feeds.collectors import COLLECTORS
from ultron.core.feeds.open_index import SOURCE_ID as OPEN_INDEX
from ultron.core.feeds.role_search import SOURCES as ROLE_SOURCES
from ultron.core.feeds.teaching_vacancies import SOURCE_ID as TEACHING_VACANCIES
from ultron.core.feeds.urls import (
    SHORTENER_DOMAINS,
    candidate_urls_from_row,
    feed_link_kind,
    is_aggregator_host,
    parse_feed_url,
    redirect_targets,
)
from ultron.core.models import AtsBoardSeed, CandidateUrl
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.geography import geo_scope, location_scope, profile_home_country, scoped_eligibility_terms
from ultron.core.sectors import Sector, profile_sector_values
from ultron.core.text_clean import clean_text
from ultron.core.vocabulary import active_pack
from ultron.infra.http_errors import HttpError, RequestBudgetExceeded
from ultron.infra.net import URLRejected, top_hosts
from ultron.seeds import (
    COUNTRY_SLDS,
    FEED_PROPOSALS_FILE,
    LEGAL_COMPANY_SUFFIXES,
    THIRD_PARTY_DOMAINS,
    Proposal,
    SeedFileError,
    add_seeds,
    load_inventory,
)
from ultron.stages import request_limits, role_feeds
from ultron.stages.candidates import candidate_identity as _identity
from ultron.stages.candidates import primary_candidates, unmatched_openings
from ultron.stages.discover import profile_seed_scope
from ultron.stages.feed_listing import listing_fields
from ultron.stages.feed_sources import ROLE_SOURCE_PREFIX, feed_for_search, load_sources, source_matches_profile
from ultron.stages.http_factory import client_for_run
from ultron.stages.open_index import open_index_rows
from ultron.storage import runs

FEED_PREFIX = "feed:"
PROPOSALS_FILE = FEED_PROPOSALS_FILE
ERRORS_FILE = "feed_errors.jsonl"


def _posting_like(row: dict) -> SimpleNamespace:
    remote = row.get("remote_hint") or ("remote" if row.get("remote") is True else "")
    return SimpleNamespace(
        title=clean_text(row.get("title")),
        location=clean_text(row.get("location")),
        remote_hint=str(remote or ""),
        apply_url=str(row.get("url") or ""),
    )


_COUNTRY_SLDS = COUNTRY_SLDS  # arbeitnow.co.uk, foo.com.au
_GENERIC_HOST_LABELS = frozenset({"www", "jobs", "careers", "apply", "boards", "job", "work", "team"})
# Legal forms plus product words that do not distinguish a company's domain label.
_COMPANY_SUFFIXES = LEGAL_COMPANY_SUFFIXES | frozenset({"labs", "lab", "ai", "hq", "io", "app"})
_THIRD_PARTY_DOMAINS = THIRD_PARTY_DOMAINS


def _is_disallowed_proposal_host(host: str) -> bool:
    if is_aggregator_host(host) or is_direct_supported_ats_host(host):
        return True
    return any(
        domain_matches(host, d)
        for d in (*_THIRD_PARTY_DOMAINS, *SUPPORTED_ATS_DOMAINS, *SHORTENER_DOMAINS)
    )


def _normalize_company_token(text: str) -> str:
    """Lowercase ASCII-folded alphanumerics with trailing legal/product suffixes stripped."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii").lower()
    # Join dotted abbreviations like "S.L." / "S.A." before tokenizing so they stay one suffix token.
    folded = re.sub(r"\b([a-z])\.([a-z])\.?", r"\1\2", folded)
    tokens = re.findall(r"[a-z0-9]+", folded)
    while tokens and tokens[-1] in _COMPANY_SUFFIXES:
        tokens.pop()
    return "".join(tokens)


def _label_matches_company(label: str, company: str) -> bool:
    """The registrable domain's main label names ``company`` (not just contains its letters).

    ``Box`` must not claim ``dropbox.com`` or ``Meta`` ``metabase.com``: a short company name has to
    cover most of the label; a longer one may sit at its start or end (``spotify`` in
    ``lifeatspotify``); and a label that is a prefix or suffix of the full company name matches
    (``telekom`` for ``Deutsche Telekom``).
    """
    norm_label = _normalize_company_token(label)
    stripped = _normalize_company_token(company)
    full = re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKD", company).encode("ascii", "ignore").decode("ascii").lower())
    if len(stripped) < 3 or len(norm_label) < 3:
        return False
    if norm_label == stripped or norm_label == full:
        return True
    if (norm_label.startswith(stripped) or norm_label.endswith(stripped)) and (
        len(stripped) >= 5 or len(stripped) / len(norm_label) > 0.5
    ):
        return True
    return len(norm_label) >= 5 and any(f.startswith(norm_label) or f.endswith(norm_label) for f in (stripped, full))


def _company_domain_from_url(url: str, company: str = "") -> str:
    """Return a company's own domain from ``url``, or ``""`` for generic, third-party, or mismatched hosts."""
    parsed = parse_feed_url(url)
    if parsed is None:
        return ""
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "." not in host or ":" in host:
        return ""
    if _is_disallowed_proposal_host(host):
        return ""
    labels = [part for part in host.split(".") if part]
    if len(labels) < 2 or all(part.isdigit() for part in labels):
        return ""
    while len(labels) > 2 and labels[0] in _GENERIC_HOST_LABELS:
        labels.pop(0)
    if labels[0] in _GENERIC_HOST_LABELS:
        return ""
    if len(labels) == 2 and labels[0] in _COUNTRY_SLDS and len(labels[1]) == 2:
        return ""
    candidate = ".".join(labels)
    if _is_disallowed_proposal_host(candidate):
        return ""
    # Compare only the registrable domain's main label against the company name so generic or
    # third-party subdomains (e.g. hiring.acme.com for Foo, foo.airtable.com) never slip through.
    if len(labels) >= 3 and labels[-2] in _COUNTRY_SLDS and len(labels[-1]) == 2:
        reg_labels = labels[-3:]
    else:
        reg_labels = labels[-2:]
    registrable = ".".join(reg_labels)
    if _is_disallowed_proposal_host(registrable):
        return ""
    if not _label_matches_company(reg_labels[0], company):
        return ""
    return registrable


def _is_listing_link(url: str) -> bool:
    return feed_link_kind(url) in {"board_root", "company_page"}


def _direct_ats_url(row: dict, *, urls: list[str] | None = None) -> str:
    """The row's first ATS posting URL (MARK III ``harvest_ats_urls_from_rows``), else ``""``.

    Board roots are skipped: the seed loop already turns them into seeds for ``discover ats``.
    """
    for url in candidate_urls_from_row(row) if urls is None else urls:
        host = urlparse(url).netloc.lower()
        if host and is_direct_supported_ats_host(host) and not _is_listing_link(url):
            return url
    return ""


def _candidate(source: dict, row: dict, posting: SimpleNamespace, *, urls: list[str] | None = None) -> CandidateUrl | None:
    """Candidate for a feed posting: its direct ATS URL when the row has one, else its own URL.

    A row with no direct ATS URL whose URL is an aggregator's page gives no candidate (MARK III only
    harvests direct ATS URLs from feeds; such pages are outside the allowlist and never kept), except a Himalayas
    listing whose row carries the job's text. ``fetch`` also builds Teaching Vacancies rows directly from the API
    listing (``stages.feed_listing``).
    """
    direct = _direct_ats_url(row, urls=urls)
    url = direct or posting.apply_url.strip()
    listed = {} if direct else listing_fields(row, posting, source_id=source["id"])
    if source["id"] == TEACHING_VACANCIES and not listed:
        return None
    parsed = parse_feed_url(url)
    if parsed is None or (is_aggregator_host(parsed.netloc) and not listed):
        return None
    normalized = normalize_url(url)
    key = f"{FEED_PREFIX}{source['id']}"
    company = clean_text(row.get("company_name"))
    listing = listing_url(row.get("listing_url"), posting.apply_url)
    snippet = " | ".join(part for part in (posting.location, posting.remote_hint) if part).strip()
    return CandidateUrl(
        query_id=key,
        query="",
        source_url=url,
        normalized_url=normalized,
        domain=domain_of(normalized),
        ats_title=posting.title,
        ats_location=posting.location,
        ats_remote_hint=posting.remote_hint,
        ats_company=company,
        source_type=key,
        source_key=key,
        source_label=credited_source(listing) or f"Feed {source['id']}",
        listing_url=listing,
        application_url=listed.pop("application_url", "") or unchanged_application_url(listing, row.get("url")),
        hit_title=posting.title,
        snippet=snippet,
        company_hint=company,
        **listed,
    )


def listing_candidate(source_id: str, row: dict) -> CandidateUrl | None:
    """A complete listing on its own source, without following any links from the description."""
    posting = _posting_like(row)
    candidate = _candidate({"id": source_id}, row, posting, urls=[posting.apply_url])
    return candidate if candidate and candidate.board_text else None


def _error(source: dict, error: str, **extra) -> dict:
    return {"source": source["id"], "error": error, **extra}


def _collect(client, source: dict, timeout: int, errors: list[dict]) -> tuple[list[dict], str]:
    """Return ``(rows, status)`` with status ok | failed | skipped | budget_spent; never raises per-source errors.

    A feed on a host with a request limit (``request_limits.REQUEST_LIMITS``) is skipped while the limit is
    reached; a paged feed starts only when all its pages fit. The client charges each request it sends.
    """
    host = urlparse(str(source.get("url") or "")).hostname or ""
    try:
        if not request_limits.has_room(host, int(source.get("max_pages") or 1)):
            raise request_limits.RateLimited(host)
        rows, discards = COLLECTORS[source["parser"]](client, source, timeout)
    except request_limits.RateLimited:
        errors.append(_error(source, request_limits.RATE_LIMITED, skipped=True))
        return [], "skipped"
    except request_limits.QuotaStateError:
        errors.append(_error(source, request_limits.QUOTA_STATE_ERROR))
        return [], "failed"
    except RequestBudgetExceeded as exc:
        if exc.scope == "host":
            errors.append(_error(source, "host_budget_exhausted", host=exc.host, skipped=True))
            return [], "skipped"
        errors.append(_error(source, "request_budget_exhausted", skipped=True))
        return [], "budget_spent"
    except AtsClientError as exc:
        errors.append(_error(source, str(exc)))
        return [], "failed"
    except HttpError as exc:
        errors.append(_error(source, f"http_error: {exc} (status={exc.status_code})"))
        return [], "failed"
    except URLRejected as exc:
        errors.append(_error(source, f"url_rejected: {exc}"))
        return [], "failed"
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        errors.append(_error(source, f"unexpected_payload: {exc!r}"))
        return [], "failed"
    failed = bool(discards) and not rows
    for discard in discards:
        detail = str(discard.get("detail") or discard.get("reason"))
        errors.append(_error(source, detail, url=discard.get("url"), partial=not failed))
    if any(discard.get("budget_scope") == "global" for discard in discards):
        return rows, "budget_spent"
    return rows, "failed" if failed else "ok"


def _role_search_batches(client, profile: dict, timeout: int, errors: list[dict]):
    """``(source, rows, status)`` for each keyless role-search API, asked for the profile's target titles.

    Feeds read without a query return the newest jobs of every profession; these APIs answer the profile's own
    role, narrowed to its home country where the API filters by country (Himalayas).
    """
    terms = role_feeds.role_query_terms(profile)
    country = profile_home_country(profile.get("criteria")) or ""
    for role_source in ROLE_SOURCES:
        if role_source.keyed:
            continue
        source = {"id": f"{ROLE_SOURCE_PREFIX}{role_source.name}"}
        try:
            status, rows = role_feeds.role_source_rows(role_source, terms, client, timeout, country=country)
        except RequestBudgetExceeded:
            errors.append(_error(source, "request_budget_exhausted", skipped=True))
            yield source, [], "skipped"
            continue
        if status.get("error"):
            errors.append(_error(source, str(status["error"]), partial=bool(rows)))
        yield source, rows, {"failed": "failed", role_feeds.RATE_LIMITED: "skipped"}.get(status["status"], "ok")


def _open_index_batches(profile: dict, errors: list[dict]):
    """``(source, rows, status)`` of the public employer-board index, when it covers the profile's market.

    Its links are postings to read, not company hints.
    """
    status, rows = open_index_rows(profile)
    if status["status"] == "no_query":
        return
    source = {"id": OPEN_INDEX, "company_hints": False}
    if status.get("error"):
        errors.append(_error(source, status["error"]))
    yield source, rows, "failed" if status["status"] == "failed" else "ok"


def takes_technology_companies(profile: dict) -> bool:
    """Whether the bundled company lists (all of them tech companies) fit the profile.

    They are skipped only when every sector of the profile is a known non-technology sector (a nursing profile in
    ``pharma_health`` only got unrelated boards from them). No sectors, technology, or a free-text sector the
    vocabulary does not know ("saas") keep them.
    """
    sectors = profile_sector_values((profile.get("criteria") or {}).get("sectors"))
    known = {sector.value for sector in Sector}
    return not sectors or Sector.TECHNOLOGY in sectors or not sectors <= known


def discover_feeds(run_id: str) -> dict:
    """Collect candidate URLs and company hints from configured job feeds."""
    run = runs.load_run(run_id)
    settings = run["settings"]
    out_dir = runs.run_dir(run_id)
    profile = run.get("profile_snapshot") or {}
    profile_slug = run["profile_slug"]
    criteria = profile.get("criteria") or {}
    pack = active_pack(profile)
    geo = geo_scope(profile)
    scope = location_scope(profile)
    elig_terms = scoped_eligibility_terms(profile)
    remote_required = is_remote_required(criteria)
    title_vocabulary = build_title_vocabulary(criteria, vocabulary=pack)
    timeout = settings["ats_api_timeout"]
    # Large JSON feeds (e.g. arbeitnow ~10 MB) exceed the default 5 MB page cap.
    client = client_for_run(run, max_bytes=15_000_000, stage="feeds")

    inventory = load_inventory(profile_slug)
    known_boards = {seed_identity(s.ats, s.board_identifier) for s in inventory}
    known_companies = {s.company.strip().lower() for s in inventory if s.company}

    errors: list[dict] = []
    found: list[tuple[int, CandidateUrl]] = []
    new_seeds: dict[tuple[str, str], AtsBoardSeed] = {}
    proposals: dict[str, Proposal] = {}
    relevant_boards: set[tuple[str, str]] = set()  # new boards with at least one row that counts
    mentions: dict[str, int] = {}  # qualifying rows per proposed company (lowercased name)
    role_mentions: dict[str, int] = {}  # of those, rows a role-search API answered for this profile's role
    counts = {"ok": 0, "failed": 0, "skipped": 0}
    non_postings = 0  # board roots and company pages routed to seeds and hints instead of fetch
    budget_spent = False

    takes_tech = takes_technology_companies(profile)

    def batches():
        yield from _open_index_batches(profile, errors)
        for feed in load_sources():
            if not source_matches_profile(feed, criteria) or (feed.get("company_list") and not takes_tech):
                yield feed, [], "skipped"
                continue
            if budget_spent:
                errors.append(_error(feed, "request_budget_exhausted", skipped=True))
                yield feed, [], "skipped"
                continue
            scoped_feed = feed_for_search(feed, profile, settings["max_requests_per_host"])
            yield scoped_feed, *_collect(client, scoped_feed, timeout, errors)
        if not budget_spent:
            yield from _role_search_batches(client, profile, timeout, errors)

    for source, rows, status in batches():
        if status == "budget_spent":
            budget_spent = True
            status = "ok" if rows else "skipped"
        counts[status] += 1
        company_list = bool(source.get("company_list"))
        for row in rows:
            if not isinstance(row, dict):
                continue
            company = clean_text(row.get("company_name"))
            if not plausible_company_name(company):  # a sentence or a link pasted into the name field
                company = ""
            posting = _posting_like(row)
            relevant = passes_coarse_prefilter(posting, title_vocabulary=title_vocabulary, vocabulary=pack)
            ats_hit = False
            urls = [posting.apply_url] if source["id"] in {TEACHING_VACANCIES, OPEN_INDEX} else candidate_urls_from_row(
                row, on_invalid=lambda source=source: errors.append(_error(source, "invalid_feed_url")),
            )
            # The index names thousands of boards: its postings are read one by one, not added to the inventory.
            for url in urls if source["id"] != OPEN_INDEX else ():
                for link in (url, *redirect_targets(url)):
                    seed = extract_seed_from_url(link, company)
                    if seed is None:
                        continue
                    ats_hit = True
                    key = seed_identity(seed.ats, seed.board_identifier)
                    if key in known_boards:
                        continue
                    # A posting row counts for its board only when it passes the profile's prefilter; a
                    # company list names boards, not postings, so its rows always count.
                    if company_list or relevant:
                        relevant_boards.add(key)
                    if key not in new_seeds:
                        new_seeds[key] = seed.model_copy(update={
                            "source_type": "feed_discovered",
                            "source_label": f"Feed {source['id']}",
                            "source_url": link,
                        })
            if (
                not company_list
                and relevant
                and not is_clearly_ineligible_at_discovery(
                    posting, geo=geo, remote_required=remote_required, excluded_location_terms=scope["excluded_terms"],
                )
            ):
                candidate = _candidate(source, row, posting, urls=urls)
                if candidate is not None and _is_listing_link(candidate.source_url):
                    # A board root or company page is not one posting: its board became a seed above and
                    # its company a hint below, so it is not fetched as a posting.
                    non_postings += 1
                    candidate = None
                if candidate is not None:
                    score = posting_rank_score(
                        posting,
                        title_vocabulary=title_vocabulary,
                        vocabulary=pack,
                        geo=geo,
                        remote_required=remote_required,
                        preferred_regions=scope["preferred"],
                        eligibility_terms=elig_terms,
                        excluded_location_terms=scope["excluded_terms"],
                    )
                    found.append((score, candidate))
            if source.get("company_hints", True) and company and not ats_hit and (company_list or relevant):
                low = company.lower()
                if low not in known_companies:
                    mentions[low] = mentions.get(low, 0) + 1
                    if source["id"].startswith(ROLE_SOURCE_PREFIX):
                        role_mentions[low] = role_mentions.get(low, 0) + 1
                    url = str(row.get("url") or "").strip()
                    domain = _company_domain_from_url(url, company)
                    # A posting that fits the profile names a title the company's board should list.
                    title = posting.title if relevant and not company_list else ""
                    if low not in proposals:
                        source_url = url if parse_feed_url(url) else ""
                        proposals[low] = Proposal(company=company, domain=domain, source_url=source_url, title=title)
                    else:
                        if domain and not proposals[low].domain:
                            proposals[low].domain = domain  # a later row may name the company's own site
                        if title and not proposals[low].title:
                            proposals[low].title = title

    # Boards seen only in postings this profile would discard are not saved: they would fill the inventory
    # with other professions' boards (seed_yield ranks the saved ones by later keeps).
    to_save = [seed for key, seed in new_seeds.items() if key in relevant_boards]
    seeds_added = 0
    if to_save:
        try:
            seeds_added = add_seeds(to_save, profile_slug=profile_slug, country_scope=profile_seed_scope(profile))
        except SeedFileError as exc:
            errors.append({"source": "seeds", "error": f"seed_file_corrupt: {exc}"})

    # Rewrite only this stage's rows (other stages' rows stay); the first row per identity wins.
    existing = runs.read_jsonl(out_dir / "candidates.jsonl")
    kept_rows = [r for r in primary_candidates(existing) if not str(r.get("source_type") or "").startswith(FEED_PREFIX)]
    seen = {_identity(r) for r in kept_rows}
    candidates: list[CandidateUrl] = []
    for _score, candidate in sorted(found, key=lambda item: item[0], reverse=True):
        identity = _identity(candidate.model_dump())
        if identity in seen:
            continue
        seen.add(identity)
        candidates.append(candidate)

    runs.write_jsonl(out_dir / "candidates.jsonl", [*kept_rows, *candidates, *unmatched_openings(existing, seen)])
    # Companies a role search answered first (their postings match the profile's role, in its home country),
    # then the most mentioned: `seeds verify` and the unattended mode verify only the first
    # new_companies_per_run lines (stable sort keeps feed order among ties).
    ranked = sorted(proposals.items(), key=lambda item: (-role_mentions.get(item[0], 0), -mentions.get(item[0], 0)))
    runs.write_jsonl(out_dir / PROPOSALS_FILE, (asdict(p) for _low, p in ranked))
    runs.write_jsonl(out_dir / ERRORS_FILE, errors)
    runs.mark_stage(run_id, "discover_feeds")
    return {
        "sources_ok": counts["ok"],
        "sources_failed": counts["failed"],
        "sources_skipped": counts["skipped"],
        "candidates": len(candidates),
        "seeds_added": seeds_added,
        "feed_boards_irrelevant": len(new_seeds) - len(to_save),
        "company_hints": len(proposals),
        "feed_links_not_postings": non_postings,
        "requests": client.requests_made,
        "requests_by_domain": top_hosts(client.requests_by_host()),
    }
