"""The public employer-board index: which rows a profile reads, and how each search mode uses them."""

import json
import time

import duckdb
import httpx
import pytest
from toolkit_helpers import EMPLOYER_PAGE, offline

from ultron.core.feeds.open_index import (
    ENOUGH_IN_CITIES,
    MAX_PER_COMPANY,
    MAX_TITLES,
    family_rows,
    index_query,
    index_rows,
    title_terms,
)
from ultron.infra import remote_parquet
from ultron.infra.net import HostGate
from ultron.infra.remote_parquet import RemoteParquet, RemoteParquetError
from ultron.profiles import store as profiles
from ultron.stages import feeds as feeds_stage
from ultron.stages import http_factory, open_index, role_feeds
from ultron.stages.feed_listing import feed_listing_job, is_feed_listing
from ultron.storage import runs
from ultron.toolkit import search
from ultron.toolkit.feed_dossiers import Catalog
from ultron.toolkit.inspect import run_context

SCHEMA = {"title": "VARCHAR", "company": "VARCHAR", "location": "VARCHAR", "url": "VARCHAR", "ats_type": "VARCHAR",
          "country_iso": "VARCHAR", "region": "VARCHAR", "is_remote": "BOOLEAN", "workplace_type": "VARCHAR",
          "posted_at": "VARCHAR", "application_deadline": "VARCHAR", "is_stale": "BOOLEAN", "description": "VARCHAR"}
ONSITE = {"criteria": {
    "target_titles": ["Demand Planner", "Analista de Logística"], "exclusion_terms": ["gerente"],
    "seniority": {"excluded_terms": ["intern"]}, "remote_policy": {"required": "any"},
    "location_scope": {"preferred": ["Monterrey", "Mexico"], "eligibility_terms": ["mexico", "monterrey"]}}}
REMOTE = {"criteria": {
    "target_titles": ["AI Engineer"], "remote_policy": {"required": "full_remote"},
    "location_scope": {"preferred": ["Spain", "Remote EU"], "eligibility_terms": []}}}


def _row(title="Demand Planner", **changes):
    return {"title": title, "company": "Acme", "location": "Monterrey, Mexico",
            "url": f"https://acme.wd1.myworkdayjobs.com/jobs/job/x/{abs(hash((title, str(changes))))}",
            "ats_type": "workday", "country_iso": "MX", "region": "North America", "is_remote": None,
            "workplace_type": None, "posted_at": "2026-12-20T00:00:00Z", "application_deadline": None,
            "is_stale": False, "description": "Plan demand for the northern plants. " * 5, **changes}


@pytest.fixture(autouse=True)
def _use_the_index(monkeypatch):
    monkeypatch.setattr(open_index, "index_query", index_query)


@pytest.fixture
def snapshot(tmp_path, monkeypatch):
    """Write rows as a local index and point the stage at it."""
    def write(rows):
        path = tmp_path / "index.parquet"
        with duckdb.connect() as conn:
            conn.execute(f"CREATE TABLE jobs ({', '.join(f'{k} {v}' for k, v in SCHEMA.items())})")
            conn.executemany(f"INSERT INTO jobs VALUES ({', '.join('?' * len(SCHEMA))})",
                             [[row[key] for key in SCHEMA] for row in rows])
            conn.execute(f"COPY jobs TO '{path.as_posix()}' (FORMAT parquet)")
        monkeypatch.setattr(open_index, "SNAPSHOT_URL", path.as_posix())
    return write


def test_only_open_employer_postings_of_the_market_and_role_are_read(snapshot):
    snapshot([
        _row(), _row("ANALISTA DE LOGISTICA"),
        _row("Demand Planner Intern"), _row("Gerente Demand Planner"), _row("Nurse"),
        _row(country_iso="US"), _row(is_stale=True), _row(ats_type="builtin"),
        _row(url="https://jobs.smartrecruiters.com/Acme/1"), _row(url="http://acme.example/1"),
    ])
    status, rows = open_index.open_index_rows(ONSITE)
    assert status == {"status": "ok"}
    assert sorted(row["title"] for row in rows) == ["ANALISTA DE LOGISTICA", "Demand Planner"]
    assert rows[0]["source"] == "open_index" and rows[0]["posted"] == "2026-12-20"


