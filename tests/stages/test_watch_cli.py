"""``ultron watch`` and ``ultron watchlist`` from the command line, with a mocked network."""

from __future__ import annotations

import json
from contextlib import closing

import httpx
import pytest
from toolkit_helpers import cli, offline

from ultron.cli import main
from ultron.core.models import AtsBoardSeed
from ultron.exports.web_watch import read_closed_watch
from ultron.infra import home
from ultron.profiles import store as profiles
from ultron.stages import http_factory, watch_boards
from ultron.stages import watch as watch_stage
from ultron.storage import ledger, watchlist


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)


def test_watchlist_rejects_unknown_boards_and_profiles(capsys):
    assert main(["watchlist", "add", "--profile", profiles.EXAMPLE_SLUG, "--board", "nope"]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "invalid_board"
    assert main(["watch", "--profile", "missing-profile"]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "profile_not_found"
    assert main(["watch", "--profile", profiles.EXAMPLE_SLUG, "--preset", "turbo"]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "unknown_preset"


def test_saved_search_runs_the_watch(capsys):
    cli(capsys, "saved-search", "create", "daily", "--profile", profiles.EXAMPLE_SLUG)
    out = cli(capsys, "saved-search", "run", "daily", "--watch")
    assert out["saved_search"] == "daily" and out["boards"] == 0


def test_watch_queries_a_board_outside_the_inventory(capsys):
    cli(capsys, "watchlist", "add", "--profile", profiles.EXAMPLE_SLUG, "--board", "https://boards.greenhouse.io/acme")
    out = cli(capsys, "watch", "--profile", profiles.EXAMPLE_SLUG)
    assert out["boards"] == 1 and out["new_postings"] >= 1
    assert cli(capsys, "watch", "--profile", profiles.EXAMPLE_SLUG)["new_postings"] == 0  # recorded once


@pytest.mark.parametrize("board", ["https://jobs.lever.co/MixedCase", "lever:MixedCase"])
def test_watch_uses_the_original_lever_token_for_boards_outside_inventory(capsys, board):
    slug = profiles.EXAMPLE_SLUG
    requests = []

    def respond(request):
        if request.url.path.startswith("/v0/postings/"):
            requests.append(request.url.path)
        if request.url.path == "/v0/postings/MixedCase":
            return httpx.Response(200, json=[{
                "text": "Senior ML Engineer",
                "hostedUrl": "https://jobs.lever.co/MixedCase/590250cd-e8a4-4aeb-a999-2e6cff591ef2",
                "categories": {"location": "Spain"},
                "workplaceType": "remote",
            }])
        return httpx.Response(404)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(respond), resolver=lambda _host, _port: ["93.184.216.34"],
        sleep=lambda _delay: None, min_interval_per_host=0.0,
    )
    added = cli(capsys, "watchlist", "add", "--profile", slug, "--board", board)
    assert added["add"] == "lever:mixedcase"
    cli(capsys, "watchlist", "add", "--profile", slug, "--board", "lever:mixedcase")
    assert cli(capsys, "watch", "--profile", slug)["boards"] == 1
    assert requests == ["/v0/postings/MixedCase"]
    cli(capsys, "watchlist", "remove", "--profile", slug, "--board", board)
    assert cli(capsys, "watchlist", "list", "--profile", slug)["watched"] == []


def test_explicit_lever_locator_keeps_inventory_metadata(capsys, monkeypatch):
    slug = profiles.EXAMPLE_SLUG
    inventory = AtsBoardSeed(
        seed_id="existing", ats="lever", board_identifier="mixedcase", company="Existing", priority=17,
    )
    monkeypatch.setattr(watch_boards, "load_inventory", lambda _: [inventory])
    cli(capsys, "watchlist", "add", "--profile", slug, "--board", "lever:MixedCase")
    [seed] = watch_boards.watch_seeds({"profile_slug": slug})
    assert seed == inventory.model_copy(update={"board_identifier": "MixedCase"})


def test_v10_watch_rows_and_automatically_watched_boards_recover_lever_case_from_history():
    slug = profiles.EXAMPLE_SLUG
    with closing(ledger.connect()) as conn, conn:
        watchlist.add(conn, slug, "lever:formerboard", "Former board")
        watchlist.remove(conn, slug, "lever:blocked")
        conn.execute("ALTER TABLE watchlist DROP COLUMN board_identifier")
        conn.execute("PRAGMA user_version = 10")
        conn.executemany(
            "INSERT INTO jobs (identity_key, canonical_url, source_key, first_seen, last_seen) VALUES (?, ?, ?, ?, ?)",
            [
                ("k1", "https://jobs.lever.co/FormerBoard/1", "lever:formerboard", "2026-01-01", "2026-01-01"),
                ("k2", "https://jobs.lever.co/OtherBoard/2", "lever:formerboard", "2026-01-02", "2026-01-02"),
                ("k3", "https://jobs.eu.lever.co/HistoryOnly/3", "lever:historyonly", "2026-01-01", "2026-01-01"),
            ],
        )
        conn.executemany(
            "INSERT INTO seed_yield_runs (profile_slug, seed_key, run_id, kept) VALUES (?, ?, 'r1', 1)",
            [(slug, "lever:historyonly"), (slug, "lever:blocked")],
        )
    seeds = watch_boards.watch_seeds({"profile_slug": slug})
    assert [seed.board_identifier for seed in seeds] == ["FormerBoard", "HistoryOnly"]
    with closing(ledger.connect()) as conn:
        assert watchlist.blocked(conn, slug) == {"lever:blocked"}
        assert conn.execute("PRAGMA user_version").fetchone()[0] == ledger.SCHEMA_VERSION


def test_saved_search_watch_applies_overrides(capsys):
    cli(capsys, "saved-search", "create", "tight", "--profile", profiles.EXAMPLE_SLUG,
        "--override", "max_requests_per_host=1")
    cli(capsys, "watchlist", "add", "--profile", profiles.EXAMPLE_SLUG, "--board", "greenhouse:acme")
    out = cli(capsys, "saved-search", "run", "tight", "--watch")
    assert all(item["requests"] <= 1 for item in out["requests_by_domain"])


def test_watchlist_list_and_remove(capsys):
    cli(capsys, "watchlist", "add", "--profile", profiles.EXAMPLE_SLUG, "--board", "greenhouse:acme")
    listed = cli(capsys, "watchlist", "list", "--profile", profiles.EXAMPLE_SLUG)
    assert [w["seed_key"] for w in listed["watched"]] == ["greenhouse:acme"]
    cli(capsys, "watchlist", "remove", "--profile", profiles.EXAMPLE_SLUG, "--board", "greenhouse:acme")
    assert cli(capsys, "watchlist", "list", "--profile", profiles.EXAMPLE_SLUG)["watched"] == []



def test_clean_watch_clears_previous_closure(capsys, monkeypatch):
    slug = profiles.EXAMPLE_SLUG
    folder = home.ultron_home() / "watch"
    url = "https://example.com/jobs/1"
    job = {"canonical_url": url, "identity_key": "key"}
    watch_stage._write_digest(slug, [], "20260101T000000", [
        {"apply_url": url, "title": "Engineer", "company": "Acme"},
    ])
    assert len(read_closed_watch(folder, [job])) == 1
    assert job["is_closed_watch"]
    monkeypatch.setattr(watch_stage, "_role_candidates", lambda *args: ([], []))
    monkeypatch.setattr(watch_stage, "recheck_closed", lambda *args: ([], set()))
    result = cli(capsys, "watch", "--profile", slug)
    assert result["new_postings"] == 0 and result["closed"] == [] and result["digest"] is None
    assert read_closed_watch(folder, [job]) == []
    assert job["is_closed_watch"] is False



def test_incomplete_watch_preserves_only_unconfirmed_closures(capsys, monkeypatch):
    slug = profiles.EXAMPLE_SLUG
    folder = home.ultron_home() / "watch"
    reopened = "https://example.com/jobs/1"
    skipped = "https://example.com/jobs/2"
    watch_stage._write_digest(slug, [], "20260101T000000", [
        {"apply_url": url, "title": "Engineer", "company": "Acme"} for url in (reopened, skipped)
    ])
    monkeypatch.setattr(watch_stage, "_role_candidates", lambda *args: ([], []))
    monkeypatch.setattr(watch_stage, "recheck_closed", lambda *args: ([], {skipped}))
    result = cli(capsys, "watch", "--profile", slug)
    assert result["closed"] == [] and result["digest"] is None
    [alert] = read_closed_watch(folder, [])
    assert alert["url"] == skipped and alert["detected_at"] == "2026-01-01T00:00:00+00:00"


POSTING_READ = "https://boards.greenhouse.io/acme/jobs/4012345"
KEPT_LINK = "https://hico.example/apply/9"


def test_a_closed_kept_link_flags_the_ledger_job_of_the_posting_read():
    from ultron.core.job_identity import canonical_job_identity

    folder = home.ultron_home() / "watch"
    ident = canonical_job_identity(POSTING_READ)
    job = {"canonical_url": ident.canonical_url, "identity_key": ident.identity_key}
    watch_stage._write_digest(profiles.EXAMPLE_SLUG, [], "20260101T000000", [
        {"apply_url": KEPT_LINK, "posting_url": POSTING_READ, "title": "Engineer", "company": "Acme"},
    ])
    [alert] = read_closed_watch(folder, [job])
    assert alert["identity_key"] == ident.identity_key and alert["url"] == KEPT_LINK and job["is_closed_watch"]


def test_recheck_keeps_the_posting_read_beside_a_closed_kept_link(monkeypatch):
    rows = [{"apply_url": KEPT_LINK, "posting_url": POSTING_READ, "title": "A", "company": "Acme"},
            {"apply_url": POSTING_READ, "title": "B", "company": "Acme"}, {"apply_url": ""}]
    monkeypatch.setattr(watch_stage, "latest_shortlist", lambda _slug: rows)
    monkeypatch.setattr(watch_stage, "fetch_posting", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(watch_stage, "posting_status", lambda _result: "closed")
    closed, unconfirmed = watch_stage.recheck_closed(profiles.EXAMPLE_SLUG, client=None)
    assert closed[0]["posting_url"] == POSTING_READ and "posting_url" not in closed[1]
    assert len(closed) == 2 and unconfirmed == set()


def test_recheck_passes_one_sap_guard_and_preserves_only_the_sap_source_key(monkeypatch):
    sap_host = "jobs.example.net"
    sap_posting = f"https://{sap_host}/job/engineer/42"
    sap_board = f"sap_successfactors:{sap_host}"
    rows = [
        {"apply_url": KEPT_LINK, "posting_url": sap_posting, "source_key": sap_board},
        {"apply_url": POSTING_READ, "source_key": "greenhouse:acme"},
    ]
    readers, checked = [], []

    def make_reader():
        reader = object()
        readers.append(reader)
        return reader

    def fake_fetch(candidate, _client, _allowed, *, successfactors_pages):
        checked.append((candidate.normalized_url, candidate.source_type, candidate.source_key, successfactors_pages))

    monkeypatch.setattr(watch_stage, "latest_shortlist", lambda _slug: rows)
    monkeypatch.setattr(watch_stage, "successfactors_pages_for_inventory", make_reader)
    monkeypatch.setattr(watch_stage, "fetch_posting", fake_fetch)
    monkeypatch.setattr(watch_stage, "posting_status", lambda _result: "closed")
    closed, unconfirmed = watch_stage.recheck_closed(profiles.EXAMPLE_SLUG, client=None)
    reader, = readers
    assert checked == [
        (sap_posting, "ats_api", sap_board, reader),
        (POSTING_READ, "web_search", "web_search", reader),
    ]
    assert [row["apply_url"] for row in closed] == [KEPT_LINK, POSTING_READ]
    assert closed[0]["posting_url"] == sap_posting
    assert not unconfirmed
