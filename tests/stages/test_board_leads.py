"""Board leads harvested from earlier runs: the ToS guard, harvesting, domain guessing and vendor deferral."""

from __future__ import annotations

import json
from contextlib import closing

import httpx
import pytest

from ultron import seeds
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import HttpClient
from ultron.seeds.guesses import LOW_YIELD_VENDORS, PROBE_VENDORS, domain_slug_guesses
from ultron.stages import board_leads
from ultron.stages.board_leads import (
    BoardLead,
    collect_board_leads,
    harvest_board_leads,
    record_lead_outcomes,
    row_lead,
    verify_board_leads,
    verify_leads,
)
from ultron.storage import board_catalog, ledger, runs

GREENHOUSE_JOBS = json.dumps({"jobs": [{"id": 1, "title": "Financial Controller", "absolute_url":
                                        "https://boards.greenhouse.io/acme/jobs/1", "location": {"name": "Remote"},
                                        "updated_at": "2026-12-01T00:00:00Z"}]}).encode()


def _client(seen: list[str], handler=None) -> HttpClient:
    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return handler(request) if handler else httpx.Response(404)

    return HttpClient(max_requests=200, max_requests_per_host=200, min_interval_per_host=0.0,
                      transport=httpx.MockTransport(recording), resolver=lambda h, p: ["93.184.216.34"],
                      sleep=lambda s: None)


def _write_run(run_id: str, files: dict[str, list[dict]]) -> None:
    folder = runs.run_dir(run_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.json").write_text(json.dumps({"run_id": run_id, "profile_slug": "p", "settings": {}}),
                                     encoding="utf-8")
    for name, rows in files.items():
        runs.write_jsonl(folder / name, rows)


# --- ToS guard --------------------------------------------------------------------------------------


@pytest.mark.parametrize("row", [
    {"company": "Proxify", "domain": "proxify.io", "source_url": "https://www.workingnomads.com/job/go/1/"},
    {"company": "Acme", "ats": "greenhouse", "board": "acme", "source_url": "https://www.linkedin.com/jobs/1"},
    {"company": "Acme", "ats": "greenhouse", "board": "acme", "careers_url": "https://jobs.indeed.com/x"},
    {"company": "Acme", "domain": "acme.com", "source_url": "https://www.welcometothejungle.com/en/companies/acme"},
    {"company": "Acme", "domain": "acme.com", "source_url": "https://www.infojobs.net/oferta/1"},
    {"company": "Acme", "domain": "acme.com", "source_url": "https://remote.es/companies/acme"},
    {"company": "Acme", "ats": "smartrecruiters", "board": "acme"},
    {"company": "Acme", "ats": "comeet", "board": "acme"},
    {"company": "Acme", "ats": "workday", "board": "acme.linkedin.com/External"},
    {"company": "Glassdoor", "domain": "glassdoor.com"},
    {"company": "Arbeitnow", "domain": "arbeitnow.com"},  # an aggregator, not an employer
    {"company": "Acme", "domain": "boards.greenhouse.io"},
    {"source_type": "ats_api", "source_url": "https://boards.greenhouse.io/acme/jobs/1", "ats_company": "Acme"},
    {"source_type": "web_search", "source_url": "https://www.linkedin.com/jobs/view/1", "company_hint": "Acme"},
    # A retired or disabled feed never seeds a lead, even with a vendor URL.
    {"source_type": "feed:workingnomads", "source_url": "https://boards.greenhouse.io/acme/jobs/1"},
    {"source_type": "feed:reed", "source_url": "https://jobs.lever.co/acme/1", "company_hint": "Acme"},
    {"source_type": "feed:themuse", "source_url": "https://jobs.lever.co/acme/1", "company_hint": "Acme"},
    {"source_type": "employer_page", "source_url": "https://jobs.lever.co/acme/1", "company_hint": "Acme"},
    "not a row",
])
def test_rows_linking_blocked_sources_or_unsupported_vendors_give_no_lead(row):
    assert row_lead(row, board_leads.enabled_feed_ids()) is None


