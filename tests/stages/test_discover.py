from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.core.models import AtsBoardSeed
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.storage import runs

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "ats"


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _seed(ats, board, priority=100):
    return AtsBoardSeed(seed_id=f"{ats}:{board}", company=board.title(), ats=ats, board_identifier=board,
                        priority=priority, profiles=[profiles.EXAMPLE_SLUG])


def _setup(handler, seed_list, *, overrides=None):
    profiles.install_example()
    seeds.add_seeds(seed_list, profile_slug=profiles.EXAMPLE_SLUG)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return runs.new_run(profiles.EXAMPLE_SLUG, "balanced", overrides=overrides)


def _handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    if "greenhouse" in host and "/acme/" in path:
        return httpx.Response(200, content=(FIX / "greenhouse_board.json").read_bytes())
    if host == "api.lever.co" and "/acme" in path:
        return httpx.Response(200, content=(FIX / "lever_board.json").read_bytes())
    return httpx.Response(404)


def test_discover_writes_candidates_and_survives_failing_seed(capsys):
    run_id = _setup(_handler, [_seed("greenhouse", "acme"), _seed("lever", "acme"), _seed("greenhouse", "ghost")])
    assert main(["discover", "ats", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["seeds_failed"] == 1 and out["seeds_queried"] == 3 and out["candidates"] >= 2
    d = runs.run_dir(run_id)
    rows = runs.read_jsonl(d / "candidates.jsonl")
    assert {r["source_key"] for r in rows} == {"greenhouse:acme", "lever:acme"}
    assert all(r["source_type"] == "ats_api" and r["ats_title"] for r in rows)
    errors = runs.read_jsonl(d / "seed_errors.jsonl")
    assert len(errors) == 1 and errors[0]["seed_id"] == "greenhouse:ghost"
    assert "discover_ats" in runs.load_run(run_id)["stages_done"]



@pytest.mark.parametrize("vendor", ["smartrecruiters", "comeet"])
def test_discover_reports_retired_seed_without_using_query_capacity(vendor):
    from ultron.stages.discover import BOARD_REPORT_FILE, SEED_ATTEMPTS_FILE, discover_ats
    from ultron.stages.finalize import finalize

    active = _seed("greenhouse", "acme", priority=100)
    run_id = _setup(_handler, [active], overrides={"max_seeds_per_run": 1})
    path = seeds.auto_seeds_path()
    stored = json.dumps({"seeds": [
        {"ats": vendor, "board_identifier": "old", "company": "Old",
         "priority": 1, "profiles": [profiles.EXAMPLE_SLUG]},
        active.model_dump(mode="json"),
    ]})
    path.write_text(stored, encoding="utf-8")

    result = discover_ats(run_id)
    assert result["requests"] == result["seeds_queried"] == result["seeds_skipped"] == 1
    assert result["seeds_failed"] == 0
    assert [s.ats for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)] == ["greenhouse"]
    assert path.read_text(encoding="utf-8") == stored
    directory = runs.run_dir(run_id)
    assert runs.read_jsonl(directory / SEED_ATTEMPTS_FILE) == [{"seed_key": "greenhouse:acme"}]
    skipped, queried = runs.read_jsonl(directory / BOARD_REPORT_FILE)
    assert skipped == {
        "seed_key": f"{vendor}:old", "company": "Old", "group": "retired",
        "listed": 0, "matched": 0, "cut": 0, "skipped": True, "reason": "vendor_disabled",
    }
    assert queried["seed_key"] == "greenhouse:acme"

    runs.mark_stage(run_id, "fetch")
    runs.mark_stage(run_id, "filter")
    finalize(run_id)
    assert runs.load_run(run_id)["coverage"]["boards_queried"] == 1


def test_discover_applies_prefilter():
    def handler(request):
        return httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Office Manager", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
             "location": {"name": "Madrid"}},
            {"id": 2, "title": "Senior Machine Learning Engineer",
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/2", "location": {"name": "Remote - Spain"}},
        ]})

    run_id = _setup(handler, [_seed("greenhouse", "acme")])
    from ultron.stages.discover import discover_ats

    discover_ats(run_id)
    titles = [r["ats_title"] for r in runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")]
    assert "Office Manager" not in titles and "Senior Machine Learning Engineer" in titles


def test_add_candidates_dedups_and_proposes_seed(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    run_id = _setup(_handler, [_seed("greenhouse", "acme")])
    discover_ats(run_id)
    existing = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")[0]["source_url"]
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": existing, "title": "Dup"},
        {"url": "https://jobs.ashbyhq.com/newco/123", "title": "AI Engineer", "company": "NewCo"},
        {"url": "not a url"},
    ]), encoding="utf-8")
    res = add_candidates(run_id, src)
    assert res == {"added": 1, "duplicates": 1, "rejected": 1, "listings": 0, "blocked": 0, "seed_proposals": 1,
                   "aggregator_listings": 0, "aggregator_companies": []}
    proposals = runs.read_jsonl(runs.run_dir(run_id) / "seed_proposals_from_search.jsonl")
    assert proposals[0]["careers_url"] == "https://jobs.ashbyhq.com/newco/123" and proposals[0]["ats"] == "ashby"
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert any(r["source_type"] == "web_search" for r in rows)


