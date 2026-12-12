"""The agent toolkit: ``inspect`` dossiers and ``shortlist save`` (specification 31), with a mocked network."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from toolkit_helpers import AGGREGATOR, DEAD_AGGREGATOR, EMPLOYER, POSTING, handler
from toolkit_helpers import EMPLOYER_PAGE as EMPLOYER_PAGE_HTML

from ultron import seeds
from ultron.cli import main
from ultron.core import presets
from ultron.exports import web_data
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import dossier, gather_session, inspect, shortlist

SLUG = profiles.EXAMPLE_SLUG
GONE = "https://careers.example.org/jobs/closed-role"
BOARD = "https://boards.greenhouse.io/acme"


@pytest.fixture(autouse=True)
def _offline(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    profiles.install_example()


def _by_url(result: dict) -> dict[str, dict]:
    return {d.get("found_at") or d.get("url"): d for d in result["dossiers"] if d.get("url")}


def test_inspect_reads_every_kind_of_url():
    result = inspect.inspect_jobs(SLUG, [POSTING, EMPLOYER, AGGREGATOR, DEAD_AGGREGATOR, GONE, "ftp://example.org/x"],
                                  show_all=True)
    found = _by_url(result)
    posting = {d["id"]: d for d in result["dossiers"] if "id" in d}["greenhouse:acme:4012345"]  # one dossier per posting
    assert posting["status"] == "open" and posting["url"] == POSTING
    assert posting["memory"] == "new" and "hint" not in posting
    assert len(posting["role_excerpt"]) <= dossier.ROLE_EXCERPT
    assert len(posting["geo_excerpt"]) <= dossier.GEO_EXCERPT
    assert found[EMPLOYER]["status"] == "open" and found[EMPLOYER]["company"]
    assert AGGREGATOR in found or posting.get("found_at") in (None, AGGREGATOR)  # followed to the employer posting
    assert found[DEAD_AGGREGATOR]["status"] == "unresolved_aggregator"
    assert found[GONE]["status"] == "closed"
    assert found["ftp://example.org/x"]["status"] == "rejected"
    assert result["dossiers"][0]["status"] == "open" and result["requests"] > 0
    cached = inspect.cached_postings(SLUG)
    assert cached["greenhouse:acme:4012345"]["job"]["title"]


def test_inspect_detail_gives_a_longer_excerpt():
    short = _by_url(inspect.inspect_jobs(SLUG, [EMPLOYER]))[EMPLOYER]["role_excerpt"]
    long = _by_url(inspect.inspect_jobs(SLUG, [EMPLOYER], detail=True))[EMPLOYER]["role_excerpt"]
    assert len(long) >= len(short) and len(long) <= dossier.DETAIL_ROLE_EXCERPT


def test_inspect_lists_matching_postings_of_boards_and_companies():
    result = inspect.inspect_jobs(SLUG, [BOARD])
    listed = [d for d in result["dossiers"] if d["status"] == "listed"]
    assert listed and all(d["board"] == "greenhouse:acme" for d in listed)
    assert all(d["memory"] == "new" for d in listed)
    company = inspect.inspect_jobs(SLUG, [], ["Acme"])["dossiers"]
    assert company and company[0]["company"] == "Acme" and company[0]["board"] == "greenhouse:acme"


def test_inspect_reports_a_company_without_a_board():
    result = inspect.inspect_jobs(SLUG, [], ["Nonexistent Widgets"])
    assert result["dossiers"] == [] and result["companies_without_matches"] == [
        {"company": "Nonexistent Widgets", "status": "no_board"}]


def test_board_urls_are_told_from_postings():
    assert inspect.is_board_url(BOARD) and not inspect.is_board_url(POSTING)
    assert not inspect.is_board_url(EMPLOYER)


def test_save_shortlist_from_inspected_ids(capsys):
    inspect.inspect_jobs(SLUG, [POSTING])
    rows = [
        {"id": "greenhouse:acme:4012345", "verdict": "keep", "priority": 1, "remote_policy": "remote_spain"},
        {"url": EMPLOYER, "verdict": "unsure", "title": "Senior ML Engineer", "company": "Example Org", "priority": 2},
        {"url": GONE, "verdict": "discard", "discard_reason": "closed"},
        {"url": POSTING + "9", "verdict": "keep"},  # no title or company: invalid
    ]
    out = shortlist.save_shortlist(SLUG, rows)
    assert out["saved"] == {"keep": 1, "unsure": 1, "discard": 1}
    assert [row["outcome"] for row in out["not_saved"]] == ["invalid"]
    results = json.loads(Path(out["outputs"]["results_json"]).read_text(encoding="utf-8"))["rows"]
    assert [r["found_by"] for r in results] == ["agent_verified"] * 2
    assert results[0]["title"] and results[0]["company"] and results[0]["priority"] == 1  # filled from the cache
    assert main(["watchlist", "list", "--profile", SLUG]) == 0
    watched = json.loads(capsys.readouterr().out)["watched"]
    assert [w["seed_key"] for w in watched] == ["greenhouse:acme"]

    again = inspect.inspect_jobs(SLUG, [POSTING, GONE])
    flags = {d["url"]: d.get("memory") for d in again["dossiers"]}
    assert flags[POSTING] == "seen"


def test_save_shortlist_needs_rows():
    with pytest.raises(shortlist.EmptyShortlist):
        shortlist.save_shortlist(SLUG, [])


def test_cli_inspect_and_save(tmp_path, capsys):
    source = tmp_path / "urls.txt"
    source.write_text(f"# finds\n{POSTING}\n" + json.dumps({"company": "Acme"}) + "\n", encoding="utf-8")
    assert main(["inspect", "--profile", SLUG, "--from", str(source)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["status"].get("open") == 1 and out["status"].get("listed")
    rows = tmp_path / "shortlist.jsonl"
    rows.write_text(json.dumps({"id": "greenhouse:acme:4012345", "verdict": "keep"}) + "\n", encoding="utf-8")
    assert main(["shortlist", "save", "--profile", SLUG, "--from", str(rows)]) == 0
    assert json.loads(capsys.readouterr().out)["roles"] == 1


@pytest.mark.parametrize("args, error", [
    (["inspect", "--profile", SLUG], "usage"),
    (["inspect", "--profile", "missing-profile", "--url", POSTING], "profile_not_found"),
    (["inspect", "--profile", SLUG, "--url", POSTING, "--preset", "nope"], "unknown_preset"),
    (["inspect", "--profile", SLUG, "--from", "missing-file.txt"], "invalid_input"),
])
def test_cli_inspect_errors(capsys, args, error):
    assert main(args) != 0
    assert json.loads(capsys.readouterr().out)["error"] == error


def test_cli_save_errors(tmp_path, capsys):
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    assert main(["shortlist", "save", "--profile", SLUG, "--from", str(empty)]) != 0
    assert json.loads(capsys.readouterr().out)["error"] == "usage"
    assert main(["shortlist", "save", "--profile", SLUG, "--from", str(tmp_path / "none.jsonl")]) != 0




def test_board_homes_are_told_from_slug_only_postings():
    assert inspect.is_board_url("https://acme.homerun.co/") and inspect.is_board_url("https://acme.homerun.co")
    assert not inspect.is_board_url("https://acme.homerun.co/senior-engineer")
    assert inspect.is_board_url("https://jobs.lever.co/acme") and inspect.is_board_url("https://boards.greenhouse.io/acme/")


def test_redirected_postings_use_the_identity_saving_records():
    moved = "https://careers.example.org/jobs/moved"

    def redirecting(request):
        if str(request.url) == moved:
            return httpx.Response(302, headers={"Location": POSTING})
        return handler(request)
    http_factory.set_test_overrides(transport=httpx.MockTransport(redirecting), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    (found,) = inspect.inspect_jobs(SLUG, [moved])["dossiers"]
    assert found["id"] == "greenhouse:acme:4012345" and found["found_at"] == moved
    shortlist.save_shortlist(SLUG, [{"id": found["id"], "verdict": "discard"}])
    (again,) = inspect.inspect_jobs(SLUG, [moved])["dossiers"]
    assert again["memory"] == "rejected"


def test_cache_survives_unicode_line_separators():
    folder = inspect.home.ultron_home() / gather_session.CACHE_DIR / SLUG
    folder.mkdir(parents=True)
    row = {"identity_key": "k", "status": "open", "job": {"title": "Aâ€¨B\u0085C", "apply_url": EMPLOYER}}
    (folder / inspect.CACHE_FILE).write_text(json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
    assert inspect.cached_postings(SLUG)["k"]["job"]["title"] == "Aâ€¨B\u0085C"


def test_rows_over_the_cap_are_reported(monkeypatch):
    monkeypatch.setattr(shortlist, "MAX_ROWS", 1)
    out = shortlist.save_shortlist(SLUG, [
        {"url": EMPLOYER, "verdict": "keep", "title": "ML", "company": "Example Org"},
        {"url": POSTING, "verdict": "keep", "title": "DS", "company": "Acme"},
    ])
    assert out["saved"]["keep"] == 1 and out["not_saved"] == [
        {"row": 2, "outcome": "over_limit", "reason": "only the first 1 rows are saved per call"}]


def test_vendor_board_homes_are_boards():
    assert inspect.is_board_url("https://api.occupop.com/api/jobs-frame/abc123token")
    assert inspect.is_board_url("https://acme.taleo.net/careersection/2/jobsearch.ftl")


def _serve(pages: dict[str, str]):
    def serving(request):
        if str(request.url) in pages:
            return httpx.Response(200, text=pages[str(request.url)])
        return handler(request)
    http_factory.set_test_overrides(transport=httpx.MockTransport(serving), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)


def test_a_page_canonical_never_claims_another_postings_identity():
    spoof = "https://careers.example.org/jobs/spoof"
    page = EMPLOYER_PAGE_HTML.replace("<head>", f'<head><link rel="canonical" href="{POSTING}">')
    _serve({spoof: page})
    (found,) = inspect.inspect_jobs(SLUG, [spoof])["dossiers"]
    assert found["id"] == "url://careers.example.org/jobs/spoof" and found["url"] == spoof
    shortlist.save_shortlist(SLUG, [{"id": found["id"], "verdict": "discard"}])
    legit = inspect.inspect_jobs(SLUG, [POSTING])["dossiers"][0]
    assert legit["id"] == "greenhouse:acme:4012345" and legit["memory"] == "new"


def test_a_board_posting_on_a_custom_domain_keeps_its_board_identity():
    custom = "https://jobs.example.org/o/senior-ml-engineer"
    folder = inspect.home.ultron_home() / gather_session.CACHE_DIR / SLUG
    folder.mkdir(parents=True)
    listed = {"identity_key": "recruitee:exampleorg:senior-ml-engineer", "status": "listed", "url": custom,
              "source_type": "ats_api", "source_key": "recruitee:exampleorg",
              "job": {"apply_url": custom, "title": "Senior ML Engineer", "company": "Example Org", "location": ""}}
    (folder / inspect.CACHE_FILE).write_text(json.dumps(listed) + "\n", encoding="utf-8")
    _serve({custom: EMPLOYER_PAGE_HTML})
    (found,) = inspect.inspect_jobs(SLUG, [custom])["dossiers"]
    assert found["id"] == listed["identity_key"]
    out = shortlist.save_shortlist(SLUG, [{"id": found["id"], "verdict": "discard"}])
    assert out["saved"]["discard"] == 1
    assert inspect.inspect_jobs(SLUG, [custom])["dossiers"][0]["memory"] == "rejected"


def test_a_kept_custom_domain_posting_records_its_board_identity(capsys):
    custom = "https://jobs.example.org/o/senior-ml-engineer"
    folder = inspect.home.ultron_home() / gather_session.CACHE_DIR / SLUG
    folder.mkdir(parents=True)
    listed = {"identity_key": "recruitee:exampleorg:senior-ml-engineer", "status": "listed", "url": custom,
              "source_type": "ats_api", "source_key": "recruitee:exampleorg",
              "job": {"apply_url": custom, "title": "Senior ML Engineer", "company": "Example Org", "location": ""}}
    (folder / inspect.CACHE_FILE).write_text(json.dumps(listed) + "\n", encoding="utf-8")
    out = shortlist.save_shortlist(SLUG, [{"id": listed["identity_key"], "verdict": "keep"}])
    (row,) = json.loads(Path(out["outputs"]["results_json"]).read_text(encoding="utf-8"))["rows"]
    assert row["source_key"] == "recruitee:exampleorg"
    from contextlib import closing

    from ultron.storage import ledger
    with closing(ledger.connect()) as conn:
        keys = {key for (key,) in conn.execute("SELECT identity_key FROM jobs")}
    assert listed["identity_key"] in keys
    assert main(["watchlist", "list", "--profile", SLUG]) == 0
    assert [w["seed_key"] for w in json.loads(capsys.readouterr().out)["watched"]] == ["recruitee:exampleorg"]


def test_a_saved_shortlist_exports_the_first_observation():
    out = shortlist.save_shortlist(SLUG, [{"url": EMPLOYER, "verdict": "keep", "title": "ML", "company": "Example Org"}])
    (row,) = json.loads(Path(out["outputs"]["results_json"]).read_text(encoding="utf-8"))["rows"]
    assert row["first_seen"]



@pytest.mark.parametrize(("verified", "overrides", "date", "salary"), [
    (True, {}, "2026-02-28", "EUR 80,000\u2013110,000 / year"),
    (False, {}, None, "EUR 80,000\u2013110,000 / year"),
    (False, {"published_at": "2026-03-01", "salary": "EUR 95,000 / year"}, "2026-03-01", "EUR 95,000 / year"),
    (True, {"published_at": "2026-02-30", "salary": "\x00"}, None, ""),
])
def test_save_shortlist_propagates_disclosed_salary_and_date(verified, overrides, date, salary):
    identity = "greenhouse:acme:4012345"
    inspect.cache_postings(SLUG, [{
        "identity_key": identity, "url": POSTING, "source_key": "greenhouse:acme",
        "job": {"title": "Backend engineer", "company": "Acme", "posting_date": "2026-02-28",
                "posting_date_verified": verified, "body_text": "Salary: EUR 80,000 to 110,000 per year"},
    }])
    result = shortlist.save_shortlist(SLUG, [{"id": identity, "verdict": "keep", **overrides}])
    [row] = json.loads(Path(result["outputs"]["results_json"]).read_text(encoding="utf-8"))["rows"]
    assert row["salary"] == salary
    assert row["published_at"] == date
    assert row["unverified_date"] == ("2026-02-28" if not verified and not overrides else None)


def test_inspect_jsonl_preserves_a_unicode_separator_in_company(tmp_path, monkeypatch):
    from ultron.commands import toolkit

    records = [{"company": "North\u2028Labs"}, {"company": "South Labs"}]
    source = tmp_path / "inputs.jsonl"
    source.write_text("# Companies\n" + "\n".join(json.dumps(row, ensure_ascii=False) for row in records), encoding="utf-8")
    captured = []

    def inspect_stub(profile, urls, companies, **kwargs):
        captured.extend(companies)
        return {}

    monkeypatch.setattr(toolkit, "inspect_jobs", inspect_stub)
    assert main(["inspect", "--profile", SLUG, "--from", str(source)]) == 0
    assert captured == [row["company"] for row in records]



def test_board_first_published_survives_save_by_id():
    from ultron.core.ats.clients.base import AtsPosting
    from ultron.core.models import AtsBoardSeed
    from ultron.storage import runs
    from ultron.toolkit import boards

    seed = AtsBoardSeed(seed_id="greenhouse:acme", company="Acme", ats="greenhouse", board_identifier="acme")
    date = "2026-11-20T10:00:00Z"
    postings = [
        AtsPosting(title=title, apply_url=f"https://boards.greenhouse.io/acme/jobs/{index}",
                   description="Build machine learning systems.", raw_payload=payload)
        for index, title, payload in (
            (91, "Machine Learning Engineer", {"first_published": date}),
            (92, "Data Scientist", {"updated_at": date}),
        )
    ]
    for posting in postings:
        job = boards.board_job(seed, posting)
        identity = "greenhouse:acme:" + job.apply_url.rsplit("/", 1)[1]
        row = {"identity_key": identity, "status": "open", "url": job.apply_url,
               "source_key": seed.seed_id, "source_type": "ats_api", "job": job.model_dump(mode="json")}
        inspect.cache_postings(SLUG, [row])
    result = shortlist.save_shortlist(SLUG, [{"id": f"greenhouse:acme:{i}", "verdict": "keep"} for i in (91, 92)])
    rows = json.loads((runs.run_dir(result["run_id"]) / "results.json").read_text(encoding="utf-8"))["rows"]
    by_title = {row["title"]: row for row in rows}
    assert by_title["Machine Learning Engineer"]["published_at"] == "2026-11-20"
    assert not by_title["Data Scientist"]["published_at"]



def test_remote_shortlist_keeps_separately_verified_board_postings():
    from ultron.storage import runs

    urls = [f"https://boards.greenhouse.io/acme/jobs/{index}" for index in (91, 92)]
    ids = [f"greenhouse:acme:{index}" for index in (91, 92)]
    inspect.cache_postings(SLUG, [
        {"identity_key": identity, "status": "open", "url": url, "source_key": "greenhouse:acme",
         "source_type": "ats_api", "job": {"apply_url": url, "title": "ML Engineer", "company": "Acme", "location": city}}
        for identity, url, city in zip(ids, urls, ("Madrid", "Paris"), strict=True)
    ])
    result = shortlist.save_shortlist(SLUG, [{"id": identity, "verdict": "keep"} for identity in ids])
    rows = json.loads((runs.run_dir(result["run_id"]) / "results.json").read_text(encoding="utf-8"))["rows"]
    assert {row["apply_url"] for row in rows} == set(urls)



def test_failed_shortlist_report_does_not_record_scout_verdict(monkeypatch):
    from contextlib import closing

    from ultron.stages import scout_finalize
    from ultron.storage import ledger

    def fail(*args, **kwargs):
        raise OSError("report unavailable")

    monkeypatch.setattr(scout_finalize, "write_outputs", fail)
    with pytest.raises(OSError, match="report unavailable"):
        shortlist.save_shortlist(SLUG, [{"url": POSTING, "title": "ML Engineer", "company": "Acme", "verdict": "keep"}])
    with closing(ledger.connect()) as conn:
        assert conn.execute("SELECT COUNT(*) FROM scout_verdicts").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM job_occurrences").fetchone()[0] == 0


def test_empty_verified_shortlist_keeps_the_previous_report_without_leaving_a_run():
    from ultron.storage import runs

    previous = shortlist.save_shortlist(SLUG, [
        {"url": POSTING, "title": "ML Engineer", "company": "Acme", "verdict": "keep"}
    ])
    report_path = runs.run_dir(previous["run_id"]) / "results.json"
    prior = report_path.read_bytes()
    previous_runs = runs.list_runs()
    result = shortlist.save_shortlist(SLUG, [{"id": "missing", "verdict": "keep"}])
    assert result["run_id"] is None and result["outputs"] == {}
    assert result["not_saved"] and runs.list_runs() == previous_runs
    assert report_path.read_bytes() == prior


def test_shortlist_publishes_gather_coverage_and_all_agent_discards():
    meta = {
        "web_search": {"provider": "searxng", "queries_run": 7, "unique_urls": 45},
        "sources": {"boards": {"queried": 40, "watched": 18, "inventory": 22},
                    "feed-a": {"status": "cached", "results": 3}, "watch": {"status": "ok", "results": 5}},
        "inspected": {"open": 65, "skipped_memory": 9},
        "returned": 60,
    }
    rows = [
        {"url": f"https://acme.example/jobs/{n}", "company": "Acme", "title": f"Role {n}",
         "verdict": "keep" if n < 6 else "unsure" if n < 10 else "discard",
         "discard_reason": "Wrong geography",
         **({"discard_category": "ineligible_location"} if n == 10 else {})}
        for n in range(60)
    ]
    verified = [{"id": f"url://acme.example/jobs/{n}"} for n in range(60)]
    gather_session.save_gather_metadata(SLUG, meta, verified)
    result = shortlist.save_shortlist(SLUG, rows)
    assert result["saved"] == {"keep": 6, "unsure": 4, "discard": 50}
    assert result["discarded"] == 50 and result["verified_finds"] == 10
    assert result["coverage"] == {
        "mode": "scout", "preset": presets.DEFAULT_PRESET, "web_search": meta["web_search"], "boards": meta["sources"]["boards"],
        "feeds_checked": 1, "feeds_matched": 3, "dossiers_opened": 65, "skipped_memory": 9, "judged": 60,
    }
    assert {item["id"] for item in result["next_actions"]} == {
        "web_viewer", "export_xlsx", "export_html", "tailor_cv", "cover_letter", "full_sweep",
    }
    run_path = Path(result["outputs"]["results_json"]).parent
    assert json.loads((run_path / "gather_meta.json").read_text(encoding="utf-8")) == meta
    report = json.loads((run_path / "results.json").read_text(encoding="utf-8"))
    assert report["summary"]["ats_pages_opened"] == 65
    assert report["summary"]["discard_counts"] == {"agent_discard": 49, "ineligible_location": 1}
    discards = [json.loads(row) for row in (run_path / "finalize_discards.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(discards) == 50 and all(row["stage"] == "scout" for row in discards)
    assert discards[0]["detail"] == "Wrong geography"
    runs = web_data.build_ledger_snapshot()["runs"]
    entry, = [entry for entry in runs if entry["run_id"] == result["run_id"]]
    assert entry["ats_pages_opened"] == 65 and sum(entry["discard_counts"].values()) == 50
    subsequent = shortlist.save_shortlist(SLUG, rows[:1])
    assert subsequent["coverage"]["web_search"] is None and subsequent["coverage"]["dossiers_opened"] == 1


def test_unrelated_shortlist_does_not_inherit_abandoned_gather():
    gather_session.save_gather_metadata(SLUG, {"web_search": {}, "sources": {}, "inspected": {"open": 20}},
                                 [{"id": "url://acme.example/jobs/previous"}])
    result = shortlist.save_shortlist(SLUG, [
        {"url": "https://acme.example/jobs/new", "company": "Acme", "title": "New", "verdict": "keep"},
    ])
    assert result["coverage"]["dossiers_opened"] == 1
    assert result["coverage"]["web_search"] is None
    assert not gather_session.gather_metadata_path(SLUG).exists()


def test_inspect_uses_one_sap_page_reader_for_known_host(monkeypatch):
    host = "jobs.example.net"
    urls = [f"https://{host}/job/engineer/{job_id}" for job_id in (101, 102)]
    readers, checked = [], []

    class Reader:
        known_hosts = frozenset({host})

        def request(self, board, url, _client):
            checked.append((board, url))
            return url, EMPLOYER_PAGE_HTML

    def make_reader():
        reader = Reader()
        readers.append(reader)
        return reader

    monkeypatch.setattr(inspect, "successfactors_pages_for_inventory", make_reader)
    results = inspect.inspect_jobs(SLUG, urls, show_all=True)
    assert len(readers) == 1
    assert checked == [(host, url) for url in urls]
    assert results["requests"] == 0
    assert {row["url"] for row in results["dossiers"]} == set(urls)