def test_a_remote_profile_reads_its_region_and_never_onsite_postings(snapshot):
    base = {"country_iso": "ES", "region": "Europe", "location": "Spain"}
    snapshot([
        _row("AI Engineer", **base, company="unknown mode"),
        _row("AI Engineer", **{**base, "country_iso": "DE"}, is_remote=True, company="remote in europe"),
        _row("AI Engineer", **{**base, "country_iso": None}, workplace_type="remote", company="remote anywhere"),
        _row("AI Engineer", **base, workplace_type="onsite", company="onsite"),
        _row("AI Engineer", **{**base, "country_iso": "DE"}, company="germany, mode unknown"),
        _row("AI Engineer", country_iso="US", is_remote=True, company="remote in the us"),
        _row("Retail Engineer", **base, company="ai only inside a word"),
    ])
    _status, rows = open_index.open_index_rows(REMOTE)
    assert {row["company_name"] for row in rows} == {"unknown mode", "remote in europe", "remote anywhere"}


def test_a_remote_posting_named_only_by_its_location_is_read(snapshot):
    def posting(company, location, country, region):
        return _row("AI Engineer", company=company, location=location, country_iso=country, region=region,
                    ats_type="greenhouse", url=f"https://boards.greenhouse.io/{company.lower()}/jobs/1")
    snapshot([
        posting("Region", "Remote - Europe", None, None), posting("Wide", "Europe", None, None),
        posting("Several", "Tel Aviv, Israel; Remote - Europe", "IL", "Asia"),
        posting("Office", "Milano, Europe, Italy", "IT", "Europe"),
        posting("Elsewhere", "Remote - United States", "US", "North America"),
    ])
    _status, rows = open_index.open_index_rows(REMOTE, broad=True)
    assert {row["company_name"] for row in rows} == {"Region", "Wide", "Several"}


def test_a_second_search_the_same_day_uses_the_cache(snapshot, monkeypatch):
    snapshot([_row()])
    open_index.open_index_rows(ONSITE)
    monkeypatch.setattr(open_index, "RemoteParquet", None)
    status, rows = open_index.open_index_rows(ONSITE)
    assert status == {"status": "cached"} and len(rows) == 1


def test_an_unreadable_index_or_a_spent_window_costs_only_this_source(snapshot):
    status, rows = open_index.open_index_rows(ONSITE)
    assert status["status"] == "failed" and rows == []
    snapshot([_row()])
    assert open_index.open_index_rows(ONSITE, deadline=time.monotonic() - 1) == (
        {"status": "failed", "error": "timeout"}, [])
    # A failure is not cached: the next search reads the index.
    assert open_index.open_index_rows(ONSITE)[0] == {"status": "ok"}


def test_an_unwritable_home_costs_only_this_source(monkeypatch):
    def denied(*_args, **_kwargs):
        raise PermissionError
    monkeypatch.setattr(open_index, "RemoteParquet", denied)
    assert open_index.open_index_rows(ONSITE) == ({"status": "failed", "error": "PermissionError"}, [])


def test_a_query_past_its_allowance_is_interrupted(snapshot, tmp_path):
    snapshot([_row()])
    with RemoteParquet(open_index.SNAPSHOT_URL, tmp_path / "ext", timeout=60) as reader:
        reader._interrupt()
        with pytest.raises(RemoteParquetError, match="timeout"):
            reader.rows(("title",), "true", [])


def test_an_oversized_index_is_cut_or_refused(snapshot, tmp_path, monkeypatch):
    snapshot([_row(description="x" * 500), _row(company="Second")])
    with RemoteParquet(open_index.SNAPSHOT_URL, tmp_path / "ext", timeout=60) as reader:
        monkeypatch.setattr(remote_parquet, "MAX_CELL_CHARS", 100)
        assert len(reader.rows(("description",), "true", [])[0]["description"]) == 100
        monkeypatch.setattr(remote_parquet, "MAX_TOTAL_CHARS", 50)
        with pytest.raises(RemoteParquetError, match="too_large"):
            reader.rows(("description",), "true", [])
        monkeypatch.setattr(remote_parquet, "MAX_TOTAL_CHARS", 10_000)
        monkeypatch.setattr(remote_parquet, "MAX_ROWS", 1)
        with pytest.raises(RemoteParquetError, match="too_large"):
            reader.rows(("title",), "true", [])


def test_profiles_without_a_role_or_a_known_place_are_not_queried():
    assert index_query({"criteria": {"location_scope": {"preferred": ["Mexico"]}}}) is None
    nowhere = {"criteria": {**ONSITE["criteria"], "location_scope": {"preferred": [], "eligibility_terms": []}}}
    assert open_index.open_index_rows(nowhere) == ({"status": "no_query"}, [])


def test_profile_text_is_bound_never_written_into_the_query():
    hostile = "planner') OR 1=1 --"
    query = index_query({"criteria": {**ONSITE["criteria"], "target_titles": [hostile]}})
    assert "1=1" not in query.where and "planner" not in query.where and "planner" in query.params


