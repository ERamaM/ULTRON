"""``discover ats`` lists boards in parallel vendor lanes, with output that does not depend on thread timing."""

from __future__ import annotations

import json
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.core.ats.clients import AtsClientError, AtsPosting
from ultron.core.models import AtsBoardSeed
from ultron.infra.http_errors import VendorBlocked
from ultron.profiles import store as profiles
from ultron.seeds import rounds
from ultron.stages import board_sweep, http_factory
from ultron.stages.discover import discover_ats
from ultron.storage import runs

VENDORS = ("greenhouse", "lever", "ashby")
WAIT = 10.0  # seconds a gated fake fetch waits before failing the test (a serial sweep would never release it)


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "packs"
    empty.mkdir()
    (empty / "t.yaml").write_text(yaml.safe_dump({"pack": {"id": "t", "usage": "active"}, "seeds": []}),
                                  encoding="utf-8")
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _seed(ats: str, board: str, priority: int = 100) -> AtsBoardSeed:
    return AtsBoardSeed(seed_id=f"{ats}:{board}", company=board.title(), ats=ats, board_identifier=board,
                        priority=priority, source_type="agent_generated", profiles=[profiles.EXAMPLE_SLUG],
                        country_scope="EU")


def _posting(url: str) -> AtsPosting:
    return AtsPosting(title="Senior Machine Learning Engineer", apply_url=url, location="Remote, Spain")


def _boards() -> list[AtsBoardSeed]:
    return [_seed(vendor, f"{vendor}{i}") for vendor in VENDORS for i in range(2)]


def _fake_fetch(vendor: str, board: str, **_options) -> list[AtsPosting]:
    if board == "lever1":
        raise AtsClientError("board not found")
    # One posting is listed on two vendors' boards: the board selected first keeps it.
    return [_posting(f"https://jobs.example.com/{board}/1"), _posting("https://jobs.example.com/shared/1")]


def _run_in_order(monkeypatch, order: tuple[str, ...]) -> tuple[dict[str, bytes], list[str]]:
    """Run ``discover ats`` with the vendor lanes forced to finish in ``order``; return its files and the call order."""
    turn = threading.Condition()
    state = {"index": 0, "done": {vendor: 0 for vendor in VENDORS}}
    calls: list[str] = []

    def gated_fetch(vendor, board, **options):
        with turn:
            if not turn.wait_for(lambda: order[state["index"]] == vendor, timeout=WAIT):
                raise AssertionError(f"{vendor} lane was never released")
            calls.append(board)
        try:
            return _fake_fetch(vendor, board, **options)
        finally:
            with turn:
                state["done"][vendor] += 1
                if state["done"][vendor] == 2 and state["index"] < len(order) - 1:
                    state["index"] += 1
                turn.notify_all()

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", gated_fetch)
    http_factory.set_test_overrides(sleep=lambda s: None)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "deep", {})
    out = discover_ats(run_id)
    assert out["seeds_queried"] == 6 and out["seeds_failed"] == 1
    return _files(run_id), calls


def _files(run_id: str) -> dict[str, bytes]:
    folder = runs.run_dir(run_id)
    return {name: (folder / name).read_bytes()
            for name in ("candidates.jsonl", "seed_errors.jsonl", "board_report.jsonl")}


def test_output_is_identical_whatever_order_the_vendor_lanes_finish_in(monkeypatch):
    profiles.install_example()
    seeds.add_seeds(_boards(), profile_slug=profiles.EXAMPLE_SLUG)
    results = [_run_in_order(monkeypatch, order) for order in (VENDORS, tuple(reversed(VENDORS)))]
    (first, first_calls), (second, second_calls) = results
    assert first_calls != second_calls  # the lanes really finished in different orders
    assert first == second
    report = [line for line in first["board_report.jsonl"].decode().splitlines() if line]
    assert len(report) == 5  # lever1 failed; every other board is reported, in selection order
    rows = [json.loads(line) for line in first["candidates.jsonl"].decode().splitlines() if line]
    shared = [row for row in rows if row["source_url"] == "https://jobs.example.com/shared/1"]
    assert [row["source_key"] for row in shared] == ["greenhouse:greenhouse0"]  # the first board selected keeps it


