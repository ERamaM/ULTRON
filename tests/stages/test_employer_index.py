"""Permitted first-party directories and related jobs in a Full sweep."""

from __future__ import annotations

import httpx
import pytest

from ultron import seeds
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.candidates import add_candidates
from ultron.stages.discover import discover_ats
from ultron.stages.fetch import fetch
from ultron.stages.sweep import sweep_run
from ultron.storage import runs

SITE = "https://careers.acme.com"
ROBOTS = SITE + "/robots.txt"
INDEX = {"url": SITE + "/careers", "company": "Acme", "employer_index": True}
TITLE = "Senior Machine Learning Engineer"
PAGE = f"""<html><body>
<a href="/jobs/1234">{TITLE}</a>
<a href="/jobs/2345">Finance Manager</a>
<a href="/jobs/1234?utm_source=index">{TITLE}</a>
<a href="/careers?req=E35">Staff Machine Learning Engineer</a>
<a href="https://careers.other.com/jobs/1234">{TITLE}</a>
</body></html>"""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    log = []
    pages = {INDEX["url"]: PAGE}

    def handler(request):
        url = str(request.url)
        log.append(url)
        result = pages.get(url)
        if isinstance(result, httpx.Response):
            return result
        if result is None:
            return httpx.Response(404)
        return httpx.Response(200, text=result)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    rid = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")

    def add(*rows):
        src = tmp_path / "hits.jsonl"
        runs.write_jsonl(src, list(rows))
        return add_candidates(rid, src)

    return rid, runs.run_dir(rid), add, log, pages


def test_directory_is_a_proposal_and_its_children_are_unverified_candidates(setup):
    rid, out, add, log, pages = setup
    result = add(INDEX, {**INDEX, "url": SITE + "/careers/"})
    assert result["added"] == 0 and result["listings"] == 1
    assert (result["seed_proposals"], result["duplicates"]) == (1, 1)
    assert add(INDEX)["duplicates"] == 1
    assert not log
    result = discover_ats(rid)
    assert result["employer_openings"] == 2
    assert result["search_proposals_verified"] == result["board_postings"]["listed"] == 0
    assert log == [INDEX["url"]]
    children = runs.read_jsonl(out / "candidates.jsonl")
    assert [r["source_url"] for r in children] == [SITE + "/jobs/1234", SITE + "/careers?req=E35"]
    assert len({r["query_id"] for r in children}) == 2
    for row in children:
        assert row["source_type"] == row["source_key"] == "employer_index"
        assert not row["query"] and not row["search_pass"] and row["company_hint"] == "Acme"
        assert not row["ats_title"] and not row["matched_vendor"] and row["hit_title"]
    pages[INDEX["url"]] = "<p>No current openings</p>"
    assert discover_ats(rid)["employer_openings"] == 0
    assert log == [INDEX["url"]] * 2
    assert runs.read_jsonl(out / "candidates.jsonl") == []


def test_same_site_can_offer_related_openings_without_an_index_flag(setup):
    rid, out, add, log, pages = setup
    page = SITE + "/jobs/1234"
    pages[page] = PAGE
    assert add({"url": page, "company": "Acme", "title": TITLE})["added"] == 1
    report = discover_ats(rid)
    assert report["employer_openings"] == 0
    assert report["employer_leads"] == [
        {"url": SITE + "/careers?req=E35", "title": "Staff Machine Learning Engineer", "company": "Acme"},
    ]
    assert log == [page]
    assert [r["source_type"] for r in runs.read_jsonl(out / "candidates.jsonl")] == ["web_search"]