def test_allowed_rows_give_board_and_domain_leads():
    assert row_lead({"company": "Acme", "ats": "Greenhouse", "board": "acme",
                     "source_url": "https://www.arbeitnow.com/jobs/acme"}) == BoardLead(
        "board:greenhouse:acme", "Acme", ats="greenhouse", board="acme")
    hit = {"source_type": "web_search", "source_url": "https://jobs.lever.co/acme/123", "company_hint": "Acme"}
    assert row_lead(hit).key == "board:lever:acme"
    feed_hit = {**hit, "source_type": "feed:arbeitnow"}
    assert row_lead(feed_hit) is None and row_lead(feed_hit, board_leads.enabled_feed_ids()).key == "board:lever:acme"
    assert row_lead({"company": "Acme", "domain": "https://careers.acme.co.uk/"}) == BoardLead(
        "domain:acme.co.uk", "Acme", domain="acme.co.uk")


def test_a_blocked_lead_never_produces_a_request():
    """Run folders holding only rows from forbidden sites: nothing is harvested and the client sends nothing."""
    _write_run("20261201-100000-aaaaaa", {
        seeds.FEED_PROPOSALS_FILE: [
            {"company": "Proxify", "domain": "proxify.io", "source_url": "https://www.workingnomads.com/job/go/1/"},
            {"company": "Acme", "ats": "smartrecruiters", "board": "acme"},
        ],
        "candidates.jsonl": [{"source_type": "web_search", "company_hint": "Acme",
                              "source_url": "https://www.glassdoor.com/job-listing/acme"}],
    })
    seen: list[str] = []
    leads = collect_board_leads(set())
    assert leads == []
    assert verify_board_leads(leads, client=_client(seen), timeout=5).stored == []
    assert seen == []


# --- harvesting -------------------------------------------------------------------------------------


def test_harvest_dedupes_skips_known_boards_and_companies_and_ranks_by_sightings():
    _write_run("20261201-100000-aaaaaa", {
        seeds.SEARCH_PROPOSALS_FILE: [{"company": "Beta", "ats": "lever", "board": "beta"},
                                      {"company": "Known", "ats": "greenhouse", "board": "known"}],
        "candidates.jsonl": [{"source_type": "feed:arbeitnow", "company_hint": "Gamma",
                              "source_url": "https://boards.greenhouse.io/gamma/jobs/7"}],
    })
    _write_run("20261202-100000-bbbbbb", {
        seeds.FEED_PROPOSALS_FILE: [{"company": "Gamma", "ats": "greenhouse", "board": "gamma"},
                                    {"company": "Delta GmbH", "domain": "delta.de"},
                                    {"company": "Known Co", "domain": "known.com"},
                                    {"company": "Skipped", "domain": "skipped.com"}],
    })
    boards, domains = harvest_board_leads(
        ["20261202-100000-bbbbbb", "20261201-100000-aaaaaa", "not-a-run-id"],
        known_boards=frozenset({"greenhouse:known"}), known_companies=frozenset({seeds.company_key("Known Co")}),
        skip=frozenset({"domain:skipped.com"}),
    )
    assert [lead.key for lead in boards] == ["board:greenhouse:gamma", "board:lever:beta"]
    assert [lead.key for lead in domains] == ["domain:delta.de"]


