"""``ultron run sweep``: the deterministic stages in one call, skipped or re-run exactly as their own commands."""

from __future__ import annotations

import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.core.models import AtsBoardSeed
from ultron.infra.file_lock import open_file_lock
from ultron.profiles import store as profiles
from ultron.stages import http_factory, sweep
from ultron.stages.board_catalog import CatalogOffer
from ultron.stages.candidates import add_candidates
from ultron.stages.scout_finds import add_scout_finds
from ultron.stages.sweep import SWEEP_STATE_FILE, sweep_run
from ultron.storage import runs

FIX = Path(__file__).resolve().parents[1] / "fixtures"
PAGE = (FIX / "pages" / "greenhouse_job.html").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


@pytest.fixture
def requests_log() -> list[str]:
    log: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(str(request.url))
        if "greenhouse" in request.url.host and request.url.path.startswith("/v1/boards/acme"):
            return httpx.Response(200, content=(FIX / "ats" / "greenhouse_board.json").read_bytes())
        if request.url.host == "boards.greenhouse.io":
            return httpx.Response(200, text=PAGE)
        return httpx.Response(404)

    profiles.install_example()
    seeds.add_seeds(
        [AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme",
                      priority=1, profiles=[profiles.EXAMPLE_SLUG])],
        profile_slug=profiles.EXAMPLE_SLUG,
    )
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return log


def _new_run() -> str:
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    runs.mark_stage(run_id, "new")
    return run_id


def test_sweep_runs_every_deterministic_stage_and_reports_the_queue(requests_log, capsys):
    run_id = _new_run()
    code = main(["run", "sweep", "--run", run_id])
    out = json.loads(capsys.readouterr().out)
    assert code == 0, out
    assert out["ran"] == ["discover_feeds", "feed_companies", "discover", "fetch", "filter"]
    assert runs.load_run(run_id)["stages_done"] == ["new", "discover_feeds", "discover_ats", "fetch", "filter"]
    assert out["stages"]["fetch"]["fetched"] >= 1
    assert out["evaluation_queue"]["pending"] >= 1 and out["next"] == "evaluate pending"
    assert "seed_deficit" in out["stages"]["seed_coverage"]


def test_a_second_sweep_sends_no_request_and_keeps_the_evaluations(requests_log):
    run_id = _new_run()
    sweep_run(run_id)
    evaluations = runs.run_dir(run_id) / "evaluations.jsonl"
    evaluations.write_text('{"identity_key": "x", "evaluation": {}}\n', encoding="utf-8")
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["ran"] == [] and requests_log == []
    assert all(stage == {"skipped": "already_done"} for key, stage in out["stages"].items() if key != "seed_coverage")
    assert evaluations.is_file()


def test_an_unchanged_sweep_after_web_hits_sends_no_request_and_keeps_the_evaluations(requests_log, tmp_path):
    run_id = _new_run()
    hits = tmp_path / "agent_web.jsonl"
    hits.write_text(json.dumps({"url": "https://boards.greenhouse.io/newco/jobs/77", "title": "Engineer",
                                "company": "NewCo", "query": "q"}) + "\n", encoding="utf-8")
    add_candidates(run_id, hits)
    first = sweep_run(run_id)
    assert "discover" in first["ran"] and "fetch" in first["ran"]
    evaluations = runs.run_dir(run_id) / "evaluations.jsonl"
    evaluations.write_text('{"identity_key": "x", "evaluation": {}}\n', encoding="utf-8")
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["ran"] == [] and requests_log == []
    assert evaluations.is_file()


def test_new_web_hits_rerun_discover_and_fetch(requests_log, tmp_path):
    run_id = _new_run()
    sweep_run(run_id)
    runs.write_jsonl(runs.run_dir(run_id) / "evaluations.jsonl", [{"identity_key": "x", "evaluation": {}}])
    hits = tmp_path / "agent_web.jsonl"
    hits.write_text(json.dumps({"url": "https://boards.greenhouse.io/newco/jobs/77", "title": "Engineer",
                                "company": "NewCo", "query": "q"}) + "\n", encoding="utf-8")
    add_candidates(run_id, hits)
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["ran"] == ["discover", "fetch", "filter"]
    assert out["stages"]["fetch"]["evaluations_cleared"] == 1
    assert any("/boards/newco/" in url for url in requests_log)  # the hit's board was verified
    assert any("/newco/jobs/77" in url for url in requests_log)  # and the hit fetched