def test_add_candidates_requires_confirmation_for_single_opening_employer_pages(tmp_path, capsys):
    def no_requests(request):
        pytest.fail(f"Candidate ingestion made an HTTP request to {request.url}")

    run_id = _setup(no_requests, [])
    src = tmp_path / "hits.jsonl"
    confirmed = {"posting_confirmed": True, "title": "Mechanical Design Engineer"}
    rows = [
        {"url": "https://employer.example/careers", **confirmed},
        {"url": "https://unconfirmed.example/careers", "title": confirmed["title"]},
        {"url": "https://false.example/careers", **confirmed, "posting_confirmed": False},
        {"url": "https://string.example/careers", **confirmed, "posting_confirmed": "true"},
        {"url": "https://integer.example/careers", **confirmed, "posting_confirmed": 1},
        {"url": "https://untitled.example/careers", "posting_confirmed": True},
        {"url": "https://employer.example/", **confirmed},
        {"url": "https://jobs.lever.co/employer", **confirmed},
        {"url": "https://remotive.com/careers", **confirmed},
        {"url": "https://www.linkedin.com/careers", **confirmed},
        {"url": "file:///careers", **confirmed},
    ]
    runs.write_jsonl(src, rows)

    assert main(["candidates", "add", "--run", run_id, "--from", str(src)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result == {"added": 1, "duplicates": 0, "rejected": 1, "listings": 7, "blocked": 1, "seed_proposals": 1,
                      "aggregator_listings": 1, "aggregator_companies": []}
    candidates = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert [row["source_url"] for row in candidates] == ["https://employer.example/careers"]
    assert candidates[0]["source_type"] == "web_search"


@pytest.mark.parametrize("confirmed_first", [False, True])
def test_add_candidates_confirmation_promotes_a_listing_in_either_order(tmp_path, confirmed_first):
    from ultron.stages.candidates import add_candidates

    run_id = _setup(_handler, [])
    src = tmp_path / "hits.jsonl"
    listing = {"url": "https://employer.example/careers"}
    posting = {**listing, "posting_confirmed": True, "title": "Mechanical Design Engineer"}
    rows = [posting, listing, listing] if confirmed_first else [listing, listing, posting]
    runs.write_jsonl(src, rows)

    result = add_candidates(run_id, src)
    assert result["added"] == 1
    assert result["duplicates"] == (2 if confirmed_first else 1)
    assert result["listings"] == (0 if confirmed_first else 1)
    replay = add_candidates(run_id, src)
    assert replay["added"] == 0 and replay["duplicates"] == 3
    assert len(runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")) == 1


def test_add_candidates_drops_aggregator_listings_without_fetching_them(tmp_path):
    from ultron.stages.candidates import add_candidates

    run_id = _setup(_handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://remotive.com/remote/jobs/finance/head-of-finance-1", "title": "Head", "company": "Xentral"},
        {"url": "https://builtin.com/job/fp-manager/8323811", "title": "FP&A Manager", "company": "Pragmatike"},
        {"url": "https://www.dynamitejobs.com/company/relai/remote-job/controller", "company": "Xentral"},
        {"url": "https://remotive.com/remote/jobs/finance/analyst-2", "title": "Analyst"},
        {"url": "https://www.linkedin.com/jobs/view/123", "title": "AI Engineer", "company": "Blocked"},
        {"url": "https://jobs.ashbyhq.com/newco/1", "title": "AI Engineer", "company": "NewCo"},
        # Session ab-fin7: a reseller's own board names the reseller, not the employer it posts for.
        {"url": "https://jobs.lever.co/jobgether/0f1e2d3c-aaaa-bbbb-cccc-1234567890ab", "title": "Controller",
         "company": "Jobgether"},
    ]), encoding="utf-8")
    res = add_candidates(run_id, src)
    assert res["aggregator_listings"] == 5 and res["blocked"] == 1 and res["added"] == 1
    assert res["aggregator_companies"] == ["Pragmatike", "Xentral"]
    from ultron.stages.expansion import AGGREGATOR_EMPLOYERS_FILE  # kept for the sweep, with the first title seen
    assert runs.read_jsonl(runs.run_dir(run_id) / AGGREGATOR_EMPLOYERS_FILE) == [
        {"company": "Xentral", "title": "Head"}, {"company": "Pragmatike", "title": "FP&A Manager"}]
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert [r["source_url"] for r in rows] == ["https://jobs.ashbyhq.com/newco/1"]
    proposals = runs.read_jsonl(runs.run_dir(run_id) / "seed_proposals_from_search.jsonl")
    assert [p["company"] for p in proposals] == ["NewCo"]


def test_add_candidates_caps_the_aggregator_company_list(tmp_path):
    from ultron.stages.candidates import AGGREGATOR_COMPANIES_SHOWN, add_candidates

    run_id = _setup(_handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps({"url": f"https://remotive.com/remote/jobs/x/job-{i}", "company": f"Co{i:02d}"})
                             for i in range(AGGREGATOR_COMPANIES_SHOWN + 5)), encoding="utf-8")
    res = add_candidates(run_id, src)
    assert res["aggregator_listings"] == AGGREGATOR_COMPANIES_SHOWN + 5
    assert len(res["aggregator_companies"]) == AGGREGATOR_COMPANIES_SHOWN


def test_add_candidates_tags_planned_and_adaptive_queries(tmp_path):
    from ultron.stages.candidates import WEB_ADAPTIVE_PASS, WEB_PLANNED_PASS, add_candidates

    run_id = _setup(_handler, [])
    planned = runs.load_run(run_id)["query_plan"][0]
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://jobs.ashbyhq.com/newco/1", "title": "AI Engineer", "query": f" {planned} "},
        {"url": "https://jobs.ashbyhq.com/newco/2", "title": "AI Engineer", "query": "NewCo AI Engineer jobs"},
        {"url": "https://jobs.ashbyhq.com/newco/3", "title": "AI Engineer"},
        {"url": "https://www.linkedin.com/jobs/view/123", "title": "AI Engineer", "query": "NewCo AI Engineer jobs"},
    ]), encoding="utf-8")
    assert add_candidates(run_id, src)["blocked"] == 1
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert [r["search_pass"] for r in rows] == [WEB_PLANNED_PASS, WEB_ADAPTIVE_PASS, ""]


def test_add_candidates_without_stored_plan_tags_every_query_adaptive(tmp_path):
    from ultron.stages.candidates import WEB_ADAPTIVE_PASS, add_candidates

    run_id = _setup(_handler, [])
    run = runs.load_run(run_id)
    run.pop("query_plan")
    runs._write_run(run_id, run)
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://jobs.ashbyhq.com/newco/1", "query": "AI Engineer"}), encoding="utf-8")
    add_candidates(run_id, src)
    assert runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")[0]["search_pass"] == WEB_ADAPTIVE_PASS


def test_discover_global_budget_stop_records_skipped():
    from ultron.stages.discover import discover_ats

    run_id = _setup(_handler, [_seed("greenhouse", "acme", 1), _seed("greenhouse", "b", 2), _seed("greenhouse", "c", 3)])
    http_factory.set_test_overrides(max_requests=1)
    res = discover_ats(run_id)
    assert res["seeds_skipped"] == 2 and res["seeds_failed"] == 0 and res["candidates"] >= 1
    errors = runs.read_jsonl(runs.run_dir(run_id) / "seed_errors.jsonl")
    assert [e["seed_id"] for e in errors] == ["greenhouse:b", "greenhouse:c"]
    assert all(e["error"] == "request_budget_exhausted" for e in errors)


def test_discover_malformed_payload_seed_is_failure():
    from ultron.stages.discover import discover_ats

    def handler(request):
        if "/bad/" in request.url.path:
            return httpx.Response(200, text="<html>not json</html>")
        return _handler(request)

    run_id = _setup(handler, [_seed("greenhouse", "bad", 1), _seed("greenhouse", "acme", 2)])
    res = discover_ats(run_id)
    assert res["seeds_failed"] == 1 and res["seeds_skipped"] == 0 and res["candidates"] >= 1


