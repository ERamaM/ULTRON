"""Build the run-scoped ``HttpClient`` (shared by every network stage)."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ultron.core import presets
from ultron.core.ats.registry import PROXY_ATS_HOSTS
from ultron.core.ats.vendors import match_vendor_by_domain
from ultron.infra.host_quarantine import HostQuarantine
from ultron.infra.net import HttpClient
from ultron.infra.vendor_budget import VendorBudget
from ultron.seeds.inventory import successfactors_inventory_hosts
from ultron.stages.request_limits import charge_api_request
from ultron.storage import runs

# Consecutive 403/429 answers after which a stage stops calling that host for the rest of its run.
HOST_BLOCK_THRESHOLD = 3

# Vendor level: every host of one ATS vendor (``acme.wd5.myworkdayjobs.com``, ``boards-api.greenhouse.io``) shares
# one request cap per run (preset ``max_requests_per_vendor``), one breaker and one minimum spacing. Two strikes
# (each 429, or 403 answers with no 2xx between them) block the vendor for the rest of the run, in every stage.
VENDOR_BLOCK_THRESHOLD = 2
VENDOR_MIN_INTERVAL = 0.5
# Workday serves every customer from its own tenant host but rate-limits them together (session 3). HireHive does
# too, and more tightly: ten tenant boards 0.5 s apart were followed by HTTP 429 (session 5). Occupop starts as
# conservatively as HireHive, and CandidateManager's robots.txt asks for a 10 s crawl delay.
# Workable rate-limited every sweep of campaign E13-E16 at 0.5 s spacing, used up its three pauses and stayed
# blocked for the rest of the run (6 of 11 valid jobs missed in E15).
VENDOR_MIN_INTERVALS = {"workday": 1.0, "workable": 2.0, "hirehive": 3.0, "occupop": 3.0, "candidatemanager": 10.0}
# Vendors whose rate limit lifts by itself: their breaker pauses them for this many seconds instead of blocking
# them for the rest of the run. Workable answers HTTP 429 (``Retry-After: 0``) to every request once about five
# guessed accounts answer 404 within seconds, and serves again 30-120 s after the last request (measured
# 2026-12-05). Its two strikes used to cost every Workable board of a sweep. Workday answers 429 to several
# tenants at once now and then and serves again after a short pause (seen in live sweeps); its two strikes cost a
# materials sweep 37 verified Workday boards and 32 unchecked proposals. Workable's pause covers its 120 s worst case.
# A vendor that rate-limits again after a pause is paused twice as long each time, never blocked for the run.
# Personio is paused too, as a precaution (its rate limit was not measured): in the six runs of A/B session ab-fin2
# the strikes that blocked it all came from the vendor company's own careers site (see ``VENDOR_BOARD_HOSTS``).
VENDOR_COOLDOWNS = {"workable": 130.0, "workday": 60.0, "personio": 120.0}
# Vendors whose domains also serve the vendor company's own website: only these job-board hosts (and their
# subdomains) count for the vendor. ``personio.com/careers/...`` is the company Personio hiring, behind its own
# rate limit: its 429 answers (a request and its retry) blocked every Personio board in fetch in all six runs of
# A/B session ab-fin2.
VENDOR_BOARD_HOSTS = {"personio": ("jobs.personio.de", "jobs.personio.com")}
# Ceiling on the run's total per vendor for the stages before fetch: verification (``seeds verify`` rounds, feed
# companies, search proposals) and discover stop once the run has spent half the vendor cap, so fetch (posting pages
# and enrichment calls) always keeps at least half. Fetch and ``diagnose`` may use the whole cap.
# Discover counts its half from what verification already spent, so guessed slugs (a missed Jobvite slug costs two
# requests) cannot use up the part meant for verified boards: in campaign C22 verification spent the whole Jobvite
# half and discover skipped two verified boards. Discover still stops at ``DISCOVER_VENDOR_LIMIT`` of the cap, so
# fetch always keeps at least a quarter.
DISCOVER_VENDOR_SHARE = 0.5
DISCOVER_VENDOR_LIMIT = 0.75
VERIFY_VENDOR_SHARE = 0.5
# Run-folder file with the vendor state, so a later stage or `seeds verify` process honours the same cap and breaker.
VENDOR_STATE_FILE = "vendor_budget.json"
HOST_QUARANTINE_FILE = "strict_hosts.sqlite"
STRICT_SOURCE_QUARANTINE_ENV = "ULTRON_STRICT_SOURCE_QUARANTINE"

logger = logging.getLogger(__name__)

# Test hook: merged into every client built by ``client_for_run`` (transport, resolver, sleep, ...).
TEST_OVERRIDES: dict = {}


def set_test_overrides(**overrides) -> None:
    """Register test overrides injected into stage ``HttpClient`` construction."""
    TEST_OVERRIDES.update(overrides)


def reset_test_overrides() -> None:
    """Clear registered stage HTTP client test overrides."""
    TEST_OVERRIDES.clear()


def _on_board_host(host: str, board_hosts: tuple[str, ...]) -> bool:
    host = host.lower().rstrip(".")
    return any(host == board or host.endswith("." + board) for board in board_hosts)


def vendor_for_host(host: str) -> str | None:
    """The supported ATS vendor serving ``host`` (any of its tenant or API hosts), else ``None``.

    For a vendor in ``VENDOR_BOARD_HOSTS`` only its job-board hosts count: its company website is a plain host.
    """
    item = match_vendor_by_domain(host)
    if item is None:
        return None
    board_hosts = VENDOR_BOARD_HOSTS.get(item.name)
    return item.name if board_hosts is None or _on_board_host(host, board_hosts) else None


def _vendor_cap(run: dict) -> int:
    settings = run.get("settings") or {}
    cap = settings.get("max_requests_per_vendor")
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        return cap
    # A run created before the setting existed: its preset's value (balanced for an unknown preset).
    preset = presets.PRESETS.get(str(run.get("preset") or ""), presets.PRESETS[presets.DEFAULT_PRESET])
    return preset["max_requests_per_vendor"]


def _state_path(run: dict) -> Path | None:
    run_id = run.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return None
    try:
        folder = runs.run_dir(run_id)
    except runs.RunNotFoundError:
        return None
    return folder / VENDOR_STATE_FILE


def _has_quarantine(path: Path | None) -> bool:
    if path is None:
        return False
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    except OSError:
        # An inaccessible state file must not silently revert the run to legacy behavior.
        return True
    return True


def _save_state(path: Path, budget: VendorBudget) -> None:
    """Best effort: a failed write keeps the in-memory budget, which still bounds this client."""
    tmp: str | None = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".vendor-", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(budget.to_dict(), handle)
        os.replace(tmp, path)
        tmp = None
    except OSError as exc:  # e.g. a file briefly locked by another process on Windows
        logger.debug("vendor budget state not saved to %s: %s", path, exc)
    finally:
        if tmp is not None:
            with contextlib.suppress(OSError):
                Path(tmp).unlink()


# Stage label for requests of a client built without one (toolkit, CV audit, ...).
OTHER_STAGE = "other"


def _stage_counts(state: object) -> dict[str, dict[str, int]]:
    """The saved ``requests_by_stage`` map (stage -> vendor -> requests), invalid entries dropped."""
    saved = state.get("requests_by_stage") if isinstance(state, Mapping) else None
    if not isinstance(saved, Mapping):
        return {}
    return {str(stage): {str(v): n for v, n in counts.items() if type(n) is int and n >= 0}
            for stage, counts in saved.items() if isinstance(counts, Mapping)}


class StagedVendorBudget(VendorBudget):
    """A run's vendor budget that also counts each vendor's requests by the stage that sent them.

    The run folder's ``vendor_budget.json`` then says where a vendor's cap went (slug guesses in verification,
    board listings in discover, posting pages in fetch), which a total alone cannot.
    """

    def __init__(self, *, stage: str = OTHER_STAGE, state: Mapping[str, Any] | None = None, **options) -> None:
        super().__init__(state=state, **options)
        self.stage = stage
        self.host_quarantine: HostQuarantine | None = None
        self.requests_by_stage = _stage_counts(state)

    def charge(self, vendor: str, *, host: str | None = None) -> None:
        """Reserve a vendor request as ``VendorBudget.charge`` does and count it for this budget's stage."""
        with self._lock:
            if host is not None:
                self.check_host(host)  # a refused request is not counted
            counts = self.requests_by_stage.setdefault(self.stage, {})
            counts[vendor] = counts.get(vendor, 0) + 1
            super().charge(vendor, host=host)

    def to_dict(self) -> dict[str, Any]:
        """The saved state, with the per-stage request counts when any request was counted."""
        out = super().to_dict()
        if self.requests_by_stage:
            out["requests_by_stage"] = {stage: dict(sorted(counts.items()))
                                        for stage, counts in sorted(self.requests_by_stage.items())}
        return out