def _fake_client(blocked: tuple[str, ...] = ()) -> SimpleNamespace:
    return SimpleNamespace(vendor_budget=None, vendor_allowance=lambda vendor: None,
                           vendors_blocked=lambda: list(blocked), requests_made=0, max_requests=1000)


def test_a_slow_vendor_does_not_hold_up_the_other_vendors(monkeypatch):
    # Personio's boards come first in selection order, and its lane cannot finish before every other vendor's boards
    # were listed: a serial sweep would wait here and fail.
    items = [(0, _seed("personio", "slowco")), (1, _seed("personio", "slowco2"))]
    items += [(2 + i, seed) for i, seed in enumerate(_boards())]
    others_done = threading.Event()
    listed: list[str] = []
    lock = threading.Lock()

    def fetch(vendor, board, **_options):
        if vendor == "personio":
            if not others_done.wait(WAIT):
                raise AssertionError("the other vendors waited for Personio")
            return [_posting(f"https://jobs.example.com/{board}/1")]
        with lock:
            listed.append(board)
            if len(listed) == 6:
                others_done.set()
        return [_posting(f"https://jobs.example.com/{board}/1")]

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    out = board_sweep.sweep_boards(items, _fake_client(), timeout=5)
    assert sorted(out) == list(range(8))
    assert all(len(outcome.postings) == 1 for outcome in out.values())


def test_a_blocked_vendor_does_not_reduce_the_other_vendors_results(monkeypatch):
    def fetch(vendor, board, **_options):
        if vendor == "personio":
            raise VendorBlocked("personio", "jobs.personio.de")
        return [_posting(f"https://jobs.example.com/{board}/1")]

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    others = [(i, seed) for i, seed in enumerate(_boards())]
    baseline = board_sweep.sweep_boards(others, _fake_client(), timeout=5)
    blocked = [(len(others) + i, _seed("personio", f"p{i}")) for i in range(3)]
    out = board_sweep.sweep_boards([*blocked, *others], _fake_client(("personio",)), timeout=5)
    for index, _seed_row in others:
        assert out[index].postings == baseline[index].postings
    for index, seed in blocked:
        assert out[index].postings is None and out[index].offer_recovery
        assert out[index].error == {"seed_id": seed.seed_id, "error": "vendor_blocked", "vendor": "personio",
                                    "host": "jobs.personio.de", "skipped": True}


def test_global_budget_exhaustion_skips_the_boards_no_lane_reached(monkeypatch):
    from ultron.infra.net import RequestBudgetExceeded

    def fetch(vendor, board, **_options):
        raise RequestBudgetExceeded("spent", scope="global")

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    items = [(i, _seed("lever", f"b{i}")) for i in range(3)]
    spent = threading.Event()
    out = board_sweep.sweep_boards(items, _fake_client(), timeout=5, budget_spent=spent)
    assert spent.is_set()
    assert out[0].queried and out[0].error["error"] == "request_budget_exhausted"
    assert [out[i].queried for i in (1, 2)] == [False, False]
    assert all(out[i].error["skipped"] for i in range(3))


def test_an_unexpected_failure_in_a_lane_is_raised(monkeypatch):
    def fetch(vendor, board, **_options):
        raise RuntimeError("boom")

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    with pytest.raises(RuntimeError, match="boom"):
        board_sweep.sweep_boards([(0, _seed("lever", "b0"))], _fake_client(), timeout=5)
    assert board_sweep.sweep_boards([], _fake_client(), timeout=5) == {}


# --- the seed cap is a ceiling, not a target ---------------------------------------------------------------


def _coverage(max_seeds: int) -> tuple[dict, int]:
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "deep", {"max_seeds_per_run": max_seeds}))
    return rounds.coverage(run), rounds.fitting_seeds(run)[0]