def test_bad_directory_hints_are_never_postings_or_proposals(setup):
    rid, out, add, log, _ = setup
    rows = [
        {"url": SITE}, {"url": "http://careers.acme.com/team/work"},
        {"url": "https://careers.acme.com/jobs?department=staff"},
        {"url": "https://careers.acme.com:80/team"}, {"company": "Different"}, {"company": ""},
        {"url": "https://jobs.lever.co/acme"}, {"posting_confirmed": True, "title": TITLE},
        {"url": SITE + "/team/open-roles", "employer_index": "true"},
    ]
    result = add(*[{**INDEX, **change} for change in rows])
    assert result["rejected"] == len(rows)
    assert add({**INDEX, "url": "https://www.linkedin.com/jobs/"})["blocked"] == 1
    assert not runs.read_jsonl(out / "candidates.jsonl")
    assert not runs.read_jsonl(out / runs.SEARCH_PROPOSALS_FILE)
    discover_ats(rid)
    assert not log


def test_unchanged_sweep_does_not_follow_links_again_and_direct_hits_win(setup):
    rid, out, add, log, _ = setup
    assert add(INDEX)["seed_proposals"] == 1
    sweep_run(rid)
    assert log.count(INDEX["url"]) == 1 and log.count(SITE + "/jobs/1234") == 1
    log.clear()
    assert sweep_run(rid)["ran"] == [] and not log
    assert add({"url": SITE + "/jobs/1234", "query": "local careers", "title": TITLE, "company": "Acme"})["added"] == 1
    assert discover_ats(rid)["employer_openings"] == 1
    assert sorted(log) == [INDEX["url"], SITE + "/jobs/1234"]
    web, derived = runs.read_jsonl(out / "candidates.jsonl")
    assert web["source_type"] == "web_search" and web["query"] == "local careers"
    assert derived["source_url"] == SITE + "/careers?req=E35"


def test_an_employer_link_cannot_send_fetch_to_another_site(setup):
    rid, out, add, log, pages = setup
    add(INDEX)
    pages[SITE + "/jobs/1234"] = httpx.Response(302, headers={"Location": "https://elsewhere.com/also-a-job"})
    discover_ats(rid)
    fetch(rid)
    assert set(log) == {INDEX["url"], ROBOTS, SITE + "/jobs/1234", SITE + "/careers?req=E35"}
    assert not runs.read_jsonl(out / "postings.jsonl")


@pytest.mark.parametrize("rules", [
    "User-agent: *\nDisallow: /jobs\nDisallow: /careers?req",
    "User-agent: *\nCrawl-delay: 80",
    "<html>Verify you are human</html>", "User-agent: *\nVisit-time: 2000-0400",
    httpx.Response(403), httpx.Response(302, headers={"Location": "https://offsite.com/robots.txt"}),
])
def test_no_automatic_detail_when_access_is_denied_or_uncertain(setup, rules):
    rid, out, add, log, pages = setup
    pages[ROBOTS] = rules
    add(INDEX)
    discover_ats(rid)
    fetch(rid)
    assert log == [INDEX["url"], ROBOTS]
    assert not runs.read_jsonl(out / "postings.jsonl")


def test_robots_rules_are_per_path_and_read_only_once_per_host(setup):
    rid, _, add, log, pages = setup
    pages[ROBOTS] = "User-agent: *\nDisallow: /jobs\n"
    add(INDEX)
    discover_ats(rid)
    fetch(rid)
    assert log == [INDEX["url"], ROBOTS, SITE + "/careers?req=E35"]


def test_a_named_board_and_its_own_openings_remain_distinct(setup):
    from pathlib import Path

    rid, out, add, log, pages = setup
    add(INDEX)
    pages[INDEX["url"]] = PAGE + '<a href="https://jobs.lever.co/acme">Other positions</a>'
    pages["https://api.lever.co/v0/postings/acme?mode=json"] = (
        Path(__file__).resolve().parents[1] / "fixtures" / "ats" / "lever_board.json"
    ).read_text(encoding="utf-8")
    result = discover_ats(rid)
    assert result["search_proposals_verified"] == 1, log
    assert result["employer_openings"] == 2 and result["board_postings"]["listed"] > 0
    assert log.count(INDEX["url"]) == 1
    assert not result["employer_leads"]
    assert sum(r["source_type"] == "employer_index" for r in runs.read_jsonl(out / "candidates.jsonl")) == 2


