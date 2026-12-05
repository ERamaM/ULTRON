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
from ultron.infra.net import VendorBudget
from ultron.profiles import store as profiles
from ultron.stages import discover as discover_stage
from ultron.stages import http_factory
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
    monkeypatch.setattr(http_factory, "VendorBudget", functools.partial(VendorBudget, clock=lambda: wall[0]))
    defer = discover_stage._defer_paused

    def defer_while_time_passes(*args):
        deferred = defer(*args)
        wall[0] += 120  # the other boards take time: the pause is over when the deferred board comes back
        return deferred

    monkeypatch.setattr(discover_stage, "_defer_paused", defer_while_time_passes)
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
