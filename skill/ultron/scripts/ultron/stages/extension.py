"""One opt-in batch of new posting links after a Full sweep, using its remaining page and request slots."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from ultron.core.decision.unit import load_allowed_domains
from ultron.core.discovery.url_filter import domain_of
from ultron.core.extractors.text import strict_challenge_html
from ultron.core.feeds.urls import SHORTENER_DOMAINS
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import CandidateUrl
from ultron.infra.fs import atomic_write_text
from ultron.infra.http_errors import RequestBudgetExceeded, VendorBlocked
from ultron.infra.net import HttpClient, top_hosts
from ultron.infra.robots import RobotsCache
from ultron.stages import candidates, fetch, http_factory
from ultron.stages.filter import classify_postings
from ultron.storage import run_publication, runs

MAX_LINKS = 40
_MAX_FILE_BYTES = 512_000
_FRESH_SECONDS = 3600
_FILTER_FILES = ("kept", "ambiguous", "discarded")
_RESULTS = ("candidates", "postings", "fetch_errors", "fetch_capped", *_FILTER_FILES)


def _fingerprint(run: dict, directory: Path) -> str:
    fields = ("run_id", "created_at", "profile_snapshot", "settings", "query_plan")
    digest = hashlib.sha256(json.dumps([run[k] for k in fields], sort_keys=True).encode())
    for stem in _RESULTS:
        path = directory / f"{stem}.jsonl"
        digest.update(hashlib.sha256(path.read_bytes()).digest() if path.is_file() else bytes(32))
    return digest.hexdigest()


def allowance(run: dict, directory: Path, summary: dict) -> dict:
    """Reserve only unused slots of the first uninterrupted sweep, without renewing any HTTP limit."""
    if summary.get("stopped") or summary.get("capped") or summary.get("resumed"):
        return {}
    settings = run["settings"]
    # Count even candidates skipped without dispatch. This cannot free up slots from vendor failures.
    spent = summary["fetched"] + summary["failed"]
    # Applying the busiest host's spend to every host is conservative even for extra API calls.
    peak = max((x["requests"] for x in summary["requests_by_domain"]), default=0)
    return {
        "pages": min(MAX_LINKS, settings["max_pages"] - spent),
        "requests": http_factory.stage_request_limit(settings) - summary["requests"],
        "per_host": settings["max_pages"] - peak,
        "fingerprint": _fingerprint(run, directory),
    }


def capacity(run: dict, budget: dict) -> int:
    """Report the number of links a current, unfinished sweep can still admit."""
    if not budget or "finalized_at" in run or run.get("pending_web_inputs") or runs.run_mode(run) != "sweep":
        return 0
    age = (datetime.now(UTC) - datetime.fromisoformat(run["created_at"])).total_seconds()
    if not 0 <= age < _FRESH_SECONDS or budget.get("per_host", 0) <= 0:
        return 0
    return max(0, min(MAX_LINKS, budget.get("pages", 0), budget.get("requests", 0)))


def _read_links(source: Path) -> list:
    if not source.is_file() or source.stat().st_size > _MAX_FILE_BYTES:
        raise ValueError("Expected a small JSONL file of individual openings")
    rows = runs.read_jsonl(source)
    if not 1 <= len(rows) <= MAX_LINKS:
        raise ValueError(f"Supply 1 to {MAX_LINKS} individual postings")
    return rows


def _classify(row: object, plan: set[str], index: int) -> CandidateUrl | str:
    if not isinstance(row, dict) or "employer_index" in row:
        return "rejected"
    url = str(row.get("url") or "").strip()
    if len(url) > 4096 or not url.lower().startswith("https://"):
        return "rejected"
    if reason := candidates.hit_drop_reason(url):
        return reason
    parsed = urlsplit(url)
    if parsed.port not in {None, 443} or parsed.hostname in SHORTENER_DOMAINS:
        return "rejected"
    item = candidates.web_candidate(row, url, plan, index)
    if candidates.is_listing(item, posting_confirmed=False):
        return "listings"
    item.query_bucket = "extension"
    return item


def _seen(directory: Path, prior: list[dict]) -> set[str]:
    seen = {candidates.candidate_identity(c) for c in prior}
    for row in runs.read_jsonl(directory / "postings.jsonl"):
        if url := row["job"].get("apply_url"):
            seen.add(canonical_job_identity(url).identity_key)
    return seen


@dataclass
class Batch:
    """Admitted openings and their individually checked outcomes in source order."""

    links: dict[str, CandidateUrl] = field(default_factory=dict)
    postings: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)


def prepare(run: dict, directory: Path, source: Path, budget: dict) -> Batch:
    """Deduplicate before applying the page limit. Do not propose boards or change any run files."""
    room = capacity(run, budget)
    if not room or budget["fingerprint"] != _fingerprint(run, directory):
        raise ValueError("No current sweep capacity for an extension")
    prior = runs.read_jsonl(directory / "candidates.jsonl")
    seen = _seen(directory, prior)
    plan = set(run["query_plan"])
    batch = Batch()
    for row in _read_links(source):
        item = _classify(row, plan, len(prior) + len(batch.links) + 1)
        if isinstance(item, str):
            batch.counts[item] += 1
            continue
        key = candidates.candidate_identity(item.model_dump())
        if key in seen:
            batch.counts["duplicates"] += 1
        elif len(batch.links) >= room:
            batch.counts["capped"] += 1
        else:
            batch.links[key] = item
        seen.add(key)
    return batch


def _previous_denials(directory: Path) -> set[str]:
    return {
        domain_of(error["url"])
        for error in runs.read_jsonl(directory / "fetch_errors.jsonl")
        if error.get("url") and (error.get("status") in {403, 429} or error.get("error") in {"blocked", "host_blocked"})
    }


def _fetch_extra(item: CandidateUrl, client: HttpClient, allowed: list[str], pages, robots: RobotsCache):
    url = item.normalized_url
    try:
        if not robots.allows(client, url):
            return fetch.PostingFetch(error={"url": url, "error": "robots_restricted"})
        return fetch.fetch_posting(item, client, allowed, successfactors_pages=pages, robots=robots)
    except VendorBlocked as exc:
        return fetch.PostingFetch(error={"url": url, "error": "vendor_blocked", "vendor": exc.vendor})
    except RequestBudgetExceeded as exc:
        return fetch.PostingFetch(error={"url": url, "error": f"{exc.scope}_budget_exhausted"})


def visit(run: dict, directory: Path, budget: dict, batch: Batch) -> dict:
    """Check individual new openings with the sweep's vendor spend, robots rules and host quarantine."""
    client = http_factory.client_for_run(
        run, stage="fetch", strict=True, max_requests=budget["requests"], require_https=True,
        max_requests_per_host=budget["per_host"], block_threshold=1, challenge_detector=strict_challenge_html,
    )
    allowed = load_allowed_domains()
    pages = fetch.successfactors_pages_for_inventory()
    robots = RobotsCache()
    denied = _previous_denials(directory)
    for key, item in batch.links.items():
        if item.domain in denied:
            batch.errors.append({"url": item.normalized_url, "error": "host_blocked"})
            continue
        result = _fetch_extra(item, client, allowed, pages, robots)
        if result.job is not None:
            batch.postings.append(fetch.posting_row(item, result.job, key, ats_fingerprint=result.ats_fingerprint))
        elif result.error:
            batch.errors.append(result.error)
    return {
        "requests": client.requests_made, "requests_by_domain": top_hosts(client.requests_by_host()),
        "requests_by_vendor": client.requests_by_vendor(), "vendors_blocked": client.vendors_blocked(),
    }