def test_preserve_the_linked_slash_without_a_redirect(setup):
    rid, out, add, log, pages = setup
    pages[INDEX["url"]] = f'<a href="/jobs/1200/?utm_source=news">{TITLE}</a>'
    pages[SITE + "/jobs/1200/"] = f"<h1>{TITLE}</h1><p>Work with us on models. Apply now.</p>"
    pages[SITE + "/jobs/1200"] = httpx.Response(301, headers={"Location": SITE + "/jobs/1200/"})
    add(INDEX)
    discover_ats(rid)
    assert fetch(rid)["fetched"] == 1
    assert log[-1] == SITE + "/jobs/1200/"
    [posting] = runs.read_jsonl(out / "postings.jsonl")
    assert posting["candidate"]["source_url"] == SITE + "/jobs/1200/"


def test_directory_never_uses_a_role_hits_demand_or_replaces_that_page():
    from ultron.stages.expansion import _ordered_proposals

    hit = {"company": "Acme", "careers_url": "https://research.acme.com/jobs/1234"}
    directory = {"company": "Acme", "careers_url": INDEX["url"], "employer_index": True}
    assert _ordered_proposals([directory], frozenset(), [hit]) == [(hit, True), (directory, False)]


@pytest.mark.parametrize("success", [True, False])
def test_first_sweep_reloads_promoted_openings_after_standalone_fetch(setup, success):
    rid, out, add, log, pages = setup
    page = SITE + "/jobs/1234"
    pages[INDEX["url"]] = f'<a href="{page}">{TITLE}</a>'
    if success:
        pages[page] = f"<h1>{TITLE}</h1><p>Build resilient products. Apply.</p>"
    add(INDEX)
    discover_ats(rid)
    fetch(rid)
    assert log.count(page) == 1
    pages[page] = f"<h1>{TITLE}</h1><p>Our new vacancy. Apply.</p>"
    add({"url": page, "query": "new role"})
    result = sweep_run(rid)
    assert "fetch" in result["ran"] and "discover" in result["ran"]
    [row] = runs.read_jsonl(out / "postings.jsonl")
    assert row["candidate"]["query"] == "new role" and row["candidate"]["hit_title"] == TITLE
    assert row["candidate"]["source_type"] == "web_search" and row["candidate"]["ats_title"] == ""
    assert sweep_run(rid)["ran"] == []


def test_page_cap_preserves_the_direct_search_before_directory_links(setup):
    rid, out, add, log, _ = setup
    run = runs.load_run(rid)
    run["settings"]["max_pages"] = 2
    runs._write_run(rid, run)
    add(INDEX, {"url": SITE + "/jobs/2222", "title": TITLE}, {"url": SITE + "/jobs/3333"})
    discover_ats(rid)
    summary = fetch(rid)
    assert summary["capped"] == 2
    assert log == [INDEX["url"], SITE + "/jobs/2222", SITE + "/jobs/3333"]
    assert {row["source_key"] for row in runs.read_jsonl(out / "fetch_capped.jsonl")} == {"employer_index"}


def test_cap_keeps_the_first_matching_role_and_does_not_skip_other_companies(setup):
    rid, out, add, _log, pages = setup
    second = {"company": "Solace", "url": "https://solace.com/join-us", "employer_index": True}
    pages[second["url"]] = PAGE
    run = runs.load_run(rid)
    run["settings"]["ats_api_max_jobs_per_seed"] = 1
    runs._write_run(rid, run)
    assert add(INDEX, second)["seed_proposals"] == 2
    assert discover_ats(rid)["employer_openings"] == 2
    assert {row["company_hint"] for row in runs.read_jsonl(out / "candidates.jsonl")} == {"Acme", "Solace"}