def test_collect_board_leads_leaves_out_inventory_boards_and_caps_each_kind(monkeypatch):
    seeds.add_seeds([AtsBoardSeed(seed_id="lever:beta", company="Beta", ats="lever", board_identifier="beta",
                                  verification={"method": "explicit"})], profile_slug="p")
    rows = [{"company": f"C{i}", "ats": "greenhouse", "board": f"c{i}"} for i in range(5)]
    rows += [{"company": "Beta", "ats": "lever", "board": "beta"}]
    rows += [{"company": f"D{i}", "domain": f"d{i}.com"} for i in range(5)]
    _write_run("20261201-100000-aaaaaa", {seeds.SEARCH_PROPOSALS_FILE: rows})
    monkeypatch.setattr(board_leads, "BOARD_LEADS_PER_RUN", 2)
    monkeypatch.setattr(board_leads, "DOMAIN_LEADS_PER_RUN", 1)
    leads = collect_board_leads({("greenhouse", "c0")})
    assert [lead.key for lead in leads] == ["board:greenhouse:c1", "board:greenhouse:c2", "domain:d0.com"]


# --- verification -----------------------------------------------------------------------------------


def test_domain_slug_guesses_split_low_yield_vendors():
    primary = domain_slug_guesses("https://careers.acme.com")
    deferred = domain_slug_guesses("acme.com", low_yield=True)
    assert {slug for _vendor, slug in primary + deferred} == {"acme"}
    assert [v for v, _ in primary] == [v for v in PROBE_VENDORS if v not in LOW_YIELD_VENDORS]
    assert {v for v, _ in deferred} == LOW_YIELD_VENDORS
    assert domain_slug_guesses("") == []


def _hosts(urls: list[str]) -> list[str]:
    return [httpx.URL(url).host for url in urls]


def test_domain_leads_guess_low_yield_vendors_last_and_only_for_a_few_leads(monkeypatch):
    monkeypatch.setattr(board_leads, "DEFERRED_LEADS_PER_RUN", 1)
    seen: list[str] = []
    leads = [BoardLead("domain:alpha.com", "Alpha", domain="alpha.com"),
             BoardLead("domain:beta.com", "Beta", domain="beta.com")]
    found, spent = verify_leads(leads, client=_client(seen), timeout=5)
    assert not spent and found.stored == [] and found.verified == 0
    hosts = _hosts(seen)
    # No careers page or lead source is ever opened: only vendor hosts.
    assert not any(host.endswith(("alpha.com", "beta.com")) for host in hosts)
    low_yield = [i for i, url in enumerate(seen) if any(v in url for v in ("homerun", "breezy", "jobvite",
                                                                         "bamboohr", "jazz", "factorial"))]
    assert low_yield and min(low_yield) > max(i for i, url in enumerate(seen) if "beta" in url and i not in low_yield)
    assert all("alpha" in seen[i] for i in low_yield)  # only the first lead gets the deferred pass
    assert found.outcomes == {"domain:alpha.com": "no_board_found", "domain:beta.com": "no_board_found"}


def test_a_verified_board_lead_is_stored_as_a_lead_with_its_postings():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, content=GREENHOUSE_JOBS)
        return httpx.Response(404)

    lead = BoardLead("board:greenhouse:acme", "Acme", ats="greenhouse", board="acme")
    found, spent = verify_leads([lead], client=_client(seen, handler), timeout=5)
    assert not spent and found.verified == 1
    assert [(s.seed_id, s.source_type) for s in found.stored] == [("greenhouse:acme", board_leads.LEAD_SOURCE_TYPE)]
    assert not seeds.is_unconfirmed(found.stored[0])
    assert list(found.prefetched) == ["greenhouse:acme"]
    assert found.outcomes == {"board:greenhouse:acme": "verified"}
    assert set(_hosts(seen)) == {"boards-api.greenhouse.io"}


def test_tried_leads_are_remembered_and_skipped(monkeypatch):
    with closing(ledger.connect()) as conn, conn:
        pass  # the ledger exists after a first finalize
    lead = BoardLead("board:greenhouse:gone", "Gone", ats="greenhouse", board="gone")
    found = verify_board_leads([lead], client=_client([]), timeout=5)
    record_lead_outcomes(found.outcomes, seeds_saved=True)
    with closing(ledger.connect()) as conn:
        assert "board:greenhouse:gone" in board_catalog.leads_to_skip(conn)
    _write_run("20261201-100000-aaaaaa", {seeds.SEARCH_PROPOSALS_FILE: [
        {"company": "Gone", "ats": "greenhouse", "board": "gone"}]})
    assert collect_board_leads(set()) == []