def test_discover_european_rank_bonus_only_for_european_scope():
    import yaml

    def handler(request):
        return httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Senior Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
             "location": {"name": "Brazil"}},
            {"id": 2, "title": "Senior Backend Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
             "location": {"name": "Europe"}},
        ]})

    from ultron.stages.discover import discover_ats

    latam = yaml.safe_load((FIX.parent / "profiles" / "backend-latam.yaml").read_text(encoding="utf-8"))
    eu = {**latam, "criteria": {**latam["criteria"], "location_scope": {"preferred": ["Remote EU"]}}}
    first_kept = {}
    for name, profile in (("latam", latam), ("eu", eu)):
        run_id = _setup(handler, [_seed("greenhouse", "acme")])
        run = runs.load_run(run_id)
        run["profile_snapshot"] = profile
        run["settings"]["ats_api_max_jobs_per_seed"] = 1
        runs._write_run(run_id, run)
        discover_ats(run_id)
        [row] = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
        first_kept[name] = row["source_url"]
    assert first_kept["latam"].endswith("/jobs/1")
    assert first_kept["eu"].endswith("/jobs/2")


def test_discover_cleans_entities_in_titles():
    def handler(request: httpx.Request) -> httpx.Response:
        body = {"jobs": [{"id": 1, "title": "Senior Data Scientist &amp; ML &#8211; Remote", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                          "location": {"name": "Espa&#241;a"}}]}
        return httpx.Response(200, json=body)

    run_id = _setup(handler, [_seed("greenhouse", "acme")])
    assert main(["discover", "ats", "--run", run_id]) == 0
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert rows and rows[0]["ats_title"] == "Senior Data Scientist & ML – Remote" and rows[0]["hit_title"] == "Senior Data Scientist & ML – Remote"
    assert rows[0]["ats_location"] == "España"


def test_add_candidates_cleans_title_and_company(tmp_path):
    from ultron.stages.candidates import add_candidates

    run_id = _setup(_handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://jobs.ashbyhq.com/newco/9", "title": "R&amp;D Lead",
                               "company": "EspaÃ±a &amp; Co"}), encoding="utf-8")
    add_candidates(run_id, src)
    row = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")[0]
    assert row["ats_title"] == "R&D Lead" and row["ats_company"] == "España & Co"


def test_discover_verifies_and_queries_search_proposals_without_refetch(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if "/newco/" in request.url.path:
            return httpx.Response(200, json={"jobs": [
                {"id": 123, "title": "Senior AI Engineer", "absolute_url": "https://boards.greenhouse.io/newco/jobs/123",
                 "location": {"name": "Remote Europe"}},
                {"id": 456, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/newco/jobs/456",
                 "location": {"name": "Remote EU"}, "content": "&lt;p&gt;Own the ML platform and its model serving for teams across Europe, fully remote.&lt;/p&gt;"},
            ]})
        return _handler(request)

    run_id = _setup(handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({
        "url": "https://boards.greenhouse.io/newco/jobs/123", "title": "Senior AI Engineer", "company": "NewCo",
    }), encoding="utf-8")
    assert add_candidates(run_id, src)["seed_proposals"] == 1

    res = discover_ats(run_id)
    assert res["search_proposals_verified"] == 1
    assert res["search_proposals_added"] == 1
    assert len(calls) == 1 and "/newco/" in calls[0]
    # Listed with the postings' text (a live run's DoiT board): fetch then builds them with no per-job API read.
    assert calls[0].endswith("content=true")
    assert any(s.seed_id == "greenhouse:newco" for s in seeds.load_inventory(profiles.EXAMPLE_SLUG))
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    [listed] = [r for r in rows if r["source_type"] == "ats_api"
                and r["source_url"] == "https://boards.greenhouse.io/newco/jobs/456"]
    assert listed["board_text"].startswith("Own the ML platform")
    assert any(r["source_type"] == "web_search" and r["source_url"] == "https://boards.greenhouse.io/newco/jobs/123" for r in rows)

    # A second discover_ats on the same run skips re-verifying the already-saved seed.
    res2 = discover_ats(run_id)
    assert res2["search_proposals_verified"] == 0
    assert res2["search_proposals_added"] == 0


def test_discover_ignores_invalid_search_proposals(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    def handler(request: httpx.Request) -> httpx.Response:
        if "/missing/" in request.url.path:
            return httpx.Response(404)
        if "/goodco/" in request.url.path:
            return httpx.Response(200, json={"jobs": [
                {"id": 1, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/goodco/jobs/1",
                 "location": {"name": "Remote EU"}},
            ]})
        return _handler(request)

    run_id = _setup(handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://boards.greenhouse.io/missing/jobs/9", "title": "AI Engineer", "company": "MissingCo"},
        {"url": "https://boards.greenhouse.io/goodco/jobs/1", "title": "Senior ML Engineer", "company": "GoodCo"},
    ]), encoding="utf-8")
    assert add_candidates(run_id, src)["seed_proposals"] == 2

    res = discover_ats(run_id)
    assert res["search_proposals_verified"] == 1
    assert res["search_proposals_added"] == 1
    inv_ids = {s.seed_id for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)}
    assert "greenhouse:goodco" in inv_ids
    assert "greenhouse:missing" not in inv_ids
    # Campaign C21: a proposal that does not verify leaves a record with its reason.
    from ultron.stages.expansion import SEARCH_UNRESOLVED_FILE
    (row,) = runs.read_jsonl(runs.run_dir(run_id) / SEARCH_UNRESOLVED_FILE)
    assert row["company"] == "MissingCo" and row["reason"] and row["proposal"]["board"] == "missing"


