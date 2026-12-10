"""The interactive CLI request budget across separate command invocations."""

import json
import os
from pathlib import Path

import httpx
import pytest
from toolkit_helpers import EMPLOYER, offline

from ultron.cli import main
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.infra.http_errors import HostBlocked, RequestBudgetExceeded
from ultron.profiles.store import EXAMPLE_SLUG
from ultron.stages import http_factory
from ultron.toolkit import gather
from ultron.toolkit.inspect import gather_metadata_path
from ultron.toolkit.search import SourceDiscovery
from ultron.toolkit.search_budget import IDLE_SECONDS, SearchBudgetError, cli_search_budget

BLOCKED_URL = "https://apply.workable.com/acme/j/0123456789/"
SLUG = EXAMPLE_SLUG


@pytest.mark.parametrize("status", [403, 429])
def test_cli_remembers_first_block_and_resets_after_successful_save(tmp_path, monkeypatch, capsys, status):
    offline(tmp_path, monkeypatch)
    requests = []

    def transport(request):
        requests.append(str(request.url))
        return httpx.Response(status, headers={"Retry-After": "120"})

    http_factory.set_test_overrides(transport=httpx.MockTransport(transport))
    hit = SearchHit("Senior ML Engineer", BLOCKED_URL, "", "query", "ddg_html")
    monkeypatch.setattr(gather, "search_web", lambda *a, **k: WebSearchResult("ok", "ddg_html", 1, 1, (hit,)))
    monkeypatch.setattr(gather, "discover_sources", lambda *a, **k: SourceDiscovery([], [], {}, set()))
    args = ["gather", "--profile", SLUG, "--web-provider", "ddg_html"]
    assert main(args + ["--new-search"]) == 0
    first = json.loads(capsys.readouterr().out)
    block = first["search_budget"]["blocked_hosts"]["apply.workable.com"]
    assert block == {"status": status, "method": "GET", "endpoint": "/api/{path}",
                     "host_attempt": 1, "retry_after_seconds": 120.0}
    assert len(requests) == 1 and requests[0].startswith("https://apply.workable.com/api/")

    assert main(["inspect", "--profile", SLUG, "--url", BLOCKED_URL]) == 0
    follow_up = json.loads(capsys.readouterr().out)
    assert follow_up["search_budget"] == first["search_budget"]
    assert main(args + ["--query", "Senior Applied Scientist"]) == 0
    capsys.readouterr()
    assert len(requests) == 1

    rows = tmp_path / "rows.jsonl"
    rows.write_text('{"verdict":"keep"}', encoding="utf-8")
    save = ["shortlist", "save", "--profile", SLUG, "--from", str(rows)]
    assert main(save) == 0
    assert json.loads(capsys.readouterr().out)["run_id"] is None
    assert main(args) == 0
    capsys.readouterr()
    assert len(requests) == 1

    rows.write_text(json.dumps({"url": EMPLOYER, "company": "Acme", "title": "ML Engineer", "verdict": "keep"}),
                    encoding="utf-8")
    assert main(save) == 0
    assert json.loads(capsys.readouterr().out)["run_id"]
    assert main(args) == 0
    assert len(requests) == 2


def test_profile_budget_preserves_caps_and_counters_until_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    with cli_search_budget(SLUG, "balanced") as (budget, state):
        for _ in range(budget.max_requests_per_host):
            budget.charge_host("board.example")
        budget.charge("workday")
        budget.record("workday", 429)
        budget.block_host("board.example", "POST", "https://board.example/wday/cxs/private?q=secret", 429, None)
    with cli_search_budget(SLUG, "balanced") as (budget, _):
        assert budget.requests == {"workday": 1} and budget.strikes("workday") == 1
        assert budget.host_blocks["board.example"]["endpoint"] == "/wday/cxs/{path}"
        assert "secret" not in state.read_text(encoding="utf-8")
        with pytest.raises(HostBlocked):
            budget.check_host("board.example")
        budget.max_requests_per_host = 1
        budget.charge_host("other.example")
        with pytest.raises(RequestBudgetExceeded):
            budget.charge_host("other.example")
    with cli_search_budget("different-profile", "balanced") as (budget, _):
        assert not budget.requests and not budget.host_blocks

    stale = Path(state).stat().st_mtime - IDLE_SECONDS - 10
    os.utime(state, (stale, stale))
    with cli_search_budget(SLUG, "balanced") as (budget, _):
        assert not budget.requests and not budget.host_blocks