def test_verified_leads_stay_retryable_when_their_seeds_were_not_saved():
    with closing(ledger.connect()) as conn, conn:
        pass
    record_lead_outcomes({"board:greenhouse:acme": "verified", "board:lever:gone": "no_board_found"},
                         seeds_saved=False)
    with closing(ledger.connect()) as conn:
        assert board_catalog.leads_to_skip(conn) == {"board:lever:gone"}
    record_lead_outcomes({"board:greenhouse:acme": "verified"}, seeds_saved=True)
    with closing(ledger.connect()) as conn:
        assert "board:greenhouse:acme" in board_catalog.leads_to_skip(conn)


def test_a_lead_verified_while_the_seed_file_is_corrupt_is_tried_again(tmp_path, monkeypatch):
    from ultron.profiles import store as profiles
    from ultron.stages import http_factory
    from ultron.stages.expansion import verify_search_proposals

    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    with closing(ledger.connect()) as conn, conn:
        pass
    _write_run("20261101-100000-aaaaaa", {seeds.SEARCH_PROPOSALS_FILE: [
        {"company": "Acme", "ats": "greenhouse", "board": "acme"}]})

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, content=GREENHOUSE_JOBS)
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    monkeypatch.setattr(seeds, "add_seeds", lambda *a, **k: (_ for _ in ()).throw(seeds.SeedFileError("corrupt")))
    out = verify_search_proposals(runs.load_run(run_id), runs.run_dir(run_id), timeout=5, country_scope="EU")
    assert out.verified == 1 and out.added == 0
    with closing(ledger.connect()) as conn:
        assert "board:greenhouse:acme" not in board_catalog.leads_to_skip(conn)


def test_budget_blocked_domain_guesses_are_not_recorded_as_no_board_found(monkeypatch):
    from ultron.infra.net import RequestBudgetExceeded
    from ultron.seeds import verify

    def blocked(ats, board, **_kwargs):
        raise RequestBudgetExceeded("spent", scope="vendor", vendor=ats)

    monkeypatch.setattr(verify, "fetch_vendor_jobs", blocked)
    lead = BoardLead("domain:acme.com", "Acme", domain="acme.com")
    found, spent = verify_leads([lead], client=_client([]), timeout=5)
    assert not spent and found.outcomes == {}  # unchecked: neither tried now nor in the deferred pass


def test_a_deferred_domain_lead_blocked_by_the_budget_stays_unchecked(monkeypatch):
    from ultron.infra.net import RequestBudgetExceeded
    from ultron.seeds import verify

    low_yield: list[str] = []

    def fetch(ats, board, **_kwargs):
        if ats in LOW_YIELD_VENDORS:
            low_yield.append(ats)
            raise RequestBudgetExceeded("spent", scope="host", host=f"{ats}.example")
        raise verify.AtsClientError("not_found")

    monkeypatch.setattr(verify, "fetch_vendor_jobs", fetch)
    lead = BoardLead("domain:acme.com", "Acme", domain="acme.com")
    found, _spent = verify_leads([lead], client=_client([]), timeout=5)
    assert low_yield and found.outcomes == {}


def test_leads_to_skip_rules():
    from datetime import UTC, datetime, timedelta

    with closing(ledger.connect()) as conn:
        with conn:
            board_catalog.record_lead_attempts(conn, {"a": "verified", "b": "no_board_found"})
        later = datetime.now(UTC) + board_catalog.LEAD_RETRY_AFTER + timedelta(days=1)
        assert board_catalog.leads_to_skip(conn, later) == {"a"}  # b may be retried once its wait is over
        with conn:
            board_catalog.record_lead_attempts(conn, {"b": "no_board_found"})
        assert board_catalog.leads_to_skip(conn, later) == {"a", "b"}  # two tries: never again