def test_search_verification_continues_after_host_budget(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        fixture = "greenhouse_board.json" if "greenhouse" in request.url.host else "lever_board.json"
        return httpx.Response(200, content=(FIX / fixture).read_bytes())

    run_id = _setup(handler, [])
    run = runs.load_run(run_id)
    run["settings"]["max_requests_per_host"] = 1
    runs._write_run(run_id, run)
    source = tmp_path / "hits.jsonl"
    runs.write_jsonl(source, [
        {"url": "https://boards.greenhouse.io/one/jobs/1"},
        {"url": "https://boards.greenhouse.io/two/jobs/2"},
        {"url": "https://jobs.lever.co/three/12345678-1234-1234-1234-123456789abc"},
    ])
    assert add_candidates(run_id, source)["seed_proposals"] == 3

    result = discover_ats(run_id)
    assert result["search_proposals_verified"] == 2
    assert hosts == ["boards-api.greenhouse.io", "api.lever.co"]


def test_add_candidates_rejects_malformed_url_without_losing_batch(tmp_path, capsys):
    run_id = _setup(_handler, [])
    source = tmp_path / "hits.jsonl"
    urls = ["https://example.org/jobs/1", "https://[invalid", "https://example.org/jobs/2"]
    runs.write_jsonl(source, [{"url": url} for url in urls])

    assert main(["candidates", "add", "--run", run_id, "--from", str(source)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["rejected"] == 1
    assert result["added"] == 2
    assert [row["source_url"] for row in runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")] == urls[::2]


def test_discover_skips_clearly_ineligible_and_ranks_eu_remote_first():
    from ultron.stages.discover import discover_ats

    def handler(request):
        return httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
             "location": {"name": "San Francisco, CA"}},
            {"id": 2, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
             "location": {"name": "Hybrid - Berlin"}},
            {"id": 3, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/3",
             "location": {"name": "United Kingdom (Remote)"}},
            {"id": 4, "title": "Senior ML Engineer", "absolute_url": "https://boards.greenhouse.io/acme/jobs/4",
             "location": {"name": "Remote - Europe"}},
        ]})

    run_id = _setup(handler, [_seed("greenhouse", "acme")])
    res = discover_ats(run_id)
    assert res["candidates"] == 2
    urls = [r["source_url"] for r in runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")]
    assert urls == [
        "https://boards.greenhouse.io/acme/jobs/4",
        "https://boards.greenhouse.io/acme/jobs/3",
    ]


def test_discover_puts_active_boards_before_zero_posting_boards_and_isolates_verify_cap(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    def handler(request: httpx.Request) -> httpx.Response:
        if "/emptyco/" in request.url.path:
            return httpx.Response(200, json={"jobs": []})
        if "/activeco/" in request.url.path or "/searchco/" in request.url.path:
            return httpx.Response(200, content=(FIX / "greenhouse_board.json").read_bytes())
        return httpx.Response(404)

    empty = AtsBoardSeed(
        seed_id="greenhouse:emptyco", company="EmptyCo", ats="greenhouse", board_identifier="emptyco",
        priority=10, source_type="agent_generated", profiles=[profiles.EXAMPLE_SLUG],
        verification={"postings": 0},
    )
    active = AtsBoardSeed(
        seed_id="greenhouse:activeco", company="ActiveCo", ats="greenhouse", board_identifier="activeco",
        priority=100, source_type="agent_generated", profiles=[profiles.EXAMPLE_SLUG],
        verification={"postings": 5},
    )
    run_id = _setup(handler, [empty, active])
    run = runs.load_run(run_id)
    run["settings"]["max_requests_per_host"] = 1
    runs._write_run(run_id, run)

    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://boards.greenhouse.io/searchco/jobs/1", "title": "Senior ML Engineer"}), encoding="utf-8")
    add_candidates(run_id, src)

    res = discover_ats(run_id)
    assert res["search_proposals_verified"] == 1
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert any(r["source_key"] == "greenhouse:activeco" for r in rows)
    assert not any(r["source_key"] == "greenhouse:emptyco" for r in rows)


def test_discover_skips_non_eu_country_and_us_state_suffixes_in_title():
    from ultron.stages.discover import discover_ats

    def handler(request):
        return httpx.Response(200, json={"jobs": [
            {"id": 1, "title": "Senior ML Engineer - Albuquerque, NM, USA",
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/1", "location": {"name": "Remote"}},
            {"id": 2, "title": "Senior ML Engineer - Ahmedabad, India",
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/2", "location": {"name": "Remote"}},
            {"id": 3, "title": "Senior ML Engineer - Aarhus, Denmark",
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/3", "location": {"name": "Remote"}},
            {"id": 4, "title": "Senior ML Engineer - USA",
             "absolute_url": "https://boards.greenhouse.io/acme/jobs/4", "location": {"name": "Remote"}},
        ]})

    run_id = _setup(handler, [_seed("greenhouse", "acme")])
    res = discover_ats(run_id)
    assert res["candidates"] == 1
    [row] = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert row["source_url"].endswith("/jobs/3")


def test_discover_queries_past_workday_verification_sample(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    offsets = []
    board = "https://acme.wd5.myworkdayjobs.com/External"

    def handler(request: httpx.Request) -> httpx.Response:
        offset = json.loads(request.content)["offset"]
        offsets.append(offset)
        jobs = [
            {"title": "Sales Associate", "externalPath": f"/job/Sales_{i}", "locationsText": "Spain"}
            for i in range(offset, min(41, offset + 20))
        ]
        if offset == 40:
            jobs[0].update(title="Senior ML Engineer", externalPath="/job/ML-Engineer_R-41", locationsText="Remote EU")
        return httpx.Response(200, json={"total": 41 if offset == 0 else 0, "jobPostings": jobs})

    run_id = _setup(handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": f"{board}/job/Old-Listing_R-1", "company": "Acme"}), encoding="utf-8")
    assert add_candidates(run_id, src)["seed_proposals"] == 1

    result = discover_ats(run_id)
    assert result["search_proposals_verified"] == 1
    assert offsets == [0, 20, 0, 20, 40]
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert any(row["source_url"] == f"{board}/job/ML-Engineer_R-41" for row in rows)


def test_a_board_root_hit_is_proposed_but_not_fetched_and_workday_sites_are_neither(tmp_path):
    # Live (campaign E12): site: searches returned Workday search pages of Samsung, Santander, 3M...: they were
    # fetched as postings and became seeds that cost 259 Workday requests on boards with nothing relevant.
    from ultron.stages.candidates import add_candidates

    run_id = _setup(_handler, [_seed("greenhouse", "acme")])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://jobs.lever.co/smallco", "title": "Jobs at SmallCo", "company": "SmallCo"},
        {"url": "https://sec.wd3.myworkdayjobs.com/pt-BR/Samsung_Careers", "title": "Samsung Careers"},
        {"url": "https://sec.wd3.myworkdayjobs.com/pt-BR/Samsung_Careers/job/Lisbon/Designer_R1", "title": "Designer"},
    ]), encoding="utf-8")
    res = add_candidates(run_id, src)
    assert res["added"] == 1 and res["listings"] == 2
    proposals = runs.read_jsonl(runs.run_dir(run_id) / "seed_proposals_from_search.jsonl")
    assert {(p["ats"], p["company"]) for p in proposals} == {("lever", "SmallCo"), ("workday", "Samsung")}
    rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert [r["normalized_url"] for r in rows if r["source_type"] == "web_search"] == [
        "https://sec.wd3.myworkdayjobs.com/pt-BR/Samsung_Careers/job/Lisbon/Designer_R1"]


def test_search_proposals_beyond_the_limit_are_recorded_as_not_tried(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats
    from ultron.stages.expansion import SEARCH_UNRESOLVED_FILE

    run_id = _setup(lambda request: httpx.Response(404), [])
    run = runs.load_run(run_id)
    run["settings"]["new_companies_per_run"] = 1
    runs._write_run(run_id, run)
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://boards.greenhouse.io/firstco/jobs/1", "title": "Office Manager", "company": "FirstCo"},
        {"url": "https://boards.greenhouse.io/secondco/jobs/2", "title": "Office Manager", "company": "SecondCo"},
    ]), encoding="utf-8")
    add_candidates(run_id, src)
    discover_ats(run_id)
    rows = runs.read_jsonl(runs.run_dir(run_id) / SEARCH_UNRESOLVED_FILE)
    assert [(r["company"], r["reason"] == "not_tried_limit") for r in rows] == [("FirstCo", False), ("SecondCo", True)]


def _board_handler(boards: dict[str, str]):
    """Greenhouse boards (board -> one posting title); every other request is a 404."""
    def handler(request: httpx.Request) -> httpx.Response:
        for board, title in boards.items():
            if "greenhouse" in request.url.host and f"/{board}/" in request.url.path:
                return httpx.Response(200, json={"jobs": [{
                    "id": 1, "title": title, "absolute_url": f"https://boards.greenhouse.io/{board}/jobs/1",
                    "location": {"name": "Remote - Spain"},
                }]})
        return httpx.Response(404)
    return handler


def test_role_family_search_hits_are_verified_first_and_beyond_the_limit(tmp_path):
    # Employer expansion: a web hit whose title fits the profile makes its board a demand board. It is verified
    # ahead of the other proposals, outside new_companies_per_run, and swept first as the ``demand`` group.
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats
    from ultron.stages.expansion import SEARCH_UNRESOLVED_FILE

    handler = _board_handler({"offco": "Office Manager", "mlco": "Senior Machine Learning Engineer"})
    run_id = _setup(handler, [_seed("greenhouse", "acme")])
    run = runs.load_run(run_id)
    run["settings"]["new_companies_per_run"] = 1
    runs._write_run(run_id, run)
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://boards.greenhouse.io/offco/jobs/1", "title": "Office Manager", "company": "OffCo"},
        {"url": "https://boards.greenhouse.io/nextco/jobs/2", "title": "Office Manager", "company": "NextCo"},
        {"url": "https://boards.greenhouse.io/mlco/jobs/1", "title": "Senior ML Engineer", "company": "MlCo"},
    ]), encoding="utf-8")
    add_candidates(run_id, src)
    res = discover_ats(run_id)
    assert res["demand_boards"] == 1 and res["search_proposals_verified"] == 2
    assert res["seed_groups"]["demand"]["queried"] == 1
    unresolved = runs.read_jsonl(runs.run_dir(run_id) / SEARCH_UNRESOLVED_FILE)
    assert [(r["company"], r["reason"]) for r in unresolved] == [("NextCo", "not_tried_limit")]
    report = runs.read_jsonl(runs.run_dir(run_id) / "board_report.jsonl")
    assert report[0]["seed_key"] == "greenhouse:mlco" and report[0]["group"] == "demand"