def test_filler_words_do_not_select_titles():
    assert title_terms({"criteria": {"target_titles": ["Senior Analista de la Demanda"]}})[0] == ("analista", "demanda")


def test_too_many_titles_are_sampled_over_the_whole_file():
    kept = family_rows(ONSITE, [{"row": i, "title": "Demand Planner"} for i in range(MAX_TITLES * 2)])
    assert len(kept) == MAX_TITLES and kept[0] == 0 and kept[-1] > MAX_TITLES * 1.9


def test_home_cities_come_first_and_no_employer_fills_the_list():
    away = _row(location="Cancun, Mexico", company="Away", posted_at="2026-12-21", row=0)
    many = [_row(f"Demand Planner {i}", row=i) for i in range(MAX_PER_COMPANY + 3)]
    rows = index_rows(ONSITE, [away, *many, many[0]])
    assert [r["company_name"] for r in rows] == ["Acme"] * MAX_PER_COMPANY + ["Away"]


@pytest.mark.parametrize(("domain", "accepted"), [("acme.example", True), ("other.example", False), ("", False)])
def test_an_index_posting_must_stay_on_the_site_the_index_named(domain, accepted):
    assert is_feed_listing({"source_type": "feed:open_index", "domain": "acme.example"}, domain) is accepted


def _example_row(url="https://careers.acme.example/jobs/42"):
    return {"title": "Senior Machine Learning Engineer", "company_name": "Acme", "url": url, "location": "Spain",
            "remote_hint": "remote", "posted": "2026-12-20", "valid_through": "", "source": "open_index"}