def test_a_new_inventory_board_reruns_discover(requests_log):
    run_id = _new_run()
    sweep_run(run_id)
    seeds.add_seeds(  # as a later ``discover feeds`` storing a board it found
        [AtsBoardSeed(seed_id="greenhouse:feedco", company="FeedCo", ats="greenhouse", board_identifier="feedco",
                      profiles=[profiles.EXAMPLE_SLUG], source_type="feed_hint")],
        profile_slug=profiles.EXAMPLE_SLUG,
    )
    requests_log.clear()
    out = sweep_run(run_id)
    assert "discover" in out["ran"]
    assert any("/boards/feedco/" in url for url in requests_log)
    requests_log.clear()
    assert sweep_run(run_id)["ran"] == [] and requests_log == []


def test_a_new_board_lead_from_an_earlier_run_reruns_discover_once(requests_log):
    run_id = _new_run()
    sweep_run(run_id)
    earlier = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    runs.write_jsonl(runs.run_dir(earlier) / seeds.SEARCH_PROPOSALS_FILE,
                     [{"company": "LeadCo", "ats": "greenhouse", "board": "leadco"}])
    requests_log.clear()
    out = sweep_run(run_id)
    assert "discover" in out["ran"]
    assert any("/boards/leadco" in url for url in requests_log)  # the lead was verified
    requests_log.clear()
    assert sweep_run(run_id)["ran"] == [] and requests_log == []


def test_a_changed_board_catalog_offer_reruns_discover(requests_log, monkeypatch):
    run_id = _new_run()
    sweep_run(run_id)
    requests_log.clear()
    assert sweep_run(run_id)["ran"] == []
    monkeypatch.setattr(sweep, "load_catalog_offer", lambda slug, profile, **_kwargs: CatalogOffer(family=frozenset({"x:y"})))
    assert "discover" in sweep_run(run_id)["ran"]



def test_a_newly_unnamed_catalog_board_reruns_discover(requests_log, monkeypatch):
    # A word-linked board becoming eligible for leftover capacity changes what discover selects.
    run_id = _new_run()
    monkeypatch.setattr(sweep, "load_catalog_offer", lambda slug, profile, **_kwargs: CatalogOffer(broad=frozenset({"x:y"})))
    sweep_run(run_id)
    requests_log.clear()
    assert sweep_run(run_id)["ran"] == []
    monkeypatch.setattr(sweep, "load_catalog_offer",
                        lambda slug, profile, **_kwargs: CatalogOffer(broad=frozenset({"x:y"}), unnamed=frozenset({"x:y"})))
    assert "discover" in sweep_run(run_id)["ran"]

def test_a_new_feed_row_reruns_discover_and_its_replacement_is_not_a_change(requests_log):
    run_id = _new_run()
    sweep_run(run_id)
    path = runs.run_dir(run_id) / "candidates.jsonl"
    rows = runs.read_jsonl(path)
    ats_row = next(r for r in rows if r.get("source_type") == "ats_api")
    # As a later ``discover feeds`` adding a feed posting that the ATS board also lists.
    runs.write_jsonl(path, [*rows, {**ats_row, "source_type": "feed:remotive", "source_label": "Remotive"}])
    out = sweep_run(run_id)
    assert "discover" in out["ran"]
    assert not any(r.get("source_type") == "feed:remotive" for r in runs.read_jsonl(path))  # yielded to ATS row
    requests_log.clear()
    assert sweep_run(run_id)["ran"] == [] and requests_log == []


def test_a_fetch_run_by_its_own_command_is_not_repeated(requests_log):
    from ultron.stages.discover import discover_ats
    from ultron.stages.feeds import discover_feeds
    from ultron.stages.fetch import fetch

    run_id = _new_run()
    discover_feeds(run_id)
    discover_ats(run_id)
    fetch(run_id)
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["ran"] == ["feed_companies", "filter"]
    assert not any(urlsplit(url).hostname == "boards.greenhouse.io" for url in requests_log)  # none fetched again
    state = json.loads((runs.run_dir(run_id) / SWEEP_STATE_FILE).read_text(encoding="utf-8"))
    assert {"discover_ats", "fetch", "feed_companies"} <= set(state)