def test_demand_board_already_in_the_inventory_is_swept_before_curated_seeds(tmp_path):
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    handler = _board_handler({"acme": "Office Manager", "late": "Senior Machine Learning Engineer"})
    run_id = _setup(handler, [_seed("greenhouse", "acme", priority=1), _seed("greenhouse", "late", priority=999)],
                    overrides={"max_seeds_per_run": 1})
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://boards.greenhouse.io/late/jobs/1", "title": "Senior ML Engineer",
                               "company": "Late"}), encoding="utf-8")
    add_candidates(run_id, src)
    res = discover_ats(run_id)
    groups = res["seed_groups"]
    assert groups["demand"]["queried"] == 1 and sum(g["capped"] for g in groups.values()) == 1
    assert [r["seed_key"] for r in runs.read_jsonl(runs.run_dir(run_id) / "board_report.jsonl")] == ["greenhouse:late"]


def test_role_family_hit_on_the_employer_site_is_followed_through_its_careers_page(tmp_path):
    # A role-family hit on the employer's own site (not an ATS) is opened once; the board it links is confirmed.
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    page = '<a href="https://boards.greenhouse.io/sitecorp">Open roles</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "careers.sitecorp.com":
            return httpx.Response(200, text=page, headers={"content-type": "text/html"})
        return _board_handler({"sitecorp": "Senior Machine Learning Engineer"})(request)

    run_id = _setup(handler, [])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://careers.sitecorp.com/jobs/42-senior-ml-engineer", "title": "Senior ML Engineer",
         "company": "SiteCorp"},
        {"url": "https://careers.othername.com/jobs/7", "title": "Senior ML Engineer", "company": "SiteCorp"},
        {"url": "https://careers.sitecorp.com/jobs/43", "title": "Office Manager", "company": "SiteCorp"},
    ]), encoding="utf-8")
    add_candidates(run_id, src)
    res = discover_ats(run_id)
    assert res["search_proposals_verified"] == 1
    (seed,) = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG) if s.seed_id == "greenhouse:sitecorp"]
    assert not seeds.is_unconfirmed(seed) and seed.verification["method"] == "company_page"


def test_add_candidates_never_takes_sites_whose_terms_forbid_automated_access(tmp_path):
    # LinkedIn, Indeed, Glassdoor... (blocked_final_domains) are never added nor requested, whoever supplies them.
    from ultron.stages.candidates import add_candidates

    run_id = _setup(_handler, [_seed("greenhouse", "acme")])
    src = tmp_path / "hits.jsonl"
    src.write_text("\n".join(json.dumps(r) for r in [
        {"url": "https://es.linkedin.com/jobs/view/dev-at-acme-4012345678", "title": "Dev", "company": "Acme"},
        {"url": "https://www.linkedin.com/jobs/view/4012345678"},
        {"url": "https://es.indeed.com/viewjob?jk=abc"},
        {"url": "https://www.glassdoor.com/job-listing/x"},
    ]), encoding="utf-8")
    res = add_candidates(run_id, src)
    assert res["blocked"] == 4 and res["added"] == 0 and res["seed_proposals"] == 0
    assert runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl") == []