def _reviews(entries: list[dict]) -> dict[str, dict]:
    return {entry["identity_key"]: entry for entry in entries}


def _combine(run: dict, directory: Path, batch: Batch) -> tuple[dict, dict]:
    def load(stem: str) -> list:
        return runs.read_jsonl(directory / f"{stem}.jsonl")

    postings = load("postings") + batch.postings
    kept, ambiguous, discarded, _ = classify_postings(
        postings, run["profile_snapshot"], run["settings"]["llm_ambiguity_threshold"],
    )
    # A new employer copy can replace a feed entry, change its merged cities or displace a rescue.
    # A reused verdict must still describe the very same evidence and queue entry.
    before = _reviews(load("kept") + load("ambiguous"))
    after = _reviews(kept + ambiguous)
    unchanged = {key for key, entry in after.items() if before.get(key) == entry}
    previous = load("evaluations")
    retained = [row for row in previous if row["identity_key"] in unchanged]
    records = {
        "candidates": [*load("candidates"), *batch.links.values()],
        "postings": postings, "fetch_errors": load("fetch_errors") + batch.errors,
        "kept": kept, "ambiguous": ambiguous, "discarded": discarded, "evaluations": retained,
    }
    return records, {
        "evaluations_retained": len(retained), "evaluations_cleared": len(previous) - len(retained),
        "new_for_review": len(after.keys() - before.keys()),
    }


def publish(run: dict, directory: Path, batch: Batch, update_inputs: Callable[[], None]) -> dict:
    """Publish the combined evidence and queue together and roll back if updating sweep inputs fails."""
    records, summary = _combine(run, directory, batch)
    with TemporaryDirectory(prefix=".extend-", dir=directory) as work:
        staged = Path(work) / "staged"
        staged.mkdir()
        # If interrupted between replacements, never allow finalization of half-written results.
        interrupted = [s for s in run["stages_done"] if s not in {"fetch", "filter", "evaluate"}]
        atomic_write_text(staged / "run.json", json.dumps({**run, "stages_done": interrupted}))
        for stem, rows in records.items():
            runs.write_jsonl(staged / f"{stem}.jsonl", rows)
        names = ("run.json", *(stem + ".jsonl" for stem in records))
        with run_publication.publish_files(staged, directory, names):
            update_inputs()
            if not records["evaluations"]:
                run["stages_done"] = [s for s in run["stages_done"] if s != "evaluate"]
            atomic_write_text(directory / "run.json", json.dumps(run, ensure_ascii=False, indent=2))
    return summary