def load_vendor_budget(run: dict, *, stage: str = OTHER_STAGE, strict: bool = False) -> StagedVendorBudget:
    """The run's vendor budget, read from its run folder and saved back after every change.

    ``stage`` labels the requests charged through this budget in its ``requests_by_stage`` counts.
    """
    path = _state_path(run)
    state = None
    quarantine = path.with_name(HOST_QUARANTINE_FILE) if path is not None else None
    if path is not None:
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            state = saved if isinstance(saved, Mapping) else None
        except (OSError, ValueError):
            state = None
    budget = StagedVendorBudget(
        stage=stage, max_requests=_vendor_cap(run), block_threshold=VENDOR_BLOCK_THRESHOLD, state=state,
        cooldowns=VENDOR_COOLDOWNS, strict_source_quarantine=(
            strict or os.environ.get(STRICT_SOURCE_QUARANTINE_ENV) == "1" or _has_quarantine(quarantine)
        ),
        on_change=(lambda budget: _save_state(path, budget)) if path is not None else None,
    )
    if quarantine is not None and budget.strict_source_quarantine:
        budget.host_quarantine = HostQuarantine(quarantine, budget.host_blocks)
        if (state or {}).get("strict_source_quarantine") is not True:
            _save_state(path, budget)
    return budget