def test_fetch_never_requests_a_blocked_source():
    from ultron.core.discovery.blocked_sources import is_blocked_source
    from ultron.core.models import CandidateUrl
    from ultron.stages.fetch import fetch_posting

    assert is_blocked_source("https://es.linkedin.com/jobs/view/1") and not is_blocked_source("https://acme.com/x")
    assert not is_blocked_source("http://[::1/broken")

    class NoRequests:
        def get_text(self, *_args, **_kwargs):
            raise AssertionError("a blocked source was requested")

    url = "https://www.linkedin.com/jobs/view/4012345678"
    candidate = CandidateUrl(query_id="web:001", query="q", source_url=url, normalized_url=url,
                             domain="www.linkedin.com", source_type="web_search")
    result = fetch_posting(candidate, NoRequests(), [])
    assert result.job is None and result.error == {"url": url, "error": "blocked_source"}


@pytest.mark.parametrize("url", [
    "https://www.michaelpage.es/job-detail/analista-financiero/ref/123",
    "https://www.michaelpage.co.uk/jobs/accountant",
    "https://www.tecnoempleo.com/desarrollador-java/java/rf-0123456789abcdef",
    "https://www.arbeitsagentur.de/jobsuche/jobdetail/15933-0065726786-S",
])
def test_sites_whose_terms_ban_ultron_are_blocked_sources(url):
    from ultron.core.discovery.blocked_sources import is_blocked_source

    assert is_blocked_source(url)


def test_full_sweep_deduplicates_greenhouse_job_listed_on_two_boards():
    from ultron.stages.discover import discover_ats
    from ultron.stages.filter import filter_run
    from ultron.stages.finalize import finalize

    def listed(request):
        board = request.url.path.split("/")[3]
        posting_id = 123 if board == "parent" else 456
        return httpx.Response(200, json={"jobs": [{
            "id": posting_id, "internal_job_id": 42, "title": "Senior Machine Learning Engineer",
            "location": {"name": "Spain"},
        }]})

    run_id = _setup(listed, [_seed("greenhouse", "parent"), _seed("greenhouse", "subsidiary")])
    discover_ats(run_id)
    folder = runs.run_dir(run_id)
    candidates = runs.read_jsonl(folder / "candidates.jsonl")
    assert [candidate["provider_job_key"] for candidate in candidates] == ["greenhouse:us:42"] * 2
    runs.write_jsonl(folder / "postings.jsonl", [{
        "identity_key": candidate["normalized_url"],
        "candidate": candidate,
        "job": {
            "apply_url": candidate["normalized_url"],
            "domain": candidate["domain"],
            "title": candidate["ats_title"],
            "company": candidate["ats_company"],
            "location": "Spain",
            "remote_text": "Fully remote within Spain",
            "body_text": "Build machine learning systems and LLM evaluation pipelines. 8 years of experience.",
            "apply_available": True,
        },
    } for candidate in candidates])
    runs.mark_stage(run_id, "fetch")
    filter_run(run_id)
    result = finalize(run_id)
    assert result["roles"] == 1
    assert [row["reason"] for row in runs.read_jsonl(folder / "finalize_discards.jsonl")] == ["duplicate_role"]


@pytest.mark.parametrize(("evidence", "recovered"), [
    ("direct", True),
    ("same_vendor", False),
    ("embedded_text", False),
    ("redirect_parameter", False),
    ("unconfirmed", False),
])
def test_discover_recovers_only_a_first_party_alternative(evidence, recovered):
    from ultron.stages.discover import SEED_ATTEMPTS_FILE, discover_ats

    first_party = "https://acme.example/careers"
    original = _seed("greenhouse", "acme").model_copy(update={
        "source_url": first_party,
        "verification": {"method": "guess"} if evidence == "unconfirmed" else {"method": "company_page"},
    })
    link = "https://jobs.lever.co/acme"
    html = {
        "direct": f'<a href="{link}">Jobs</a>',
        "same_vendor": '<a href="https://boards.greenhouse.io/acme">Jobs</a>',
        "embedded_text": f"<p>{link}</p>",
        "redirect_parameter": f'<a href="https://acme.example/forward?url={link}">Jobs</a>',
    }
    requests = []

    def handler(request):
        requests.append(request.url.host)
        if str(request.url) == first_party:
            return httpx.Response(200, text=f"<html>{html[evidence]}</html>")
        if request.url.host == "api.lever.co":
            return _handler(request)
        return httpx.Response(404)

    run_id = _setup(handler, [original])
    result = discover_ats(run_id)
    assert result["boards_recovered"] == ([{
        "from": "greenhouse:acme", "to": "lever:acme", "persisted": True,
    }] if recovered else [])
    stored = {seed.seed_id for seed in seeds.load_inventory(profiles.EXAMPLE_SLUG)}
    assert stored == ({"greenhouse:acme", "lever:acme"} if recovered else {"greenhouse:acme"})
    assert requests.count("boards-api.greenhouse.io") == 1
    assert requests.count("acme.example") == (evidence != "unconfirmed")
    assert requests.count("api.lever.co") == recovered
    directory = runs.run_dir(run_id)
    candidates = runs.read_jsonl(directory / "candidates.jsonl")
    assert {row["source_key"] for row in candidates} == ({"lever:acme"} if recovered else set())
    attempts = runs.read_jsonl(directory / SEED_ATTEMPTS_FILE)
    assert {row["seed_key"] for row in attempts} == stored


def test_a_board_resolved_from_an_employer_page_is_swept_as_demand_within_the_seed_cap(tmp_path):
    # The board a demanded careers page links directly joins ``demand``: the seed cap cannot drop it in favour
    # of a higher-priority seed, so the postings its verification prefetched are consumed.
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    page = '<a href="https://boards.greenhouse.io/sitecorp">Open roles</a>'

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "careers.sitecorp.com":
            return httpx.Response(200, text=page, headers={"content-type": "text/html"})
        return _board_handler({"acme": "Office Manager", "sitecorp": "Senior Machine Learning Engineer"})(request)

    run_id = _setup(handler, [_seed("greenhouse", "acme", priority=1), _seed("greenhouse", "sitecorp", priority=999)],
                    overrides={"max_seeds_per_run": 1})
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://careers.sitecorp.com/jobs/42-senior-ml-engineer",
                               "title": "Senior ML Engineer", "company": "SiteCorp"}), encoding="utf-8")
    add_candidates(run_id, src)
    res = discover_ats(run_id)
    assert res["demand_boards"] == 1 and res["seed_groups"]["demand"]["queried"] == 1
    report = runs.read_jsonl(runs.run_dir(run_id) / "board_report.jsonl")
    assert [(r["seed_key"], r["group"]) for r in report] == [("greenhouse:sitecorp", "demand")]


