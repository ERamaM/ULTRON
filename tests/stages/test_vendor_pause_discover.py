"""Boards of a vendor whose breaker only paused it are retried once at the end of ``discover ats``."""

from __future__ import annotations

import functools
import json
from pathlib import Path

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.stages import board_sweep, http_factory
from ultron.stages.discover import discover_ats
from ultron.storage import runs

GH_BOARD = (Path(__file__).resolve().parents[1] / "fixtures" / "ats" / "greenhouse_board.json").read_bytes()
WORKABLE_BOARD = json.dumps({"jobs": [{"title": "Senior Machine Learning Engineer", "url": "https://apply.workable.com/j/AB12CD34",
                                       "telecommuting": True, "country": "Spain"}]}).encode()


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "packs"
    empty.mkdir()
    (empty / "t.yaml").write_text(yaml.safe_dump({"pack": {"id": "t", "usage": "active"}, "seeds": []}),
                                  encoding="utf-8")
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _seed(board: str, ats: str = "greenhouse") -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"{ats}:{board}", company=board.title(), ats=ats,
                        board_identifier=board, priority=100, source_type="agent_generated",
                        profiles=[profiles.EXAMPLE_SLUG], country_scope="EU")


def _discover(monkeypatch, cooldowns: dict[str, float], ats: str = "greenhouse") -> tuple[dict, list[str]]:
    profiles.install_example()
    seeds.add_seeds([_seed(name, ats) for name in ("alpha", "beta", "gamma")], profile_slug=profiles.EXAMPLE_SLUG)
    wall = [1_000.0]
    monkeypatch.setattr(http_factory, "VENDOR_COOLDOWNS", cooldowns)
    monkeypatch.setattr(http_factory, "StagedVendorBudget",
                        functools.partial(http_factory.StagedVendorBudget, clock=lambda: wall[0]))
    defer = board_sweep.defer_paused

    def defer_while_time_passes(*args):
        deferred = defer(*args)
        wall[0] += 120  # the other boards take time: the pause is over when the deferred board comes back
        return deferred

    monkeypatch.setattr(board_sweep, "defer_paused", defer_while_time_passes)
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        board = request.url.path.rstrip("/").split("/")[-1] if ats == "workable" else request.url.path.split("/")[3]
        hits.append(board)
        # The vendor rate-limits the first board twice (request and retry), then recovers.
        if len(hits) <= 2:
            return httpx.Response(429)
        return httpx.Response(200, content=WORKABLE_BOARD if ats == "workable" else GH_BOARD)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep", {})
    return discover_ats(run_id), hits


def test_boards_skipped_while_a_vendor_is_paused_are_queried_after_the_pause(monkeypatch):
    out, hits = _discover(monkeypatch, {"greenhouse": 60.0})
    # The rate-limited board itself comes back last; the pause was over for the boards after it.
    assert hits == ["alpha", "alpha", "beta", "gamma", "alpha"]
    assert out["seeds_queried"] == 3 and out["seeds_skipped"] == 0
    assert out["vendors_blocked"] == []


def test_a_vendor_without_a_cooldown_stays_blocked_and_its_boards_are_skipped(monkeypatch):
    out, hits = _discover(monkeypatch, {})
    assert set(hits) == {"alpha"}
    assert out["vendors_blocked"] == ["greenhouse"] and out["seeds_skipped"] >= 2


def test_the_workable_board_whose_rate_limit_starts_the_pause_is_retried_too(monkeypatch):
    out, hits = _discover(monkeypatch, {"workable": 90.0}, ats="workable")
    assert hits[:2] == ["alpha", "alpha"] and hits.count("alpha") == 3  # Workable has a single endpoint
    assert {"beta", "gamma"} <= set(hits)
    assert out["seeds_queried"] == 3 and out["seeds_skipped"] == 0 and out["vendors_blocked"] == []


def test_deferred_workday_boards_keep_their_share_of_the_pages(monkeypatch):
    # Codex review: a deferred board did not give back its slot in the Workday page split, so the first board
    # retried after the pause could take the whole remaining allowance.
    from ultron.infra.net import HttpClient, VendorBlocked

    profiles.install_example()
    boards = [f"{name}.wd5.myworkdayjobs.com/External" for name in ("alpha", "beta", "gamma")]
    seeds.add_seeds([_seed(board, "workday") for board in boards], profile_slug=profiles.EXAMPLE_SLUG)
    calls: list[tuple[str, int | None]] = []
    seen: set[str] = set()

    def fake_fetch(vendor, board, *, client, timeout, max_pages=None, **options):
        calls.append((board, max_pages))
        if board not in seen:
            seen.add(board)
            raise VendorBlocked("workday", board.split("/")[0])
        return []

    def defer_once(client, vendor, seed, deferred):
        if seed.seed_id in deferred:
            return False
        deferred.add(seed.seed_id)
        return True

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fake_fetch)
    monkeypatch.setattr(board_sweep, "defer_paused", defer_once)
    monkeypatch.setattr(HttpClient, "vendor_allowance", lambda self, vendor: 60)
    http_factory.set_test_overrides(transport=httpx.MockTransport(lambda r: httpx.Response(404)),
                                    resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None)
    discover_ats(runs.new_run(profiles.EXAMPLE_SLUG, "deep", {}))
    retries = [pages for board, pages in calls[len(boards):]]
    assert retries == [20, 30, 60]  # 60 pages split over the three boards still waiting, then two, then one


