"""One opt-in batch of new posting links after a Full sweep, using its remaining page and request slots."""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ultron.core.decision.unit import load_allowed_domains
from ultron.core.discovery.employer_links import is_document_link
from ultron.core.extractors.notice import EMPLOYER_DOCUMENT
from ultron.core.extractors.text import strict_challenge_html
from ultron.core.feeds.urls import SHORTENER_DOMAINS
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.infra.fs import atomic_write_text
from ultron.infra.host_gate import normalize_host
from ultron.infra.http_errors import RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import TOP_HOSTS_REPORTED, HttpClient, top_hosts
from ultron.infra.robots import RobotsCache
from ultron.stages import candidates, employer_notices, fetch, http_factory, title_options
from ultron.stages.candidates import MAX_EXTENSION_LINKS
from ultron.stages.filter import classify_postings
from ultron.stages.posting_copies import same_job_id_copies, same_job_url_copies
from ultron.storage import extension_recovery, run_publication, runs

_MAX_FILE_BYTES = 512_000
_MAX_PREVIEW_ROWS = 500
_FRESH_SECONDS = 3600
_FILTER_FILES = ("kept", "ambiguous", "discarded")
_RESULTS = ("candidates", "postings", "fetch_errors", "fetch_capped", *_FILTER_FILES)


def _fingerprint(run: dict, directory: Path, options: list[dict] | None = None) -> str:
    fields = ("run_id", "created_at", "profile_snapshot", "settings", "query_plan")
    digest = hashlib.sha256(json.dumps([run[k] for k in fields], sort_keys=True).encode())
    if options:
        digest.update(hashlib.sha256(json.dumps(options, sort_keys=True).encode()).digest())
    for stem in _RESULTS:
        path = directory / f"{stem}.jsonl"
        digest.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else bytes(32))
    return digest.hexdigest()


def allowance(run: dict, directory: Path, summary: dict, options: list[dict] | None = None) -> dict:
    """Reserve only unused slots of the first uninterrupted sweep, without renewing any HTTP limit."""
    if summary.get("stopped") or summary.get("capped") or summary.get("resumed"):
        return {}
    settings = run["settings"]
    # Count even candidates skipped without dispatch. This cannot free up slots from vendor failures.
    spent = summary["fetched"] + summary["failed"]
    # The summary retains the busiest hosts. Unreported hosts spent at most the last reported count.
    totals = {x["host"]: x["requests"] for x in summary["requests_by_domain"]}
    floor = min(totals.values()) if len(totals) >= TOP_HOSTS_REPORTED else 0
    return {
        "pages": min(MAX_EXTENSION_LINKS, settings["max_pages"] - spent),
        "requests": http_factory.stage_request_limit(settings) - summary["requests"],
        "per_host": settings["max_pages"] - floor,
        "prior_requests": {host: count - floor for host, count in totals.items()},
        "fingerprint": _fingerprint(run, directory, options),
        **({"options": options} if options else {}),
        "denied_hosts": summary.get("denied_hosts", []),
    }