def discover_host_cap(settings: dict) -> int:
    """Boards ``discover ats`` may query on one ATS API host: the requests discover may spend on a vendor.

    Listing a board costs about one request on its vendor's API host, and the vendor budget
    (``max_requests_per_vendor`` times ``DISCOVER_VENDOR_SHARE``, with its spacing and breaker) is what protects a
    vendor, so the preset's generic ``max_requests_per_host`` no longer cuts boards below it. It stays the floor
    for settings without a vendor cap.
    """
    floor = int(settings.get("max_requests_per_host") or 1)
    vendor_cap = settings.get("max_requests_per_vendor")
    if not vendor_cap:
        return max(1, floor)
    return max(1, floor, int(int(vendor_cap) * DISCOVER_VENDOR_SHARE))


def stage_request_limit(settings: dict) -> int:
    """Return the shared request allowance for a stage, including any continuation of it."""
    return settings["max_pages"] + settings["max_seeds_per_run"] * 2


def client_for_run(
    run: dict, *, vendor_share: float = 1.0, vendor_limit: float | None = None, stage: str = OTHER_STAGE,
    strict: bool = False, **overrides,
) -> HttpClient:
    """Budgets come from the run's preset settings; ``overrides`` (transport, resolver, sleep, ...) win.

    ``stage`` names the stage in the vendor budget's per-stage request counts. With ``vendor_limit``, ``vendor_share`` of each vendor's cap counts from the run's spend so far, up to
    ``vendor_limit`` of the cap (see ``HttpClient.vendor_allowance``).
    """
    settings = run["settings"]
    budget = load_vendor_budget(run, stage=stage, strict=strict)
    proxy_url = (os.environ.get("ULTRON_ATS_HTTPS_PROXY") or "").strip() or None
    proxy_ca = (os.environ.get("ULTRON_ATS_PROXY_CA_FILE") or "").strip() or None
    options = {
        "max_requests": stage_request_limit(settings),
        "max_requests_per_host": settings["max_requests_per_host"],
        "timeout": settings["ats_api_timeout"],
        "vendor_of": vendor_for_host,
        "vendor_budget": budget,
        "vendor_share": vendor_share,
        "min_interval_per_vendor": VENDOR_MIN_INTERVAL,
        "vendor_intervals": VENDOR_MIN_INTERVALS,
        "proxy_url": proxy_url,
        "proxy_ca_file": proxy_ca,
        "proxy_fallback_hosts": PROXY_ATS_HOSTS,
        "request_gate": charge_api_request,
    }
    if quarantine := getattr(budget, "host_quarantine", None):
        options["host_quarantine"] = quarantine
    if vendor_limit is not None:
        options["vendor_base"] = dict(budget.requests)
        options["vendor_limit"] = vendor_limit
    options.update(TEST_OVERRIDES)
    options.update(overrides)
    client = HttpClient(**options)
    if scoped_hosts := successfactors_inventory_hosts():
        client.require_scoped_hosts(scoped_hosts)
    return client
