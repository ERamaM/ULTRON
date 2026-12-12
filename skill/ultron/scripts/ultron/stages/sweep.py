"""``ultron run sweep``: every deterministic stage of a Full sweep in one process, up to the evaluation queue.

The agent creates the run, verifies its own company proposals and adds its web-search hits with ``candidates add``;
the sweep then runs, in order, ``discover feeds``, verification of the employers of the agent's aggregator hits and
of the companies the feeds named, ``discover ats``
(which verifies the boards of the agent's search hits), ``fetch`` and ``filter``, and reports the evaluation queue.

It can run again on the same run. A stage already done is skipped unless its input changed since the sweep last ran
it: ``discover ats`` when web-search hits, feed postings, search proposals, the profile's seed inventory, the board
catalog's offer or the board leads still to verify changed (a later ``discover feeds`` adds both of the first),
``fetch`` when the candidates changed, and the employer verification only for aggregator employers it has not tried
in this run. A stage that runs again does exactly what its own command does (a fetch cut short resumes; a new fetch replaces the
postings and clears the evaluations, so add every hit before evaluating). The inputs each stage last saw are kept in
``SWEEP_STATE_FILE``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from functools import partial
from pathlib import Path

from ultron import seeds
from ultron.infra.fs import atomic_write_text
from ultron.seeds import rounds as seed_rounds
from ultron.stages import extension, title_options
from ultron.stages.board_catalog import load_catalog_offer
from ultron.stages.candidates import primary_candidates
from ultron.stages.demand_snapshot import (
    DEMAND_BOARDS_FILE,
    legacy_report_demand_snapshot,
    recover_legacy_feed_demand,
    save_demand_boards,
)
from ultron.stages.discover import discover_ats, profile_seed_scope, related_profile_slugs
from ultron.stages.evaluate import pending_batch
from ultron.stages.expansion import aggregator_lead_rows, as_aggregator_lead, feed_hint_window, pending_board_leads
from ultron.stages.feeds import PROPOSALS_FILE, discover_feeds
from ultron.stages.fetch import fetch
from ultron.stages.filter import filter_run
from ultron.stages.http_factory import HOST_BLOCK_THRESHOLD, VERIFY_VENDOR_SHARE, client_for_run
from ultron.storage import runs
from ultron.storage.extension_recovery import SWEEP_STATE_FILE

_SKIPPED = {"skipped": "already_done"}
_FEED_COMPANIES = "feed_companies"
_AGGREGATOR_TRIED = "aggregator_employers_tried"  # case-folded names, in the sweep fingerprint
_LOCATOR_FIELDS = ("domain", "ats", "board", "careers_url", "source_url")


class SweepRunning(RuntimeError):
    """Another command holds the sweep inputs for the same run."""


def verify_feed_companies(run_id: str, *, aggregator_rows: list[dict] | None = None, feeds: bool = True) -> dict:
    """Verify the employers of the run's aggregator hits (``aggregator_rows``), then company names found by feeds
    (``new_companies_per_run`` of them, role-family hints first, when ``feeds``), and store the boards found.

    Like ``seeds verify``, feed names with no domain or board are verified only when a role-family posting named them.
    Aggregator employers came from the profile's own web searches, so they need no such posting; a feed name that is
    also one of them is verified once, as the aggregator lead with the feed row's domain and URLs.
    """
    return verify_employer_leads(run_id, aggregator_rows=aggregator_rows, feeds=feeds)[0]


def verify_employer_leads(run_id: str, *, aggregator_rows: list[dict] | None = None,
                          feeds: bool = True) -> tuple[dict, list[str]]:
    """``verify_feed_companies`` plus the names of the aggregator leads whose verification started.

    Leads left unstarted because the run's request budget ran out are not in the list, so a later sweep tries them.
    """
    run = runs.load_run(run_id)
    settings = run["settings"]
    feed_rows = runs.read_jsonl(runs.run_dir(run_id) / PROPOSALS_FILE)
    leads = _with_feed_locators(aggregator_rows or [], feed_rows)
    rows, skipped = ([], 0)
    if feeds:
        rows, skipped = feed_hint_window(feed_rows, run.get("profile_snapshot"), settings["new_companies_per_run"])
        names = {row["company"].casefold() for row in leads}
        rows = [row for row in rows if not isinstance(row, dict) or _row_name(row) not in names]
    out = {"tried": 0, "verified": 0, "skipped_no_demand": skipped, "aggregator_leads": len(leads)}
    if not rows and not leads:
        return out, []
    # Like ``seeds verify``: probing tries many slugs on few ATS hosts, so only the global budget bounds it.
    client = client_for_run(
        run, max_requests_per_host=settings["max_pages"], block_threshold=HOST_BLOCK_THRESHOLD,
        vendor_share=VERIFY_VENDOR_SHARE, stage="feed_companies",
    )
    # Proposals left unstarted once the request budget ran out come back as None: not tried.
    outcomes = seeds.verify_proposals(
        [seeds.proposal_from_row(row) for row in [*leads, *rows]], client=client, timeout=settings["ats_api_timeout"],
    )
    labels = [as_aggregator_lead] * len(leads) + [seeds.as_feed_company] * len(rows)
    results = [(label, r) for label, r in zip(labels, outcomes, strict=True) if r is not None]
    started = [row["company"] for row, r in zip(leads, outcomes[:len(leads)], strict=True) if r is not None]
    return {**out, **_store_verified(run, results)}, started


def _row_name(row: dict) -> str:
    return str(row.get("company") or "").strip().casefold()


def _with_feed_locators(leads: list[dict], feed_rows: list) -> list[dict]:
    """``leads`` with the domain and URLs of the feed proposal naming the same employer (case ignored), where the
    lead has none, so the lead verifies like the feed name would (domain slugs, careers page)."""
    locators: dict[str, dict] = {}
    for row in feed_rows:
        if isinstance(row, dict):
            found = {k: str(row.get(k) or "").strip() for k in _LOCATOR_FIELDS if str(row.get(k) or "").strip()}
            if found:
                locators.setdefault(_row_name(row), found)
    return [{**locators.get(_row_name(lead), {}), **{k: v for k, v in lead.items() if v}} for lead in leads]


def _store_verified(run: dict, results: list[tuple[Callable, seeds.VerifyResult]]) -> dict:
    """Store the boards ``results`` found, each verified one labelled by its own function, and count them."""
    verified = []
    unconfirmed_seeds = []
    for label, result in results:
        if result.status == "verified" and result.seed:
            verified.append(label(result))
        elif (unconfirmed := seeds.stored_seed(result)) is not None:
            unconfirmed_seeds.append(unconfirmed)  # tagged guessed board, low priority (seed_yield decides)
    added = 0
    if verified or unconfirmed_seeds:
        try:
            added = seeds.add_seeds([*verified, *unconfirmed_seeds], profile_slug=run["profile_slug"],
                                    country_scope=profile_seed_scope(run.get("profile_snapshot")))
        except seeds.SeedFileError:
            added = 0
    return {"tried": len(results), "verified": len(verified), "unconfirmed": len(unconfirmed_seeds),
            "seeds_added": added}


def _digest(*parts: bytes) -> str:
    hasher = hashlib.sha256()
    for part in parts:
        hasher.update(len(part).to_bytes(8, "big"))
        hasher.update(part)
    return hasher.hexdigest()


def _read_bytes(path: Path) -> bytes:
    return path.read_bytes() if path.is_file() else b""


def _inventory_input(run_id: str) -> bytes:
    """What ``discover ats`` selects boards by: the board catalog's offer to the profile and the fields of the
    inventory rows it ranks (the profile's, its related profiles' and the offered boards'), in inventory order."""
    run = runs.load_run(run_id)
    slug = run["profile_slug"]
    profile = run.get("profile_snapshot") or {}
    # Read-only: counting more catalog boards here would change the digest on every call.
    offer = load_catalog_offer(slug, profile, count_missing=False)
    rows = seeds.inventory_rows(slug, related_profile_slugs(slug, profile), extra=offer.keys)
    return "\n".join([
        json.dumps([sorted(offer.family), sorted(offer.broad), sorted(offer.misses), sorted(offer.unnamed)]),
        *(json.dumps([row.seed_id, row.priority, row.tags, row.sectors, row.country_scope, row.source_type,
                      row.profiles]) for row in rows),
    ]).encode()


def _leads_input(run_id: str) -> bytes:
    """The board leads from earlier runs that ``discover ats`` would verify next, in verification order."""
    run = runs.load_run(run_id)
    proposals = runs.read_jsonl(runs.run_dir(run_id) / seeds.SEARCH_PROPOSALS_FILE)
    return "\n".join(lead.key for lead in pending_board_leads(run["profile_slug"], proposals)).encode()


def _discover_input(run_id: str) -> tuple[str, bool]:
    """What ``discover ats`` reads besides its own ATS rows: search proposals, the agent's and the feeds' candidates
    (demand boards, first-party proposals), the profile's seed inventory with the board catalog's offer, and the
    board leads still to verify.

    The sweep records it after the stage ran, so feed rows the stage replaced with ATS rows and boards it stored
    itself are part of the recorded input: an unchanged re-run matches it. The second value is true when
    retained legacy feed evidence requires discovery before the sweep can record its current input.
    """
    out_dir = runs.run_dir(run_id)
    candidates = primary_candidates(runs.read_jsonl(out_dir / "candidates.jsonl"))
    upstream_rows = [json.dumps(row, sort_keys=True) for row in candidates if row.get("source_type") != "ats_api"]
    parts = (_read_bytes(out_dir / seeds.SEARCH_PROPOSALS_FILE), "\n".join(upstream_rows).encode(),
             _inventory_input(run_id), _leads_input(run_id))
    if legacy_demand := recover_legacy_feed_demand(out_dir, runs.load_run(run_id), candidates):
        return _digest(*parts, json.dumps(sorted(legacy_demand)).encode()), True
    return _digest(*parts), False


def _fetch_input(run_id: str) -> tuple[str, bool]:
    return _digest(_read_bytes(runs.run_dir(run_id) / "candidates.jsonl")), False


class _Sweep:
    """One sweep of a run: the stages done, the inputs each stage last saw, and the stage outputs."""

    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.out_dir = runs.run_dir(run_id)
        path = self.out_dir / SWEEP_STATE_FILE
        loaded = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.state: dict = loaded if isinstance(loaded, dict) else {}
        self.stages: dict[str, dict] = {}

    def _done(self, stage: str) -> bool:
        return stage in runs.load_run(self.run_id)["stages_done"]

    def _save(self) -> None:
        atomic_write_text(self.out_dir / SWEEP_STATE_FILE, json.dumps(self.state, indent=2, sort_keys=True))

    def _current(self, stage: str, observed: tuple[str, bool]) -> bool:
        """Whether a completed stage saw the current input or can adopt it after a standalone command."""
        digest, needs_recovery = observed
        if needs_recovery or not self._done(stage):
            return False
        if stage not in self.state and stage in runs.load_run(self.run_id).get("pending_web_inputs", []):
            return False
        recorded = self.state.setdefault(stage, digest)
        return recorded == digest

    def step(self, key: str, stage: str, func: Callable[[str], dict],
             read_input: Callable[[str], tuple[str, bool]] | None = None) -> None:
        """Run ``func`` when a stage is due and record its input after the stage has finished writing."""
        observed = read_input(self.run_id) if read_input is not None else None
        current = self._current(stage, observed) if observed is not None else self._done(stage)
        if current:
            self.stages[key] = dict(_SKIPPED)
            self._save()
            return
        if observed is not None:
            digest, needs_recovery = observed
            if needs_recovery:
                # The demand file may be saved before discovery finishes. Keep the pending digest so a
                # later sweep still runs discovery if the process stops after that file is written.
                self.state[stage] = digest
                # A completed standalone fetch can lack a digest. Capture its current candidates before
                # recovery changes them so new candidates are fetched and an unchanged queue keeps its work.
                if "fetch" not in self.state:
                    self.state["fetch"], _ = _fetch_input(self.run_id)
                self._save()
        self.stages[key] = func(self.run_id)
        if read_input is not None:
            self.state[stage], _ = read_input(self.run_id)
        self._save()

    def feed_companies(self) -> None:
        """Verify the feeds' company names once per run (the agent's own ``seeds verify`` calls do not count) and the
        aggregator employers not tried yet, so a re-run with no new aggregator hit sends no request."""
        tried = [str(name) for name in self.state.get(_AGGREGATOR_TRIED) or []]
        leads = aggregator_lead_rows(runs.load_run(self.run_id)["profile_slug"], self.out_dir, tried)
        feeds_due = _FEED_COMPANIES not in self.state
        if not feeds_due and not leads:
            self.stages[_FEED_COMPANIES] = dict(_SKIPPED)
            return
        out, started = verify_employer_leads(self.run_id, aggregator_rows=leads, feeds=feeds_due)
        self.stages[_FEED_COMPANIES] = out
        self.state[_FEED_COMPANIES] = True
        # Only leads whose verification started count as tried: the rest wait for a sweep with request budget left.
        self.state[_AGGREGATOR_TRIED] = sorted({*tried, *(name.casefold() for name in started)})
        self._save()

    def discover(self, options: list[dict] | None = None) -> None:
        """Run discovery when due, or restore recorded demand without querying boards already swept."""
        operation = discover_ats if options is None else partial(discover_ats, options=options)
        self.step("discover", "discover_ats", operation, _discover_input)
        if "skipped" not in self.stages["discover"] or (self.out_dir / DEMAND_BOARDS_FILE).exists():
            return
        run = runs.load_run(self.run_id)
        candidates = primary_candidates(runs.read_jsonl(self.out_dir / "candidates.jsonl"))
        if boards := legacy_report_demand_snapshot(self.out_dir, run, candidates):
            save_demand_boards(self.out_dir, boards)

    def fetch(self) -> None:
        """Fetch when the candidates changed; report the evaluations a new fetch clears."""
        evaluations = len(runs.read_jsonl(self.out_dir / "evaluations.jsonl"))
        self.step("fetch", "fetch", fetch, _fetch_input)
        if evaluations and "skipped" not in self.stages["fetch"]:
            self.stages["fetch"]["evaluations_cleared"] = evaluations

    def save_extension(self, first_fetch: bool, options: list[dict] | None = None) -> None:
        """Attach headroom only to the initial complete pass. Later sweeps cannot replenish it."""
        fetched = self.stages["fetch"]
        if "skipped" not in fetched:
            run = runs.load_run(self.run_id)
            budget = extension.allowance(run, self.out_dir, fetched, options) if first_fetch else {}
            if budget and (leads := self.stages["discover"].get("employer_documents")):
                budget["employer_documents"] = leads
            self.state["extension"] = budget
            self._save()

    def _record_extension(self) -> None:
        # Discovery already ran. These are individual hits only, with no board or directory proposals.
        self.state["discover_ats"], _ = _discover_input(self.run_id)
        self.state["fetch"], _ = _fetch_input(self.run_id)
        self._save()

    def extend(self, source: Path, *, recheck_keeps: bool, preview: bool) -> dict:
        """Reserve the run's single extension before visiting any new or repeated links."""
        run = runs.load_run(self.run_id)
        runs.require_stage(self.run_id, "extend")
        budget = self.state.get("extension") or {}
        if _discover_input(self.run_id) != (self.state.get("discover_ats"), False):
            raise ValueError("Sweep inputs changed since discovery")
        batch = extension.prepare(run, self.out_dir, source, budget, recheck_keeps=recheck_keeps, preview=preview)
        result = {k: batch.counts[k] for k in ("duplicates", "rejected", "blocked", "aggregator", "listings", "capped")}
        if preview:
            return {**result, "selected": batch.selected(), "requests": 0}
        result.update(added=len(batch.links) - len(batch.rechecks), rechecked=len(batch.rechecks), requests=0)
        if batch.links:
            # Claim before the first request. A failed operation can never reset its request allowance.
            self.state["extension"] = {}
            self._save()
            result.update(extension.visit(run, self.out_dir, budget, batch))
            result.update(extension.publish(run, self.out_dir, batch, self._record_extension))
        return {**result, "fetched": len(batch.postings), "failed": len(batch.errors)}


def run_deterministic_stages(run_id: str, *, suggest_titles: bool = False) -> dict[str, dict]:
    """Feeds, feed-company verification, seed coverage, ``discover ats``, ``fetch`` and ``filter`` for ``run_id``.

    Each stage's output is keyed by stage; a stage that did not need to run is ``{"skipped": "already_done"}``.
    """
    with runs.lock_candidate_inputs(run_id):
        sweep = _Sweep(run_id)
        first_fetch = not sweep._done("fetch") and "fetch" not in sweep.state
        sweep.step("discover_feeds", "discover_feeds", discover_feeds)
        sweep.feed_companies()
        # The agent's seed rounds come before the sweep: report the gap left instead of running thin silently.
        sweep.stages["seed_coverage"] = seed_rounds.coverage(runs.load_run(run_id))
        options = [] if suggest_titles and first_fetch else None
        sweep.discover(options)
        sweep.fetch()
        sweep.step("filter", "filter", filter_run)
        sweep.save_extension(first_fetch, options)
        return sweep.stages


def sweep_run(run_id: str, *, suggest_titles: bool = False) -> dict:
    """Run every deterministic stage of ``run_id`` that is due, then report the evaluation queue.

    Raises ``SweepRunning`` when another command holds the run's candidate inputs.
    """
    try:
        stages = run_deterministic_stages(run_id, suggest_titles=True) if suggest_titles else run_deterministic_stages(run_id)
    except runs.RunInputBusy as exc:
        raise SweepRunning(str(exc)) from exc
    return {
        **_next_steps(run_id, suggest_titles=suggest_titles),
        "stages": stages,
        "ran": [key for key, out in stages.items() if "skipped" not in out and key != "seed_coverage"],
    }


def extend_run(run_id: str, source: Path, *, recheck_keeps: bool = False, preview: bool = False) -> dict:
    """Visit one extra batch of direct job links before finalizing, without repeating the sweep."""
    try:
        with runs.lock_candidate_inputs(run_id):
            outcome = _Sweep(run_id).extend(source, recheck_keeps=recheck_keeps, preview=preview)
            return {**_next_steps(run_id), **outcome}
    except runs.RunInputBusy as exc:
        raise SweepRunning(str(exc)) from exc


def _next_steps(run_id: str, *, suggest_titles: bool = False) -> dict:
    run = runs.load_run(run_id)
    budget = _Sweep(run_id).state.get("extension") or {}
    capacity = extension.capacity(run, budget)
    pending = pending_batch(run_id, limit=0)["pending"]
    return {
        "run_id": run_id,
        "extension_capacity": capacity,
        **({"employer_documents": leads} if capacity and (leads := budget.get("employer_documents")) else {}),
        **({"title_options": title_options.visible(budget) if capacity else []} if suggest_titles else {}),
        "evaluation_queue": {"pending": pending},
        "next": "evaluate pending" if pending else "finalize",
    }