def _seconds_left(run: dict) -> float:
    try:
        age = (datetime.now(UTC) - datetime.fromisoformat(run["created_at"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return 0
    return _FRESH_SECONDS - age if 0 <= age < _FRESH_SECONDS else 0


def capacity(run: dict, budget: dict) -> int:
    """Report the number of links a current, unfinished sweep can still admit."""
    if run.get("fetch_attempts") != 1 or not isinstance(budget, dict):
        return 0
    if not budget or "finalized_at" in run or run.get("pending_web_inputs") or runs.run_mode(run) != "sweep":
        return 0
    counts = [budget.get(k) for k in ("pages", "requests", "per_host")]
    if not _seconds_left(run) or any(not isinstance(value, int) or value <= 0 for value in counts):
        return 0
    return min(MAX_EXTENSION_LINKS, budget["pages"], budget["requests"])


def _read_links(source: Path, limit: int) -> list:
    if not source.is_file() or source.stat().st_size > _MAX_FILE_BYTES:
        raise ValueError("Expected a small JSONL file of individual openings")
    rows = runs.read_jsonl(source)
    if not 1 <= len(rows) <= limit:
        raise ValueError(f"Supply 1 to {limit} individual postings")
    return rows


def _classify(row: object, plan: set[str], index: int) -> CandidateUrl | str:
    if not isinstance(row, dict) or "employer_index" in row:
        return "rejected"
    url = str(row.get("url") or "").strip()
    if len(url) > 4096 or not url.lower().startswith("https://"):
        return "rejected"
    try:
        parsed = urlsplit(url)
        if parsed.port not in {None, 443} or normalize_host(parsed.hostname or "") in SHORTENER_DOMAINS:
            return "rejected"
        if reason := candidates.hit_drop_reason(url):
            return reason
    except ValueError:
        return "rejected"
    item = candidates.web_candidate(row, url, plan, index)
    if EMPLOYER_DOCUMENT in row:
        return employer_notices.nomination(row, item)
    if is_document_link(url):
        return "rejected"
    clean = item.model_copy(update={"source_url": item.normalized_url})
    if candidates.is_listing(item, posting_confirmed=False) or candidates.is_listing(clean, posting_confirmed=False):
        return "listings"
    item.query_bucket = "extension"
    return item


def _seen(postings: list[dict], prior: list[dict]) -> set[str]:
    seen = {candidates.candidate_identity(c) for c in prior}
    for row in postings:
        if url := row["job"].get("apply_url"):
            seen.add(canonical_job_identity(url).identity_key)
    return seen


@dataclass
class Batch:
    """Admitted openings and their individually checked outcomes in source order."""

    links: dict[str, CandidateUrl] = field(default_factory=dict)
    positions: dict[str, int] = field(default_factory=dict)
    rechecks: dict[str, CandidateUrl] = field(default_factory=dict)
    postings: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    role_reviews: set[str] = field(default_factory=set)

    def offer(self, item: CandidateUrl, position: int, seen: set[str], checkable: dict[str, CandidateUrl], *,
              review_role: bool = False) -> None:
        """Admit a new link once or restore the original metadata for a requested freshness check."""
        key = candidates.candidate_identity(item.model_dump())
        if key in seen and (item.source_type == EMPLOYER_DOCUMENT or (
                key in self.links and self.links[key].source_type == EMPLOYER_DOCUMENT)):
            self.counts["duplicates"] += 1
            return
        if (existing := checkable.get(key)) and item.normalized_url == existing.normalized_url:
            self.rechecks[key] = checkable.pop(key)
            item = existing.model_copy(update={"query_bucket": "extension"})
        elif key in seen:
            self.counts["duplicates"] += 1
            if not review_role or key in self.rechecks or key in self.role_reviews or key not in self.links:
                return
            # Equivalent URLs can be on different public hosts. Replace the entire row, including its host.
        seen.add(key)
        self.links[key] = item
        self.positions[key] = position
        if review_role and key not in self.rechecks:
            self.role_reviews.add(key)

    def ordered(self) -> list[str]:
        """Honor requests to refresh previous approvals before spending remaining requests on new links."""
        return sorted(self.links, key=lambda key: key not in self.rechecks)

    def selected(self) -> list[dict]:
        """Show input positions and hosts only. Search titles, queries and URL parameters stay local."""
        return [
            {"row": self.positions[key], "host": _host(self.links[key].normalized_url), "recheck": key in self.rechecks,
             **({"review_role": True} if key in self.role_reviews else {}),
             **({EMPLOYER_DOCUMENT: True} if self.links[key].source_type == EMPLOYER_DOCUMENT else {})}
            for key in self.ordered()
        ]


def _host(url: str) -> str:
    return normalize_host(urlsplit(url).hostname or "")


def _limit_batch(batch: Batch, postings: list[dict], room: int) -> None:
    room -= len(batch.rechecks)
    if room < 0:
        raise ValueError("Too many requested rechecks for this sweep's remaining capacity")
    # Match the filter's employer and slug rules using the URL alone, never an unverified company hint.
    rows = postings + [
        {"candidate": item.model_dump(), "identity_key": key, "job": {"apply_url": item.normalized_url}}
        for key, item in batch.links.items()
    ]
    copies = same_job_id_copies(rows)
    copies.update(same_job_url_copies(rows, skip=copies))
    for index, key in enumerate(list(batch.links), start=len(postings)):
        if key in batch.rechecks:
            continue
        if index in copies:
            batch.counts["duplicates"] += 1
        elif room:
            room -= 1
            continue
        else:
            batch.counts["capped"] += 1
        del batch.links[key]


def _keeps(directory: Path, postings: list[dict]) -> dict[str, CandidateUrl]:
    keys = {
        row["identity_key"] for row in runs.read_jsonl(directory / "evaluations.jsonl")
        if row["evaluation"].get("keep") and row["evaluation"].get("verdict") == "keep"
    }
    return {
        row["identity_key"]: CandidateUrl.model_validate(row["candidate"]) for row in postings
        if row["identity_key"] in keys and row["candidate"].get("source_type") == "web_search"
    }


def prepare(
    run: dict, directory: Path, source: Path, budget: dict, *, recheck_keeps: bool = False, preview: bool = False,
) -> Batch:
    """Deduplicate before applying the page limit. Do not propose boards or change any run files."""
    room = capacity(run, budget)
    if not room or budget.get("fingerprint") != _fingerprint(run, directory, budget.get("options")):
        raise ValueError("No current sweep capacity for an extension")
    prior = runs.read_jsonl(directory / "candidates.jsonl")
    postings = runs.read_jsonl(directory / "postings.jsonl")
    seen = _seen(postings, prior)
    checkable = _keeps(directory, postings) if recheck_keeps else {}
    plan = set(run["query_plan"])
    batch = Batch()
    denied = _previous_denials(directory, budget) if preview else set()
    rows = _read_links(source, _MAX_PREVIEW_ROWS if preview else MAX_EXTENSION_LINKS)
    if sum(isinstance(row, dict) and row.get(EMPLOYER_DOCUMENT) is True for row in rows) > employer_notices.MAX_DOCUMENTS:
        raise ValueError(f"At most {employer_notices.MAX_DOCUMENTS} employer documents in one extension")
    for position, row in enumerate(title_options.resolve(rows, budget), 1):
        item = _classify(row, plan, len(prior) + position)
        if isinstance(item, str):
            batch.counts[item] += 1
        elif _host(item.normalized_url) in denied:
            batch.counts["blocked"] += 1
        else:
            batch.offer(item, position, seen, checkable, review_role=row.get("review_role", False))
    _limit_batch(batch, postings, room)
    return batch


def _previous_denials(directory: Path, budget: dict) -> set[str]:
    return set(budget["denied_hosts"]) | {
        _host(error["url"])
        for error in runs.read_jsonl(directory / "fetch_errors.jsonl")
        if error.get("url") and (error.get("policy_unavailable") or error.get("status") in {403, 429}
                                 or error.get("error") in {"blocked", "host_blocked"})
    }


def _fetch_extra(item: CandidateUrl, client: HttpClient, allowed: list[str], pages, robots: RobotsCache, *,
                 review_role: bool):
    url = item.normalized_url
    try:
        if not robots.allows(client, url):
            return fetch.PostingFetch(error={"url": url, "error": "robots_restricted"})
        if item.source_type == EMPLOYER_DOCUMENT:
            return employer_notices.read_notice(item, client)
        # Vendor selectors may prefer the search hint even to structured data. Read nominations independently.
        return fetch.fetch_posting(item, client, allowed, successfactors_pages=pages, robots=robots, use_hints=not review_role)
    except VendorBlocked as exc:
        return fetch.PostingFetch(error={"url": url, "error": "vendor_blocked", "vendor": exc.vendor})
    except RequestBudgetExceeded as exc:
        return fetch.PostingFetch(error={"url": url, "error": f"{exc.scope}_budget_exhausted"})


def visit(run: dict, directory: Path, budget: dict, batch: Batch) -> dict:
    """Check individual new openings with the sweep's vendor spend, robots rules and host quarantine."""
    denied = _previous_denials(directory, budget)
    with http_factory.client_for_run(
        run, stage="fetch", strict=True, max_requests=budget["requests"], require_https=True,
        deadline=time.monotonic() + _seconds_left(run),
        max_requests_per_host=budget["per_host"], prior_requests_by_host=budget["prior_requests"],
        block_threshold=1, challenge_detector=strict_challenge_html, denied_domains=denied,
    ) as client:
        return _visit_links(batch, client, denied)


def _visit_links(batch: Batch, client: HttpClient, denied: set[str]) -> dict:
    allowed = load_allowed_domains()
    pages = fetch.successfactors_pages_for_inventory()
    robots = RobotsCache()
    for key in batch.ordered():
        item = batch.links[key]
        if _host(item.normalized_url) in denied:
            batch.errors.append({"url": item.normalized_url, "error": "host_blocked"})
            continue
        result = _fetch_extra(item, client, allowed, pages, robots, review_role=key in batch.role_reviews)
        if result.job is not None:
            original = batch.rechecks.get(key, item)
            row = fetch.posting_row(original, result.job, key, ats_fingerprint=result.ats_fingerprint)
            employer = key not in batch.rechecks and title_options.confirms_employer(item, result.job)
            if employer:
                row["confirmed_extension"] = True
            if key in batch.role_reviews and title_options.confirms_role_title(item, result.job, employer=employer):
                row["role_review"] = True
            batch.postings.append(row)
        elif result.error:
            batch.errors.append(result.error)
    return {
        "requests": client.requests_made, "requests_by_domain": top_hosts(client.requests_by_host()),
        "requests_by_vendor": client.requests_by_vendor(), "vendors_blocked": client.vendors_blocked(),
    }


def _reviews(entries: list[dict]) -> dict[str, dict]:
    indexed = {}
    for entry in entries:
        if recall := entry.get("semantic_rescue"):
            # The batch-dependent IDF score orders the queue. A new job can change it without
            # changing the title, matched terms, body, eligibility, or any evidence shown for this job.
            evidence = {k: v for k, v in recall.items() if k != "score"}
            entry = {**entry, "semantic_rescue": evidence}
        indexed[entry["identity_key"]] = entry
    return indexed


def _combine(run: dict, directory: Path, batch: Batch) -> tuple[dict, dict]:
    def load(stem: str) -> list:
        return runs.read_jsonl(directory / f"{stem}.jsonl")

    refreshed = {row["identity_key"]: row for row in batch.postings}
    # Keep the original order of reviewed openings. Drop the old evidence even when a recheck failed.
    postings = [
        refreshed.get(row["identity_key"], row) for row in load("postings")
        if row["identity_key"] not in batch.rechecks or row["identity_key"] in refreshed
    ]
    postings.extend(row for key, row in refreshed.items() if key not in batch.rechecks)
    kept, ambiguous, discarded, _ = classify_postings(
        postings, run["profile_snapshot"], run["settings"]["llm_ambiguity_threshold"],
    )
    # A new employer copy can replace a feed entry, change its merged cities or displace a rescue.
    # A reused verdict must still describe the very same evidence and queue entry.
    before = _reviews(load("kept") + load("ambiguous"))
    after = _reviews(kept + ambiguous)
    unchanged = {key for key, entry in after.items() if before.get(key) == entry}
    changed = (before.keys() & after.keys()) - unchanged
    if changed:
        # A verdict prepared before the extension must never approve different evidence by key alone.
        run["changed_reviews"] = {
            key: hashlib.sha256(json.dumps(after[key], sort_keys=True).encode()).hexdigest()[:16]
            for key in sorted(changed)
        }
    previous = load("evaluations")
    retained = [row for row in previous if row["identity_key"] in unchanged]
    records = {
        # The posting already retains its original link. A subsequent fetch must never request a PDF as HTML.
        "candidates": load("candidates") + [
            item for key, item in batch.links.items()
            if key not in batch.rechecks and item.source_type != EMPLOYER_DOCUMENT
        ],
        "postings": postings, "fetch_errors": load("fetch_errors") + batch.errors,
        "kept": kept, "ambiguous": ambiguous, "discarded": discarded, "evaluations": retained,
    }
    return records, {
        "evaluations_retained": len(retained), "evaluations_cleared": len(previous) - len(retained),
        "new_for_review": len(after.keys() - before.keys()), "changed_for_review": len(changed),
        "unrechecked_keeps": sum(row["identity_key"] not in batch.rechecks and row["evaluation"].get("keep") is True
                                  for row in retained),
    }


def publish(run: dict, directory: Path, batch: Batch, update_inputs: Callable[[], None]) -> dict:
    """Publish the combined evidence and queue together and roll back if updating sweep inputs fails."""
    records, summary = _combine(run, directory, batch)
    with TemporaryDirectory(prefix=".extend-", dir=directory) as work:
        staged = Path(work) / "staged"
        staged.mkdir()
        extension_recovery.stage_marker(directory, staged, run)
        for stem, rows in records.items():
            runs.write_jsonl(staged / f"{stem}.jsonl", rows)
        with run_publication.publish_files(staged, directory, extension_recovery.FILES):
            update_inputs()
            if not records["evaluations"]:
                run["stages_done"] = [s for s in run["stages_done"] if s != "evaluate"]
            atomic_write_text(directory / "run.json", json.dumps(run, ensure_ascii=False, indent=2))
    return summary