def _discover_with_long_pause(monkeypatch, cooldown: float, grace: float | None = None,
                              ) -> tuple[dict, list[str], list[float]]:
    """Like ``_discover`` but no time passes while the other boards run: the pause is still on at the retry."""
    if grace is not None:
        monkeypatch.setattr(board_sweep, "PAUSED_LANE_GRACE_SECONDS", grace)
    profiles.install_example()
    seeds.add_seeds([_seed(name, "workable") for name in ("alpha", "beta", "gamma")],
                    profile_slug=profiles.EXAMPLE_SLUG)
    wall = [1_000.0]
    slept: list[float] = []
    monkeypatch.setattr(http_factory, "VENDOR_COOLDOWNS", {"workable": cooldown})
    monkeypatch.setattr(http_factory, "StagedVendorBudget",
                        functools.partial(http_factory.StagedVendorBudget, clock=lambda: wall[0]))

    def sleep(seconds):
        slept.append(seconds)
        wall[0] += seconds
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.path.rstrip("/").split("/")[-1])
        return httpx.Response(429) if len(hits) <= 2 else httpx.Response(200, content=WORKABLE_BOARD)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=sleep, min_interval_per_host=0.0)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep", {})
    out = {**discover_ats(run_id), "run_id": run_id}
    return out, hits, [seconds for seconds in slept if seconds >= 60]  # pause waits, not retry backoffs


def test_deferred_boards_wait_out_a_short_pause_instead_of_being_skipped(monkeypatch):
    # Campaign C25: Workable's pause was still on when its 25 deferred boards came back, and all were skipped.
    out, hits, slept = _discover_with_long_pause(monkeypatch, 130.0, grace=200.0)
    assert slept == [pytest.approx(130.0)]  # one wait, for the first deferred board; the pause is over for the rest
    assert {"alpha", "beta", "gamma"} <= set(hits[2:])
    assert out["seeds_queried"] == 3 and out["seeds_skipped"] == 0


def test_a_pause_longer_than_the_grace_left_skips_the_paused_lane_without_waiting(monkeypatch):
    # Owner direction: once only paused lanes are left, the stage waits at most PAUSED_LANE_GRACE_SECONDS more; the
    # boards are skipped unrequested, so they are not counted as attempts and stay eligible next run.
    out, hits, slept = _discover_with_long_pause(monkeypatch, 130.0)
    assert board_sweep.PAUSED_LANE_GRACE_SECONDS < 130.0 and slept == []
    assert hits == ["alpha", "alpha"]
    assert out["seeds_skipped"] == 3 and out["seeds_queried"] == 0
    errors = runs.read_jsonl(runs.run_dir(out["run_id"]) / "seed_errors.jsonl")
    assert [e["error"] for e in errors] == ["vendor_paused_timeout"] * 3
    assert not (runs.run_dir(out["run_id"]) / "seed_attempts.jsonl").read_text(encoding="utf-8").strip()


def test_a_pause_longer_than_the_wait_cap_still_skips_the_boards(monkeypatch):
    out, _hits, slept = _discover_with_long_pause(monkeypatch, board_sweep.MAX_PAUSE_WAIT_SECONDS + 1)
    assert slept == []
    assert out["seeds_skipped"] >= 1


def test_a_vendor_with_no_allowance_left_is_not_waited_for(monkeypatch):
    # Codex review of #211: after the pause the boards could send nothing, so the wait only stalled discovery.
    from ultron.infra.net import HttpClient

    monkeypatch.setattr(HttpClient, "vendor_allowance", lambda self, vendor: 0)
    _out, _hits, slept = _discover_with_long_pause(monkeypatch, 130.0)
    assert slept == []


def test_no_wait_when_the_global_request_budget_is_spent(monkeypatch):
    # Codex review of #211: with the global budget spent the deferred board is skipped anyway.
    from ultron.infra.net import HttpClient

    real_init = HttpClient.__init__

    def spent_after_two(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        self.max_requests = 2  # the two rate-limited requests spend the whole budget

    monkeypatch.setattr(HttpClient, "__init__", spent_after_two)
    _out, _hits, slept = _discover_with_long_pause(monkeypatch, 130.0)
    assert slept == []