def _workday(i: int) -> AtsBoardSeed:
    # One tenant host per board, so the per-host cap never limits the selection.
    seed = _seed("workday", f"co{i}.wd5.myworkdayjobs.com/External")
    return seed.model_copy(update={"verification": {"method": "explicit", "postings": 3}})


def test_a_higher_seed_cap_never_adds_a_seed_deficit():
    profiles.install_example()
    seeds.add_seeds([_workday(i) for i in range(3)], profile_slug=profiles.EXAMPLE_SLUG)
    # Fewer boards than either cap: raising the cap from 400 to 1000 selects the same boards and asks for nothing.
    assert _coverage(400) == _coverage(1000)
    seeds.add_seeds([_workday(i) for i in range(3, 8)], profile_slug=profiles.EXAMPLE_SLUG)
    # More boards than the lower cap: a higher cap only counts more of them, so the deficit can only shrink.
    low, high = _coverage(4), _coverage(1000)
    assert low[1] == 4 and high[1] == 8
    assert high[0]["seed_target"] == low[0]["seed_target"]
    assert high[0]["seed_deficit"] <= low[0]["seed_deficit"]


def test_raised_presets_keep_every_vendor_within_its_share():
    from ultron.core import presets
    from ultron.stages.http_factory import DISCOVER_VENDOR_LIMIT, DISCOVER_VENDOR_SHARE, discover_host_cap

    for name, seeds_cap, host_cap in (("deep", 1000, 600), ("balanced", 600, 200)):
        settings = presets.resolve(name)
        assert settings["max_seeds_per_run"] == seeds_cap
        # Per-host and per-vendor caps do not grow with the seed ceiling.
        assert discover_host_cap(settings) == host_cap
        assert int(settings["max_requests_per_vendor"] * DISCOVER_VENDOR_SHARE) == host_cap
        assert DISCOVER_VENDOR_LIMIT < 1


# --- a paused vendor's lane does not hold the stage once the other lanes are done ---------------------------------


class _PausedBudget:
    """Personio paused for ``remaining`` seconds (whatever time passes), every other vendor free."""

    def __init__(self, remaining: float) -> None:
        self.blocked: set[str] = set()
        self.paused_until = {"personio": 1.0}
        self.remaining = remaining

    def pause_remaining(self, vendor: str) -> float | None:
        return self.remaining if vendor == "personio" else None


def _paused_sweep(monkeypatch, remaining: float) -> tuple[dict, list[float], list[str], float]:
    waits: list[float] = []
    calls: list[str] = []
    client = _fake_client()
    client.vendor_budget = _PausedBudget(remaining)
    client.wait = waits.append

    def fetch(vendor, board, **_options):
        calls.append(board)
        if vendor == "personio" and calls.count(board) == 1:
            raise VendorBlocked("personio", "jobs.personio.de")
        if vendor == "lever":
            time.sleep(0.05)  # the other lane is still listing when Personio starts waiting
        return [_posting(f"https://jobs.example.com/{board}/1")]

    monkeypatch.setattr(board_sweep, "fetch_vendor_jobs", fetch)
    items = [(0, _seed("personio", "p0")), (1, _seed("personio", "p1")),
             (2, _seed("lever", "l0")), (3, _seed("lever", "l1"))]
    start = time.monotonic()
    out = board_sweep.sweep_boards(items, client, timeout=5, paused_lane_grace=30.0)
    return out, waits, calls, time.monotonic() - start


def test_a_pause_outlasting_the_grace_skips_the_paused_lane_once_the_others_are_done(monkeypatch):
    out, waits, calls, elapsed = _paused_sweep(monkeypatch, remaining=120.0)
    assert elapsed < 10  # not the 120 s pause
    assert waits == [] and calls.count("p0") == 1 and calls.count("p1") == 1
    assert [out[i].postings is not None for i in (2, 3)] == [True, True]
    for index, board in ((0, "p0"), (1, "p1")):
        assert out[index].queried is False
        assert out[index].error == {"seed_id": f"personio:{board}", "error": "vendor_paused_timeout",
                                    "vendor": "personio", "skipped": True}