def test_invalid_budget_returns_controlled_error_and_can_be_reset(tmp_path, monkeypatch, capsys):
    offline(tmp_path, monkeypatch)
    with cli_search_budget(SLUG, "balanced") as (_, state):
        state.write_text("[]", encoding="utf-8")
    assert main(["inspect", "--profile", SLUG, "--url", BLOCKED_URL]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "search_budget_unavailable"
    with cli_search_budget(SLUG, "balanced", new_search=True) as (budget, _):
        assert not budget.requests
    with pytest.raises(SearchBudgetError, match="valid profile"), cli_search_budget("../escape", "balanced"):
        pytest.fail("unsafe profile used")


def test_overlapping_cli_budget_cannot_restart_the_same_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    from ultron.infra.file_lock import open_file_lock
    from ultron.toolkit import search_budget

    monkeypatch.setattr(search_budget, "open_file_lock",
                        lambda path, *, exclusive: open_file_lock(path, exclusive=exclusive, timeout=0))
    with cli_search_budget(SLUG, "balanced") as (first, _):
        first.charge("workday")
        with (
            pytest.raises(SearchBudgetError, match="lock or update"),
            cli_search_budget(SLUG, "balanced", new_search=True),
        ):
            pytest.fail("concurrent budget holder")
    with cli_search_budget(SLUG, "balanced") as (budget, _):
        assert budget.requests == {"workday": 1}


def test_gated_new_search_keeps_previous_budget_and_gather_metadata(tmp_path, monkeypatch, capsys):
    offline(tmp_path, monkeypatch)
    with cli_search_budget(SLUG, "balanced") as (budget, state):
        budget.charge("workday")
    previous_budget = state.read_text(encoding="utf-8")
    metadata = gather_metadata_path(SLUG)
    metadata.parent.mkdir(parents=True, exist_ok=True)
    metadata.write_text('{"previous": true}', encoding="utf-8")
    monkeypatch.setattr(gather, "prepare_search", lambda: {"json_healthy": False, "reason": "docker_missing"})
    assert main(["gather", "--profile", SLUG, "--new-search"]) == 2
    assert json.loads(capsys.readouterr().out)["error"] == "searxng_unavailable"
    assert state.read_text(encoding="utf-8") == previous_budget
    assert metadata.read_text(encoding="utf-8") == '{"previous": true}'


def test_successful_new_search_without_requests_resets_budget(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    with cli_search_budget(SLUG, "balanced") as (budget, state):
        budget.charge("workday")
    with cli_search_budget(SLUG, "balanced", new_search=True) as (budget, _):
        assert budget.requests == {}
    assert json.loads(state.read_text(encoding="utf-8"))["requests"] == {}


def _fail_after_request(budget):
    budget.charge("greenhouse")
    raise RuntimeError("command failed after a request")


def test_failed_new_search_keeps_the_requests_it_made(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    with cli_search_budget(SLUG, "balanced") as (budget, _):
        budget.charge("workday")
    with pytest.raises(RuntimeError), cli_search_budget(SLUG, "balanced", new_search=True) as (budget, _):
        _fail_after_request(budget)
    with cli_search_budget(SLUG, "balanced") as (budget, _):
        assert budget.requests == {"greenhouse": 1}


@pytest.mark.parametrize("error", [PermissionError("output locked"), FileNotFoundError("gone")])
def test_command_errors_inside_the_budget_are_not_reported_as_budget_errors(tmp_path, monkeypatch, error):
    import sqlite3

    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))
    with pytest.raises(type(error)), cli_search_budget(SLUG, "balanced"):
        raise error
    with pytest.raises(sqlite3.OperationalError), cli_search_budget(SLUG, "balanced", new_search=True):
        raise sqlite3.OperationalError("database is locked")
    with cli_search_budget(SLUG, "balanced") as (budget, _):  # the lock was released
        assert not budget.requests


def test_budget_state_write_failure_is_a_budget_error(tmp_path, monkeypatch):
    monkeypatch.setenv("ULTRON_HOME", str(tmp_path))

    def refuse(*_args):
        raise PermissionError("read-only")

    monkeypatch.setattr("ultron.toolkit.search_budget.atomic_write_text", refuse)
    with pytest.raises(SearchBudgetError), cli_search_budget(SLUG, "balanced") as (budget, _):
        budget.charge("workday")