def test_only_same_effective_page_shares_the_verification_hop(setup):
    rid, out, add, log, _ = setup
    direct = {"url": SITE + "/careers?req=E35", "company": "Acme", "title": TITLE}
    add(direct, INDEX)
    assert discover_ats(rid)["employer_openings"] == 1
    assert log == [INDEX["url"]]
    assert len(runs.read_jsonl(out / "candidates.jsonl")) == 2


def test_a_supplied_employer_page_keeps_its_own_scope():
    from ultron.seeds import Proposal
    from ultron.seeds.page_hops import DomainScopedPages

    pages = DomainScopedPages(None, "acme.com", first_party=True)
    proposal = Proposal(company="Acme", careers_url=INDEX["url"])
    assert pages.openings(proposal) == ()
    pages.page = "https://other.acme.com/jobs", PAGE
    assert pages.openings(proposal) == ()
    pages.page = INDEX["url"], PAGE
    assert pages.openings(Proposal(company="Acme", careers_url=INDEX["url"], ats="lever", board="acme")) == ()
    pages.gone_root = SITE + "/"
    assert pages.openings(proposal) == ()


def test_failed_robots_checks_stop_before_detail_and_reuse_the_denial(monkeypatch):
    from unittest.mock import Mock

    from ultron.infra import robots
    from ultron.infra.urlpolicy import URLRejected

    client = Mock()
    cache = robots.RobotsCache()
    client.request_text.side_effect = URLRejected("blocked_source")
    assert not cache.allows(client, "http://careers.acme.com/jobs/1234")
    assert not cache.allows(client, SITE + "/jobs/1234")
    assert not cache.allows(client, SITE + "/jobs/3456")
    assert client.request_text.call_count == 1
    client.request_text.side_effect = None
    client.request_text.return_value = "User-agent: *\nDisallow: /"
    monkeypatch.setattr(robots.Protego, "parse", Mock(side_effect=ValueError))
    assert not robots.RobotsCache().allows(client, SITE + "/jobs/1234")


def test_published_catalogue_is_not_a_board_or_an_html_page(setup):
    rid, out, add, log, pages = setup
    feed = SITE + "/jobs.xml"
    child = SITE + "/jobs/1234"
    pages[feed] = (
        f"<rss><channel><item><title>{TITLE}</title><link>{child}</link>"
        '<description><![CDATA[<a href="https://jobs.lever.co/acme">Other</a>]]></description></item>'
        f"<item><title>Accountant</title><link>{SITE}/jobs/3511</link></item></channel></rss>"
    )
    assert add({**INDEX, "url": feed})["seed_proposals"] == 1
    result = discover_ats(rid)
    assert log == [feed]
    assert result["employer_openings"] == 1 and not result["search_proposals_verified"]
    [candidate] = runs.read_jsonl(out / "candidates.jsonl")
    assert candidate["hit_title"] == TITLE and not candidate["ats_title"]
    assert candidate["source_url"] == child and not candidate["search_pass"]
    pages[ROBOTS] = "User-agent: *\nDisallow: /jobs/1234\n"
    fetch(rid)
    assert log == [feed, ROBOTS] and not runs.read_jsonl(out / "postings.jsonl")


def test_catalogue_prologue_does_not_hide_untrusted_cross_board_links_from_the_format_check(setup):
    rid, _, add, log, pages = setup
    child = SITE + "/jobs/1234"
    pages[INDEX["url"]] = (
        '<!-- generated --><feed xmlns="http://www.w3.org/2005/Atom"><entry>'
        f'<title>{TITLE}</title><link href="{child}"/>'
        '<content type="xhtml"><div xmlns="http://www.w3.org/1999/xhtml">'
        '<a href="https://jobs.lever.co/acme">Other</a></div></content></entry></feed>'
    )
    add(INDEX)
    assert discover_ats(rid)["employer_openings"] == 1
    assert log == [INDEX["url"]]