def test_a_fetch_cut_short_resumes(requests_log):
    run_id = _new_run()
    sweep_run(run_id)
    runs.invalidate_stages(run_id, "fetch", "filter")  # as when a fetch stopped before writing its results
    out = sweep_run(run_id)
    assert out["ran"] == ["fetch", "filter"]


def test_sweep_errors_are_json(requests_log, capsys):
    assert main(["run", "sweep", "--run", "20990101-000000-abcdef"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "run_not_found"
    run_id = _new_run()
    with closing(open_file_lock(runs.run_dir(run_id) / ".sweep.lock", exclusive=True)):
        assert main(["run", "sweep", "--run", run_id]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "sweep_running"


def test_sweep_reports_a_stage_failure(requests_log, capsys, monkeypatch):

    def broken(_run_id):
        raise OSError("disk full")

    monkeypatch.setattr(sweep, "discover_feeds", broken)
    assert main(["run", "sweep", "--run", _new_run()]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "stage_failed", "detail": "disk full"}


def test_sweep_maps_a_stage_order_error(requests_log, capsys, monkeypatch):

    def out_of_order(_run_id):
        raise runs.StageOrderError("fetch", "discover_ats")

    monkeypatch.setattr(sweep, "discover_feeds", out_of_order)
    assert main(["run", "sweep", "--run", _new_run()]) == 3
    assert json.loads(capsys.readouterr().out)["error"] == "stage_order"


def _aggregator_hit(tmp_path: Path, company: str) -> Path:
    hits = tmp_path / f"agg_{company}.jsonl"
    hits.write_text(json.dumps({"url": f"https://remotive.com/remote/jobs/software-dev/{company.lower()}-ai-1",
                                "title": "AI Engineer", "company": company, "query": "q"}) + "\n", encoding="utf-8")
    return hits


def _globex_board(log: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        log.append(str(request.url))
        if "greenhouse" in request.url.host and request.url.path.startswith("/v1/boards/globex"):
            return httpx.Response(200, content=(FIX / "ats" / "greenhouse_board.json").read_bytes())
        return httpx.Response(404)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )


def test_aggregator_employers_are_verified_by_name_and_their_boards_queried_in_the_run(requests_log, tmp_path):
    _globex_board(requests_log)
    run_id = _new_run()
    add_candidates(run_id, _aggregator_hit(tmp_path, "Globex"))
    out = sweep_run(run_id)
    assert out["stages"]["feed_companies"]["aggregator_leads"] == 1
    assert not any("/remote/jobs/" in url for url in requests_log)  # the aggregator page is never read (feeds use APIs)
    stored = {s.seed_id: s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)}
    assert "greenhouse:globex" in stored and seeds.is_unconfirmed(stored["greenhouse:globex"])
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert any("globex" in json.dumps(row) for row in rows if row["source_type"] == "ats_api")  # queried in this run
    requests_log.clear()
    again = sweep_run(run_id)
    assert again["ran"] == [] and requests_log == []


def test_a_new_aggregator_employer_is_verified_alone_on_the_next_sweep(requests_log, tmp_path):
    _globex_board(requests_log)
    run_id = _new_run()
    add_candidates(run_id, _aggregator_hit(tmp_path, "Initech"))
    sweep_run(run_id)
    add_candidates(run_id, _aggregator_hit(tmp_path, "Globex"))
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["stages"]["feed_companies"]["aggregator_leads"] == 1
    assert any("globex" in url for url in requests_log) and not any("initech" in url for url in requests_log)
    state = json.loads((runs.run_dir(run_id) / SWEEP_STATE_FILE).read_text(encoding="utf-8"))
    assert state["aggregator_employers_tried"] == ["globex", "initech"]


def test_an_aggregator_employer_left_unstarted_by_the_budget_is_tried_on_the_next_sweep(requests_log, tmp_path,
                                                                                       monkeypatch):
    _globex_board(requests_log)
    run_id = _new_run()
    add_candidates(run_id, _aggregator_hit(tmp_path, "Initech"))
    add_candidates(run_id, _aggregator_hit(tmp_path, "Globex"))
    real = seeds.verify_proposals

    def out_of_budget_after_one(proposals, **kwargs):  # the budget ran out before the second lead started
        return [*real(proposals[:1], **kwargs), *([None] * (len(proposals) - 1))]

    monkeypatch.setattr(sweep.seeds, "verify_proposals", out_of_budget_after_one)
    sweep_run(run_id)
    state = json.loads((runs.run_dir(run_id) / SWEEP_STATE_FILE).read_text(encoding="utf-8"))
    assert state["aggregator_employers_tried"] == ["initech"]
    monkeypatch.setattr(sweep.seeds, "verify_proposals", real)
    requests_log.clear()
    out = sweep_run(run_id)
    assert out["stages"]["feed_companies"]["aggregator_leads"] == 1
    assert any("globex" in url for url in requests_log) and not any("initech" in url for url in requests_log)


_SEARCH_ROW = {"url": "https://boards.greenhouse.io/newco/jobs/77", "title": "Engineer", "company": "NewCo"}
_INPUT_FILES = ("candidates.jsonl", "seed_proposals_from_search.jsonl")


def _add_web_hit(run_id, source):
    runs.write_jsonl(source, [_SEARCH_ROW])
    return add_candidates(run_id, source)


@pytest.mark.parametrize("filename", _INPUT_FILES)
def test_sweep_recovers_only_a_torn_generated_tail(filename, requests_log, tmp_path):
    run_id = _new_run()
    _add_web_hit(run_id, tmp_path / "source.jsonl")
    sweep_run(run_id)
    path = runs.run_dir(run_id) / filename
    original = path.read_bytes()
    path.write_bytes(original + b'{"title": "\xf0\x9f')
    requests_log.clear()

    assert sweep_run(run_id)["ran"] == []
    assert path.read_bytes() == original
    assert requests_log == []


@pytest.mark.parametrize("filename", _INPUT_FILES)
@pytest.mark.parametrize("suffix", [b'{malformed}\n', b'{malformed}\n{"another": "row"}'])
def test_sweep_leaves_malformed_committed_rows_as_errors(filename, suffix, requests_log, tmp_path):
    run_id = _new_run()
    _add_web_hit(run_id, tmp_path / "source.jsonl")
    sweep_run(run_id)
    path = runs.run_dir(run_id) / filename
    original = path.read_bytes() + suffix
    path.write_bytes(original)
    requests_log.clear()

    with pytest.raises(json.JSONDecodeError):
        sweep_run(run_id)
    assert path.read_bytes() == original
    assert not requests_log


def test_candidates_retry_restores_missing_proposal_for_a_saved_candidate(requests_log, tmp_path):
    run_id = _new_run()
    source = tmp_path / "source.jsonl"
    _add_web_hit(run_id, source)
    out = runs.run_dir(run_id)
    proposals = out / "seed_proposals_from_search.jsonl"
    proposals.write_bytes(b'{"company": "NewCo",')
    candidate = (out / "candidates.jsonl").read_bytes()
    (out / "candidates.jsonl").write_bytes(candidate.rstrip(b"\n"))

    replay = add_candidates(run_id, source)

    assert replay["duplicates"] == replay["seed_proposals"] == 1
    assert replay["added"] == 0
    assert len(runs.read_jsonl(out / "candidates.jsonl")) == 1
    assert [row["board"] for row in runs.read_jsonl(proposals)] == ["newco"]


def test_candidates_retry_does_not_duplicate_a_proposal_published_before_candidate(monkeypatch, requests_log, tmp_path):
    run_id = _new_run()
    out = runs.run_dir(run_id)
    write = runs.write_jsonl

    def stop_after_proposals(path, rows):
        if path.name == "candidates.jsonl":
            raise OSError("interrupted candidate publication")
        return write(path, rows)

    source = tmp_path / "source.jsonl"
    with monkeypatch.context() as patch:
        patch.setattr(runs, "write_jsonl", stop_after_proposals)
        with pytest.raises(OSError, match="interrupted candidate publication"):
            _add_web_hit(run_id, source)

    assert len(runs.read_jsonl(out / "seed_proposals_from_search.jsonl")) == 1
    assert len(runs.read_jsonl(out / "candidates.jsonl")) == 0
    assert add_candidates(run_id, source)["added"] == 1
    assert len(runs.read_jsonl(out / "seed_proposals_from_search.jsonl")) == 1


def test_candidates_cli_leaves_bad_agent_source_and_run_input_untouched(requests_log, tmp_path, capsys):
    run_id = _new_run()
    source = tmp_path / "source.jsonl"
    _add_web_hit(run_id, source)
    candidate_path = runs.run_dir(run_id) / "candidates.jsonl"
    snapshot = candidate_path.read_bytes()
    source.write_bytes(b'{"url":"https://boards.greenhouse.io/newco/jobs/77"}\n{"title":"torn')

    assert main(["candidates", "add", "--run", run_id, "--from", str(source)]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "stage_failed"
    assert candidate_path.read_bytes() == snapshot


def test_scout_retry_repairs_torn_search_proposals(requests_log):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", mode="scout")
    run = runs.load_run(run_id)
    assert add_scout_finds(run_id, run, [_SEARCH_ROW])["added"] == 1
    out_dir = runs.run_dir(run_id)
    proposals = out_dir / runs.SEARCH_PROPOSALS_FILE
    proposals.write_bytes(b'{"board":"newco')

    retried = add_scout_finds(run_id, run, [_SEARCH_ROW])

    assert retried["added"] == 0
    assert retried["seed_proposals"] == 1
    assert [row["board"] for row in runs.read_jsonl(proposals)] == ["newco"]
    assert len(runs.read_jsonl(out_dir / "candidates.jsonl")) == 1


def test_native_candidates_and_discover_respect_the_sweep_lock(requests_log, tmp_path):
    run_id = _new_run()
    source = tmp_path / "source.jsonl"
    runs.write_jsonl(source, [_SEARCH_ROW])
    offline_cli = (
        "import sys; import httpx; from ultron.cli import main; "
        "from ultron.stages.http_factory import set_test_overrides; "
        "set_test_overrides(transport=httpx.MockTransport(lambda request: httpx.Response(404)), "
        "resolver=lambda host, port: ['93.184.216.34'], sleep=lambda seconds: None, min_interval_per_host=0); "
        "sys.exit(main(sys.argv[1:]))"
    )
    with closing(open_file_lock(runs.run_dir(run_id) / ".sweep.lock", exclusive=True)):
        for argv in (["candidates", "add", "--run", run_id, "--from", str(source)],
                     ["discover", "ats", "--run", run_id]):
            result = subprocess.run(
                [sys.executable, "-c", offline_cli, *argv],
                capture_output=True, check=False, timeout=15,
            )
            assert result.returncode != 0, result.stdout
            assert json.loads(result.stdout)["error"] == "sweep_running"

    assert not (runs.run_dir(run_id) / "candidates.jsonl").exists()
    assert not requests_log


@pytest.mark.parametrize(("interrupted", "adds_candidate"), [
    (False, False), (True, False), (False, True), (True, True),
])
def test_sweep_recovers_feed_demand_after_standalone_legacy_stages(
    requests_log, interrupted, adds_candidate, monkeypatch,
):
    from ultron.stages import discover
    from ultron.stages.discover import DEMAND_BOARDS_FILE, discover_ats
    from ultron.stages.fetch import fetch

    run_id = _new_run()
    path = runs.run_dir(run_id)
    url = "https://boards.greenhouse.io/acme/jobs/4012345"
    new_url = "https://boards.greenhouse.io/acme/jobs/4012346"
    board_grows = False
    board_requests = []

    def handler(request):
        requests_log.append(str(request.url))
        if str(request.url) in {url, new_url}:
            return httpx.Response(200, text=PAGE)
        if request.url.path in {"/v1/boards/acme/jobs/4012345", "/v1/boards/acme/jobs/4012346"}:
            return httpx.Response(200, json={})  # Exercise the supported page fallback.
        assert request.url.path == "/v1/boards/acme/jobs"
        board_requests.append(str(request.url))
        postings = [{
            "id": 4012345, "title": "Senior ML Engineer", "absolute_url": url, "location": {"name": "Remote - Spain"},
        }]
        if board_grows:
            postings.append({**postings[0], "id": 4012346, "absolute_url": new_url})
        return httpx.Response(200, json={"jobs": postings})

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    runs.write_jsonl(path / "candidates.jsonl", [{
        "query_id": "feed:remotive", "query": "", "source_url": url, "normalized_url": url,
        "domain": "boards.greenhouse.io", "source_type": "feed:remotive", "source_key": "feed:remotive",
        "ats_title": "Senior ML Engineer",
    }])
    runs.mark_stage(run_id, "discover_feeds")
    assert fetch(run_id)["fetched"] == 1
    [posting] = runs.read_jsonl(path / "postings.jsonl")
    assert posting["candidate"]["source_type"] == "feed:remotive"
    assert posting["job"]["apply_url"] == url

    # These standalone commands predate saved sweep digests and demand snapshots.
    assert discover_ats(run_id)["demand_boards"] == 1
    (path / DEMAND_BOARDS_FILE).unlink()
    assert not (path / SWEEP_STATE_FILE).exists()
    assert all(row["source_type"] == "ats_api" for row in runs.read_jsonl(path / "candidates.jsonl"))

    evaluations = path / "evaluations.jsonl"
    runs.write_jsonl(evaluations, [{"identity_key": "existing", "evaluation": {}}])
    board_grows = adds_candidate
    requests_log.clear()
    board_requests.clear()
    if interrupted:
        def stop_after_saving_demand(*_args, **_kwargs):
            assert (path / DEMAND_BOARDS_FILE).is_file()
            raise RuntimeError("synthetic stop before the board request")

        with monkeypatch.context() as patch:
            patch.setattr(discover, "_sweep_selected", stop_after_saving_demand)
            with pytest.raises(RuntimeError, match="synthetic stop"):
                sweep_run(run_id)
        assert requests_log == []

    recovered = sweep_run(run_id)
    assert recovered["stages"]["discover"]["demand_boards"] == 1
    assert len(board_requests) == 1
    assert runs.read_jsonl(path / DEMAND_BOARDS_FILE) == [{"board": "greenhouse:acme"}]
    if adds_candidate:
        assert new_url in {row["job"]["apply_url"] for row in runs.read_jsonl(path / "postings.jsonl")}
        assert recovered["stages"]["fetch"]["evaluations_cleared"] == 1
        assert not evaluations.exists()
    else:
        assert requests_log == board_requests
        assert evaluations.is_file()

    requests_log.clear()
    assert sweep_run(run_id)["ran"] == []
    assert requests_log == []


@pytest.mark.parametrize("recorded_digest", [True, False])
def test_sweep_backfills_reported_demand_without_spending_discovery_budget(requests_log, recorded_digest):
    from ultron.stages.discover import BOARD_REPORT_FILE, DEMAND_BOARDS_FILE

    run_id = _new_run()
    sweep_run(run_id)
    path = runs.run_dir(run_id)
    board = "greenhouse:acme"
    reports = runs.read_jsonl(path / BOARD_REPORT_FILE)
    assert reports[0]["seed_key"] == board and reports[0]["matched"] > 0
    reports[0]["group"] = "demand"
    runs.write_jsonl(path / BOARD_REPORT_FILE, reports)
    (path / DEMAND_BOARDS_FILE).unlink()
    state_path = path / SWEEP_STATE_FILE
    if not recorded_digest:
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state.pop("discover_ats")
        state_path.write_text(json.dumps(state), encoding="utf-8")
    runs.write_jsonl(path / "evaluations.jsonl", [{"identity_key": "existing", "evaluation": {}}])
    watched = ("postings.jsonl", "candidates.jsonl", "evaluations.jsonl", "vendor_budget.json", BOARD_REPORT_FILE)
    before = {filename: (path / filename).read_bytes() for filename in watched}
    requests_log.clear()

    assert sweep_run(run_id)["ran"] == []
    assert runs.read_jsonl(path / DEMAND_BOARDS_FILE) == [{"board": board}]
    assert sweep_run(run_id)["ran"] == []
    assert requests_log == []
    assert {filename: (path / filename).read_bytes() for filename in watched} == before