def test_a_full_sweep_adds_index_postings_without_new_boards(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    rows = [_example_row(), _example_row("https://boards.greenhouse.io/newco/jobs/7")]
    monkeypatch.setattr(feeds_stage, "open_index_rows", lambda _profile: ({"status": "ok"}, rows))
    monkeypatch.setattr(feeds_stage, "load_sources", list)
    monkeypatch.setattr(feeds_stage, "_role_search_batches", lambda *_: iter(()))
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    result = feeds_stage.discover_feeds(run_id)
    assert result["candidates"] == 2 and result["seeds_added"] == 0 and result["company_hints"] == 0
    found = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert {row["source_type"] for row in found} == {"feed:open_index"}


def test_a_failed_index_is_reported_and_the_sweep_goes_on(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    monkeypatch.setattr(feeds_stage, "open_index_rows", lambda _p: ({"status": "failed", "error": "timeout"}, []))
    monkeypatch.setattr(feeds_stage, "load_sources", list)
    monkeypatch.setattr(feeds_stage, "_role_search_batches", lambda *_: iter(()))
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    assert feeds_stage.discover_feeds(run_id)["sources_failed"] == 1
    errors = (runs.run_dir(run_id) / feeds_stage.ERRORS_FILE).read_text(encoding="utf-8")
    assert json.loads(errors.splitlines()[0]) == {"source": "open_index", "error": "timeout"}


def test_quick_lists_index_postings_for_reading(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    http_factory.set_test_overrides(transport=httpx.MockTransport(lambda _: httpx.Response(200, text=EMPLOYER_PAGE)))
    monkeypatch.setattr(search, "SOURCES", ())
    monkeypatch.setattr(search, "local_feeds", list)
    monkeypatch.setattr(search, "search_seeds", lambda _run: ([], 0, 0))
    monkeypatch.setattr(search, "open_index_rows", lambda _p, deadline: ({"status": "ok"}, [_example_row()]))
    run = run_context(profiles.EXAMPLE_SLUG, "fast")
    found = search.discover_sources(run, role_feeds.query_terms(run["profile_snapshot"]), HostGate(), None)
    assert found.sources["open_index"] == {"status": "ok", "results": 1}
    assert [(d["status"], d["source"]) for d in found.dossiers] == [("listed", "open_index")]


def test_only_pages_that_need_a_browser_carry_the_index_text(snapshot):
    snapshot([_row(company="Read on its page"), _row(company="Script page", ats_type="oracle",
                                                     url="https://acme.fa.us2.oraclecloud.com/job/7")])
    _status, rows = open_index.open_index_rows(ONSITE)
    assert {row["company_name"]: "description" in row for row in rows} == {"Read on its page": False, "Script page": True}
    assert not any("needs_text" in row for row in rows)


@pytest.mark.parametrize(("deadline", "is_open"), [("", True), ("2020-01-01", False)])
def test_an_index_text_becomes_the_posting_without_a_request(deadline, is_open):
    row = {**_example_row(), "description": "Build ranking models with the research team. " * 5, "valid_through": deadline}
    candidate = feeds_stage._candidate({"id": "open_index"}, row, feeds_stage._posting_like(row), urls=[row["url"]])
    job = feed_listing_job(candidate)
    assert (job.title, job.company, job.apply_url) == (row["title"], "Acme", row["url"])
    assert job.remote_text == "remote" and job.apply_available is is_open


def test_onsite_postings_elsewhere_leave_once_the_home_cities_supply_enough():
    near = [_row(f"Demand Planner {i}", company=f"Near {i}", row=i) for i in range(ENOUGH_IN_CITIES)]
    far = [_row(company="Far", location="Tijuana, Mexico", row=1),
           _row(company="Remote", location="Tijuana, Mexico", is_remote=True, row=2),
           _row(company="Country", location="Mexico", row=3)]
    assert {r["company_name"] for r in index_rows(ONSITE, [*near[1:], *far])} >= {"Far", "Remote", "Country"}
    kept = {r["company_name"] for r in index_rows(ONSITE, [*near, *far])}
    assert "Far" not in kept and {"Remote", "Country"} <= kept
    everywhere = {r["company_name"] for r in index_rows(ONSITE, [*near, *far], whole_country=True)}
    assert {"Far", "Remote", "Country"} <= everywhere


def test_profiles_that_differ_only_in_their_city_do_not_share_results(snapshot):
    snapshot([_row(f"Demand Planner {i}", company=f"North {i}") for i in range(ENOUGH_IN_CITIES)]
             + [_row(company="West", location="Guadalajara, Mexico")])
    scope = {"preferred": ["Guadalajara", "Mexico"], "eligibility_terms": ["mexico", "guadalajara"]}
    west = {"criteria": {**ONSITE["criteria"], "location_scope": scope}}
    assert "West" not in {row["company_name"] for row in open_index.open_index_rows(ONSITE)[1]}
    status, rows = open_index.open_index_rows(west)
    assert status == {"status": "ok"} and rows[0]["company_name"] == "West"


def test_one_large_employer_at_home_does_not_push_out_other_cities():
    near = [_row(f"Demand Planner {i}", row=i) for i in range(ENOUGH_IN_CITIES)]
    rows = index_rows(ONSITE, [*near, _row(company="Far", location="Tijuana, Mexico", row=99)])
    assert [r["company_name"] for r in rows] == ["Acme"] * MAX_PER_COMPANY + ["Far"]


@pytest.mark.parametrize(("scope", "inside", "outside"), [
    ("Remote LATAM", {"MX", "CR", "BR"}, {"US", "CA", "ES"}), ("Remote APAC", {"AU", "NZ", "IN"}, {"US", "AE", "ES"})])
def test_a_wide_region_reads_all_its_countries_and_no_others(snapshot, scope, inside, outside):
    snapshot([_row("AI Engineer", company=code, country_iso=code, region="any", is_remote=True)
              for code in sorted(inside | outside)])
    profile = {"criteria": {**REMOTE["criteria"], "location_scope": {"preferred": [scope], "eligibility_terms": []}}}
    assert {row["company_name"] for row in open_index.open_index_rows(profile)[1]} == inside


def test_gather_reads_a_script_page_from_the_index_without_a_request(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    text = "Build ranking models with the research team. Remote in Spain. " * 5
    url = "https://acme.fa.us2.oraclecloud.com/job/7"
    rows = [_example_row(), {**_example_row(url), "company_name": "Script page", "description": text}]
    monkeypatch.setattr(search, "SOURCES", ())
    monkeypatch.setattr(search, "local_feeds", list)
    monkeypatch.setattr(search, "search_seeds", lambda _run: ([], 0, 0))
    monkeypatch.setattr(search, "open_index_rows", lambda _p, deadline: ({"status": "ok"}, rows))
    run = run_context(profiles.EXAMPLE_SLUG, "fast")
    found = search.discover_sources(run, role_feeds.query_terms(run["profile_snapshot"]), HostGate(), None,
                                    include_listings=True)
    [item] = found.listings
    assert item.reviewable and (item.dossier["url"], item.dossier["source"]) == (url, "open_index")
    opened, caches = [], []
    remaining = Catalog(found.listings, {}).reuse(
        [{**row, "kind": "posting"} for row in found.dossiers], opened, caches)
    assert [row["url"] for row in remaining] == [_example_row()["url"]]
    assert [row["url"] for row in opened] == [url] and caches[0]["source_type"] == "feed:open_index"
