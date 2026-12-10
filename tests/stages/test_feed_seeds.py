"""Feed-derived seeds and company proposals: relevance gating and frequency ranking."""

from __future__ import annotations

import httpx
import pytest

from ultron import seeds
from ultron.profiles import store as profiles
from ultron.stages import feeds as feeds_stage
from ultron.stages import http_factory
from ultron.stages.sweep import verify_feed_companies
from ultron.storage import runs


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _job(i: int, title: str, company: str, url: str) -> dict:
    return {"id": i, "title": title, "company_name": company, "url": url, "candidate_required_location": "Remote"}


def _run_with(monkeypatch, sources: list[dict], responses: dict[str, object]) -> str:
    monkeypatch.setattr(feeds_stage, "load_sources", lambda: sources)

    def handler(request: httpx.Request) -> httpx.Response:
        body = responses.get(request.url.host)
        if body is None:
            return httpx.Response(404)
        return httpx.Response(200, json=body) if isinstance(body, dict) else httpx.Response(200, text=body)

    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return runs.new_run(profiles.EXAMPLE_SLUG, "balanced")


REMOTIVE = [{"id": "remotive", "parser": "remotive", "url": "https://remotive.com/api/remote-jobs", "enabled": True}]
ML = "Senior Machine Learning Engineer"


def test_posting_feed_boards_need_a_relevant_row_to_become_seeds(monkeypatch):
    payload = {"jobs": [
        _job(1, ML, "Goodco", "https://boards.greenhouse.io/goodco/jobs/1"),
        _job(2, "Sales Director", "Salesco", "https://boards.greenhouse.io/salesco/jobs/2"),
        _job(3, "Account Executive", "Salesco", "https://boards.greenhouse.io/salesco/jobs/3"),
    ]}
    run_id = _run_with(monkeypatch, REMOTIVE, {"remotive.com": payload})
    out = feeds_stage.discover_feeds(run_id)
    boards = {s.board_identifier for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)}
    assert boards == {"goodco"} and out["seeds_added"] == 1
    assert out["feed_boards_irrelevant"] == 1


def test_feed_company_proposals_are_ranked_by_frequency_before_the_cut(monkeypatch):
    rows = [_job(1, ML, "Rareco", "https://rareco.example/jobs/1")]
    rows += [_job(10 + i, ML, "Busyco", f"https://busyco.example/jobs/{i}") for i in range(3)]
    rows += [_job(20 + i, ML, "Midco", f"https://midco.example/jobs/{i}") for i in range(2)]
    rows += [_job(30, "Sales Director", "Busyco", "https://busyco.example/jobs/sales")]  # not relevant: not counted
    run_id = _run_with(monkeypatch, REMOTIVE, {"remotive.com": {"jobs": rows}})
    feeds_stage.discover_feeds(run_id)
    props = runs.read_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE)
    assert [p["company"] for p in props] == ["Busyco", "Midco", "Rareco"]


def test_a_later_row_fills_the_company_domain(monkeypatch):
    rows = [_job(1, ML, "Zentro Labs", "https://github.com/zentro/jobs"),
            _job(2, ML, "Zentro Labs", "https://careers.zentrolabs.io/roles/2")]
    run_id = _run_with(monkeypatch, REMOTIVE, {"remotive.com": {"jobs": rows}})
    feeds_stage.discover_feeds(run_id)
    (prop,) = runs.read_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE)
    assert (prop["domain"], prop["source_url"]) == ("zentrolabs.io", "https://github.com/zentro/jobs")


def test_company_list_boards_are_still_saved(monkeypatch):
    sources = [{"id": "remote_es_remotes", "parser": "remote_es_remotes", "enabled": True, "company_list": True,
                "url": "https://raw.githubusercontent.com/remote-es/remotes/master/README.md"}]
    readme = "* Listco (Madrid) [Open positions](https://boards.greenhouse.io/listco)\n"
    run_id = _run_with(monkeypatch, sources, {"raw.githubusercontent.com": readme})
    assert feeds_stage.discover_feeds(run_id)["seeds_added"] == 1
    assert {s.board_identifier for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)} == {"listco"}


def test_unattended_stores_unconfirmed_guessed_boards_tagged(monkeypatch):
    gh = {"jobs": [{"id": 1, "title": ML, "absolute_url": "https://boards.greenhouse.io/novaco/jobs/1",
                    "location": {"name": "Remote"}}]}
    run_id = _run_with(monkeypatch, [], {"boards-api.greenhouse.io": gh})
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE,
                     [{"company": "Novaco", "title": "Machine Learning Engineer"}])
    out = verify_feed_companies(run_id)
    assert (out["verified"], out["unconfirmed"], out["seeds_added"]) == (0, 1, 1)
    (stored,) = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG) if profiles.EXAMPLE_SLUG in s.profiles]
    assert (stored.board_identifier, stored.tags, stored.priority) == (
        "novaco", ["ownership:unknown"], seeds.UNCONFIRMED_SEED_PRIORITY)


def test_a_feed_hint_carries_the_title_of_a_posting_that_fits_the_profile(monkeypatch):
    # Campaign C21: the title helps prioritize opening the board found by a guess.
    rows = [_job(1, "Sales Director", "Hudlo", "https://hudlo.example/jobs/1"),
            _job(2, ML, "Hudlo", "https://hudlo.example/jobs/2")]
    run_id = _run_with(monkeypatch, REMOTIVE, {"remotive.com": {"jobs": rows}})
    feeds_stage.discover_feeds(run_id)
    (prop,) = runs.read_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE)
    assert prop["title"] == ML