# --- discover -------------------------------------------------------------------------------------------


def test_discover_verifies_an_earlier_runs_lead_sweeps_it_and_writes_its_listing(tmp_path, monkeypatch):
    from ultron.profiles import store as profiles
    from ultron.stages import http_factory
    from ultron.stages.discover import discover_ats

    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    _write_run("20261101-100000-aaaaaa", {seeds.SEARCH_PROPOSALS_FILE: [
        {"company": "Acme", "ats": "greenhouse", "board": "acme"},
        {"company": "Proxify", "ats": "greenhouse", "board": "proxify",
         "source_url": "https://www.workingnomads.com/job/go/1/"},
    ]})
    hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.url.host)
        if request.url.host == "boards-api.greenhouse.io" and "/acme/" in request.url.path:
            return httpx.Response(200, content=GREENHOUSE_JOBS)
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    result = discover_ats(run_id)

    assert result["search_proposals_verified"] == 1 and result["search_proposals_added"] == 1
    [stored] = [s for s in seeds.load_inventory(profiles.EXAMPLE_SLUG) if s.seed_id == "greenhouse:acme"]
    # A lead from another run is opportunistic, like a feed board: it never hides a cold start.
    assert stored.source_type == board_leads.LEAD_SOURCE_TYPE and result["seed_groups"]["feed"]["queried"] == 1
    from ultron.seeds import rounds

    assert rounds.fitting_seeds(runs.load_run(run_id))[0] == 0
    assert set(hosts) == {"boards-api.greenhouse.io"}  # the lead from a blocked source was never requested
    [listing] = runs.read_jsonl(runs.run_dir(run_id) / board_catalog.LISTINGS_FILE)
    assert listing["seed_key"] == "greenhouse:acme" and listing["titles"] == ["Financial Controller"]
    assert listing["listed"] == 1 and listing["fingerprint"]


def test_a_domain_lead_that_finds_a_board_stores_it_unconfirmed_and_never_shares_it():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, content=GREENHOUSE_JOBS)
        return httpx.Response(404)

    seen: list[str] = []
    lead = BoardLead("domain:acme.com", "Acme", domain="acme.com")
    found, _spent = verify_leads([lead], client=_client(seen, handler), timeout=5)
    [seed] = found.stored
    assert seed.seed_id == "greenhouse:acme" and seeds.is_unconfirmed(seed) and found.verified == 0
    seeds.add_seeds(found.stored, profile_slug="p")
    assert "greenhouse:acme" not in {s.seed_id for s in seeds.inventory_rows("other", extra={"greenhouse:acme"})}


def test_a_line_cut_off_mid_write_in_another_run_does_not_stop_harvesting():
    run_id = "20261201-100000-aaaaaa"
    _write_run(run_id, {seeds.SEARCH_PROPOSALS_FILE: [{"company": "Gamma", "ats": "greenhouse", "board": "gamma"}]})
    with (runs.run_dir(run_id) / "candidates.jsonl").open("wb") as handle:
        handle.write(b'{"source_type": "web_sea\n\xff\xfe broken\n')
    boards, _domains = harvest_board_leads([run_id], known_boards=frozenset(), known_companies=frozenset())
    assert [lead.key for lead in boards] == ["board:greenhouse:gamma"]


def test_reading_skipping_damaged_lines_keeps_the_whole_rows(tmp_path):
    path = tmp_path / "rows.jsonl"
    path.write_bytes(b'{"a": 1}\n[1]\n{"b": \n{"c": 2}\n')
    assert runs.read_jsonl_skipping_damaged(path) == [{"a": 1}, {"c": 2}]
    assert runs.read_jsonl_skipping_damaged(tmp_path / "missing.jsonl") == []