def test_a_pause_within_the_grace_is_waited_out_and_the_boards_retried(monkeypatch):
    out, waits, calls, _elapsed = _paused_sweep(monkeypatch, remaining=0.5)
    assert all(wait == 0.5 for wait in waits)  # never more than the pause left, whichever lane finished first
    assert calls.count("p0") == 2 and all(out[i].postings is not None for i in range(4))


def test_sweep_state_starts_the_grace_when_only_waiting_lanes_are_left():
    clock = [100.0]
    state = board_sweep.SweepState(2, grace=30.0, clock=lambda: clock[0])
    assert state.grace_left() is None
    with state.waiting():
        assert state.grace_left() is None  # the other lane is still listing boards
        state.lane_finished()
        clock[0] += 10
        assert state.grace_left() == 20.0 and state.only_pauses_left.is_set()
        clock[0] += 40
        assert state.grace_left() == 0.0


def test_resuming_lane_clears_the_grace_and_later_pauses_start_a_new_one():
    clock = [100.0]
    state = board_sweep.SweepState(2, grace=30.0, clock=lambda: clock[0])
    state.lane_finished()
    with state.waiting():
        assert state.grace_left() == 30.0
        assert state.only_pauses_left.is_set()
    assert state.grace_left() is None
    assert not state.only_pauses_left.is_set()
    clock[0] += 40
    with state.waiting():
        assert state.grace_left() == 30.0
        assert state.only_pauses_left.is_set()


def test_board_admission_reuses_profile_aliases_before_workday_runs_dry():
    profiles.install_example()
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    profile["criteria"] = {
        "role_focus_terms": ["energy demand planner", "grid capacity analyst"],
        "target_titles": ["Energy Demand Planner", "Grid Capacity Analyst"],
        "role_signal_terms": ["meter balancing"],
        "role_ambiguity_terms": ["planner", "operations"],
        "seniority": {"required": True, "preferred_terms": ["senior"]},
        "remote_policy": {"required": "any"},
        "location_scope": {"preferred": ["United States"]},
    }
    profile["query_templates"] = {"titles": ["System Load Planner", "Campus Recruiting Coordinator"]}
    profiles.save_profile(profile, force=True)
    board = "example.wd3.myworkdayjobs.com/External"
    seeds.add_seeds([_seed("workday", board).model_copy(update={"country_scope": "United States"})],
                    profile_slug=profiles.EXAMPLE_SLUG)
    offsets = []

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.wd3.myworkdayjobs.com"
        assert request.method == "POST"
        offset = json.loads(request.content)["offset"]
        offsets.append(offset)
        titles = ["Warehouse Operator"] * 20
        if offset == 80:
            titles[:4] = ["Planner II", "Project Planner", "Junior Planner", "Campus Recruiting Coordinator"]
        if offset == 120:
            titles[:2] = ["System Load Planner", "Senior Energy Demand Planner"]
        return httpx.Response(200, json={
            "total": 160,
            "jobPostings": [{"title": title, "externalPath": f"/job/example/role-{offset + i}",
                             "locationsText": "Boston, United States"} for i, title in enumerate(titles)],
        })

    http_factory.set_test_overrides(transport=httpx.MockTransport(reply), resolver=lambda _h, _p: ["93.184.216.34"],
                                    sleep=lambda _delay: None, min_interval_per_host=0.0)
    run = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    result = discover_ats(run)

    assert offsets == list(range(0, 160, 20))
    candidates = runs.read_jsonl(runs.run_dir(run) / "candidates.jsonl")
    assert candidates[0]["ats_title"] == "Senior Energy Demand Planner"
    assert {row["ats_title"] for row in candidates} == {"Planner II", "System Load Planner", "Senior Energy Demand Planner"}
    assert result["board_postings"] == {"listed": 160, "matched": 3, "cut_by_cap": 0}