def test_a_board_a_demanded_careers_page_does_not_link_is_not_demand(tmp_path):
    # Ownership (#207/#219): only a board the careers page links directly counts; an unlinked page adds nothing.
    from ultron.stages.candidates import add_candidates
    from ultron.stages.discover import discover_ats

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "careers.sitecorp.com":
            return httpx.Response(200, text="<p>https://boards.greenhouse.io/sitecorp</p>",
                                  headers={"content-type": "text/html"})
        return _board_handler({"acme": "Office Manager", "sitecorp": "Senior Machine Learning Engineer"})(request)

    run_id = _setup(handler, [_seed("greenhouse", "acme", priority=1), _seed("greenhouse", "sitecorp", priority=999)],
                    overrides={"max_seeds_per_run": 1})
    src = tmp_path / "hits.jsonl"
    src.write_text(json.dumps({"url": "https://careers.sitecorp.com/jobs/42-senior-ml-engineer",
                               "title": "Senior ML Engineer", "company": "SiteCorp"}), encoding="utf-8")
    add_candidates(run_id, src)
    res = discover_ats(run_id)
    assert res["demand_boards"] == 0
    report = runs.read_jsonl(runs.run_dir(run_id) / "board_report.jsonl")
    assert [r["seed_key"] for r in report] == ["greenhouse:acme"]


def test_a_demand_board_outranks_its_zero_keep_history():
    # Fresh demand evidence beats a board's history of runs without a kept posting, which would put it last.
    from ultron.stages.discover import _select_seeds

    profiles.install_example()
    seeds.add_seeds([_seed("greenhouse", "stale"), _seed("greenhouse", "fresh", priority=1)],
                    profile_slug=profiles.EXAMPLE_SLUG)
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    yields = {"greenhouse:stale": (6, 0)}
    plain, _groups, _stats = _select_seeds(profiles.EXAMPLE_SLUG, None, 2, 5, yields=yields, profile=profile)
    assert [seed.board_identifier for seed, _group in plain] == ["fresh", "stale"]
    picked, _groups, _stats = _select_seeds(profiles.EXAMPLE_SLUG, None, 2, 5, yields=yields, profile=profile,
                                            demand=frozenset({"greenhouse:stale"}))
    assert [(seed.board_identifier, group) for seed, group in picked] == [("stale", "demand"), ("fresh", "other")]


def test_a_demand_board_is_not_evicted_by_the_exploration_reserve():
    # Codex review of #242: with the seed cap binding, the exploration reserve must not displace a demand board with
    # a history of attempts in favour of an unmeasured speculative seed.
    from ultron.stages.discover import _select_seeds

    profiles.install_example()
    seeds.add_seeds([_seed("greenhouse", "hiring"), _seed("greenhouse", "speculative", priority=1)],
                    profile_slug=profiles.EXAMPLE_SLUG)
    profile = profiles.load_profile(profiles.EXAMPLE_SLUG)
    yields = {"greenhouse:hiring": (6, 1)}
    picked, _groups, _stats = _select_seeds(profiles.EXAMPLE_SLUG, None, 1, 5, yields=yields, profile=profile,
                                            demand=frozenset({"greenhouse:hiring"}))
    assert [(seed.board_identifier, group) for seed, group in picked] == [("hiring", "demand")]


def test_a_feed_posting_keeps_its_board_as_demand_when_discover_runs_again():
    # The first discover replaces the feed row with the board's own ATS row, so the feed evidence is gone from
    # candidates.jsonl. A second discover must still sweep that board as demand, or the posting disappears.
    from ultron.core.models import CandidateUrl
    from ultron.stages.discover import discover_ats

    handler = _board_handler({"acme": "Office Manager", "late": "Senior ML Engineer"})
    run_id = _setup(handler, [_seed("greenhouse", "acme", priority=1), _seed("greenhouse", "late", priority=999)],
                    overrides={"max_seeds_per_run": 1})
    url = "https://boards.greenhouse.io/late/jobs/1"
    feed_row = CandidateUrl(query_id="feed", query="feed", source_url=url, normalized_url=url,
                            domain="boards.greenhouse.io", ats_title="Senior ML Engineer", hit_title="Senior ML Engineer",
                            source_type="feed:remotive", source_key="remotive")
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [feed_row])
    for _ in range(2):
        res = discover_ats(run_id)
        assert res["demand_boards"] == 1
        rows = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
        assert [(row["source_type"], row["source_url"]) for row in rows] == [("ats_api", url)]