def test_a_title_hint_keeps_feed_priority_without_confirming_the_employer(monkeypatch):
    # Campaign C21: Hudl's board was found from a fitting feed posting but queued with the feeds and never queried.
    run_id = _run_with(monkeypatch, [], {"boards-api.greenhouse.io": {"jobs": [
        {"id": 1, "title": ML, "absolute_url": "https://boards.greenhouse.io/novaco/jobs/1",
         "location": {"name": "Remote"}}]}})
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE,
                     [{"company": "Novaco", "title": ML}])
    verify_feed_companies(run_id)
    [seed] = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG) if s.company == "Novaco"]
    assert seed.source_type == seeds.FEED_HINT_SOURCE_TYPE
    assert seeds.is_unconfirmed(seed)


def test_unattended_skips_feed_names_no_role_family_posting_named(monkeypatch):
    # Employer expansion: a bare company name can only be guessed, so it is guessed only for a fitting posting.
    requests: list[str] = []
    run_id = _run_with(monkeypatch, [], {})
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda request: requests.append(str(request.url)) or httpx.Response(404)),
        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
    )
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE, [
        {"company": "Salesco", "title": "Sales Director"},
        {"company": "Listco"},
    ])
    assert verify_feed_companies(run_id) == {"tried": 0, "verified": 0, "skipped_no_demand": 2, "aggregator_leads": 0}
    assert requests == []


def test_unattended_still_verifies_feed_names_with_a_domain(monkeypatch):
    run_id = _run_with(monkeypatch, [], {})
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE, [
        {"company": "Salesco", "title": "Sales Director", "domain": "salesco.example"},
        {"company": "Bareco", "title": "Sales Director"},
    ])
    out = verify_feed_companies(run_id)
    assert (out["tried"], out["skipped_no_demand"]) == (1, 1)


def test_unattended_verifies_role_family_feed_names_first(monkeypatch):
    run_id = _run_with(monkeypatch, [], {})
    run = runs.load_run(run_id)
    run["settings"]["new_companies_per_run"] = 1
    runs._write_run(run_id, run)
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE, [
        {"company": "Salesco", "title": "Sales Director", "domain": "salesco.example"},
        {"company": "Mlco", "title": "Senior Machine Learning Engineer"},
    ])
    hosts: list[str] = []
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda request: hosts.append(request.url.host) or httpx.Response(404)),
        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
    )
    out = verify_feed_companies(run_id)
    assert (out["tried"], out["skipped_no_demand"]) == (1, 0)
    assert hosts and "salesco.example" not in hosts  # the role-family name took the one slot


def test_a_feed_name_that_is_also_an_aggregator_employer_is_verified_once(monkeypatch):
    run_id = _run_with(monkeypatch, [], {"boards-api.greenhouse.io": {"jobs": [
        {"id": 1, "title": ML, "absolute_url": "https://boards.greenhouse.io/novaco/jobs/1",
         "location": {"name": "Remote"}}]}})
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE, [{"company": "Novaco", "title": ML}])
    out = verify_feed_companies(run_id, aggregator_rows=[{"company": "NovaCo", "title": ML}])
    assert out["tried"] == 1 and out["aggregator_leads"] == 1
    [seed] = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG) if s.company.casefold() == "novaco"]
    assert seed.company == "NovaCo"


def test_an_aggregator_lead_keeps_the_domain_and_urls_of_the_feed_row_naming_it(monkeypatch):
    run_id = _run_with(monkeypatch, [], {})
    runs.write_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE, [
        {"company": "Novaco", "domain": "novaco.io", "careers_url": "https://novaco.io/careers", "title": ML}])
    seen: list = []
    monkeypatch.setattr(seeds, "verify_proposals", lambda proposals, **kw: seen.extend(proposals) or [None] * len(proposals))
    verify_feed_companies(run_id, aggregator_rows=[{"company": "NovaCo", "title": "AI Engineer"}])
    [proposal] = seen
    assert (proposal.company, proposal.title) == ("NovaCo", "AI Engineer")
    assert (proposal.domain, proposal.careers_url) == ("novaco.io", "https://novaco.io/careers")


JUNK_NAME = "At Zentro we are looking for a Data Engineer with K8s expertise - https://jobs.lever.co/zentro/abc..."


def test_a_sentence_in_the_feed_company_field_never_names_a_seed_or_a_proposal(monkeypatch):
    # Campaign ab-fin5: a feed row whose company field held a whole sentence with a URL became the stored name.
    rows = [_job(1, ML, JUNK_NAME, "https://jobs.lever.co/zentro/1"),
            _job(2, ML, "We are hiring engineers to build our platform in Berlin and beyond", "https://busyco.example/jobs/2")]
    run_id = _run_with(monkeypatch, REMOTIVE, {"remotive.com": {"jobs": rows}})
    feeds_stage.discover_feeds(run_id)
    names = {s.board_identifier: s.company for s in seeds.load_inventory(profiles.EXAMPLE_SLUG)}
    assert names == {"zentro": "Zentro"}
    assert runs.read_jsonl(runs.run_dir(run_id) / seeds.FEED_PROPOSALS_FILE) == []


def test_a_stored_seed_with_a_sentence_for_a_name_reads_back_with_its_board_name():
    (seed,) = seeds.inventory.parse_rows([{"ats": "lever", "board_identifier": "zentro-labs", "company": JUNK_NAME}])
    assert seed.company == "Zentro Labs"
    (kept,) = seeds.inventory.parse_rows([{"ats": "lever", "board_identifier": "zentro", "company": "Zentro Labs GmbH"}])
    assert kept.company == "Zentro Labs GmbH"
    (unnamed,) = seeds.inventory.parse_rows([{"ats": "lever", "board_identifier": "zentro-labs"}])
    assert unnamed.company == "zentro-labs"  # a row without a name still reads back as its board