@pytest.mark.parametrize(("evidence", "recovered"), [
    ("matching", True),
    ("role_feed", True),
    ("different_requisition", False),
    ("different_board", False),
    ("different_ats_url_board", False),
    ("blocked_ats_url", False),
    ("different_job_role", False),
    ("different_fetched_requisition", False),
    ("different_fetched_board", False),
    ("disabled_feed", False),
    ("blocked_listing", False),
    ("unverified_board", False),
    ("not_fetched", False),
    ("unreadable_postings", False),
    ("already_migrated", False),
    ("already_current", False),
])
def test_legacy_feed_demand_requires_preserved_posting_and_same_confirmed_board(evidence, recovered, monkeypatch):
    from ultron.stages.candidates import candidate_identity
    from ultron.stages.discover import DEMAND_BOARDS_FILE, discover_ats
    from ultron.stages.sweep import _discover_input

    title = "Senior ML Engineer"
    handler = _board_handler({"acme": "Office Manager", "late": title})
    run_id = _setup(handler, [_seed("greenhouse", "acme", priority=1), _seed("greenhouse", "late", priority=999)],
                    overrides={"max_seeds_per_run": 1})
    path = runs.run_dir(run_id)
    url = "https://boards.greenhouse.io/late/jobs/1"
    ats_url = {
        "different_requisition": url.replace("/1", "/2"),
        "different_ats_url_board": url.replace("/late/", "/acme/"),
        "blocked_ats_url": "https://www.linkedin.com/jobs/view/123?gh_jid=1",
    }.get(evidence, url)
    ats_board = "acme" if evidence == "different_board" else "late"
    ats = {"source_type": "ats_api", "source_key": f"greenhouse:{ats_board}", "source_url": ats_url,
           "normalized_url": ats_url, "ats_title": title, "unverified_employer": evidence == "unverified_board"}
    candidates = [ats]
    if evidence == "already_current":
        candidates.append({"source_type": "feed:remotive", "source_url": url, "ats_title": title})
    runs.write_jsonl(path / "candidates.jsonl", candidates)
    for stage in ("discover_feeds", "discover_ats"):
        runs.mark_stage(run_id, stage)
    if evidence != "not_fetched":
        runs.mark_stage(run_id, "fetch")
    if evidence == "already_migrated":
        runs.write_jsonl(path / DEMAND_BOARDS_FILE, [])

    digest_without_posting = _discover_input(run_id)
    feed_type = {"disabled_feed": "feed:working_nomads", "role_feed": "feed:role_himalayas"}.get(
        evidence, "feed:remotive",
    )
    feed = {"source_type": feed_type, "source_url": url, "normalized_url": url, "ats_title": title}
    if evidence == "blocked_listing":
        feed["listing_url"] = "https://www.linkedin.com/jobs/view/123"
    job_title = "Office Manager" if evidence == "different_job_role" else title
    job_url = {
        "different_fetched_requisition": url.replace("/1", "/2"),
        "different_fetched_board": url.replace("/late/", "/acme/"),
    }.get(evidence, url)
    runs.write_jsonl(path / "postings.jsonl", [{
        "candidate": feed, "job": {"apply_url": job_url, "title": job_title}, "identity_key": candidate_identity(feed),
    }])

    if evidence == "unreadable_postings":
        read_jsonl = runs.read_jsonl_skipping_damaged

        def read_with_unreadable_snapshot(document):
            if document == path / "postings.jsonl":
                raise OSError("old posting snapshot is unreadable")
            return read_jsonl(document)

        monkeypatch.setattr(runs, "read_jsonl_skipping_damaged", read_with_unreadable_snapshot)

    assert (_discover_input(run_id) != digest_without_posting) is recovered
    result = discover_ats(run_id)
    expected_demand = recovered or evidence == "already_current"
    assert result["seeds_queried"] == 1
    assert result["demand_boards"] == int(expected_demand)
    assert runs.read_jsonl(path / DEMAND_BOARDS_FILE) == ([{"board": "greenhouse:late"}] if expected_demand else [])
    if recovered:
        assert discover_ats(run_id)["demand_boards"] == 1


@pytest.mark.parametrize(("evidence", "recovered"), [
    ("matching", True),
    ("report_other_group", False),
    ("report_zero_matches", False),
    ("report_skipped", False),
    ("report_other_board", False),
    ("report_unreadable", False),
    ("different_board_on_same_tenant", False),
    ("different_requisition", False),
    ("different_snapshot_requisition", False),
    ("missing_snapshot_candidate", False),
    ("unverified_snapshot_candidate", False),
    ("unverified_current_candidate", False),
    ("unrelated_fetched_title", False),
    ("unrelated_current_title", False),
    ("missing_profile_snapshot", False),
    ("not_fetched", False),
    ("already_migrated", False),
])
def test_legacy_board_report_demand_requires_exact_confirmed_family_posting(evidence, recovered, monkeypatch):
    from ultron.stages.candidates import candidate_identity
    from ultron.stages.discover import BOARD_REPORT_FILE, DEMAND_BOARDS_FILE, discover_ats

    title = "Senior ML Engineer"
    run_id = _setup(
        _board_handler({"acme": "Office Manager"}),
        [_seed("greenhouse", "acme", priority=1)],
        overrides={"max_seeds_per_run": 1},
    )
    path = runs.run_dir(run_id)
    board = "workday:employer.wd3.myworkdayjobs.com/Careers"
    url = "https://employer.wd3.myworkdayjobs.com/Careers/job/Spain/ML-Engineer_R001234"
    candidate = {
        "source_type": "ats_api", "source_key": board, "source_url": url, "normalized_url": url,
        "ats_title": title, "unverified_employer": False,
    }
    current = dict(candidate)
    if evidence == "unverified_current_candidate":
        current["unverified_employer"] = True
    if evidence == "unrelated_current_title":
        current["ats_title"] = "Office Manager"
    runs.write_jsonl(path / "candidates.jsonl", [current])
    report = {
        "seed_key": board if evidence != "report_other_board" else board.lower(),
        "group": "other" if evidence == "report_other_group" else "demand",
        "listed": 5,
        "matched": 0 if evidence == "report_zero_matches" else 1,
        "skipped": evidence == "report_skipped",
    }
    runs.write_jsonl(path / BOARD_REPORT_FILE, [report])
    if evidence == "report_unreadable":
        old_read_jsonl = runs.read_jsonl_skipping_damaged

        def read_with_unreadable_report(document):
            if document == path / BOARD_REPORT_FILE:
                raise OSError("old board report is unreadable")
            return old_read_jsonl(document)

        monkeypatch.setattr(runs, "read_jsonl_skipping_damaged", read_with_unreadable_report)
    runs.mark_stage(run_id, "discover_ats")
    if evidence != "not_fetched":
        runs.mark_stage(run_id, "fetch")
    if evidence == "missing_profile_snapshot":
        load_run = runs.load_run

        def run_without_snapshot(requested_id):
            return {**load_run(requested_id), "profile_snapshot": None}

        monkeypatch.setattr(runs, "load_run", run_without_snapshot)
    if evidence == "already_migrated":
        runs.write_jsonl(path / DEMAND_BOARDS_FILE, [])
    posting_url = {
        "different_board_on_same_tenant": url.replace("/Careers/", "/careers/"),
        "different_requisition": url.replace("_R001234", "_R001235"),
    }.get(evidence, url)
    posting = {
        "candidate": candidate,
        "job": {
            "apply_url": posting_url,
            "title": "Office Manager" if evidence == "unrelated_fetched_title" else title,
        },
        "identity_key": candidate_identity(candidate),
    }
    if evidence == "different_snapshot_requisition":
        posting["identity_key"] = candidate_identity({**candidate, "source_url": url.replace("_R001234", "_R001235")})
    if evidence == "missing_snapshot_candidate":
        posting.pop("candidate")
    if evidence == "unverified_snapshot_candidate":
        posting["candidate"]["unverified_employer"] = True
    runs.write_jsonl(path / "postings.jsonl", [posting])

    assert discover_ats(run_id)["demand_boards"] == int(recovered)
    assert runs.read_jsonl(path / DEMAND_BOARDS_FILE) == ([{"board": board}] if recovered else [])
    if recovered:
        assert discover_ats(run_id)["demand_boards"] == 1
