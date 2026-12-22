"""Quick should cover independent sources before its shared discovery clock expires."""

import json
from threading import Event
from types import SimpleNamespace

import httpx
import pytest
from toolkit_helpers import EMPLOYER, EMPLOYER_PAGE, offline

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.models import AtsBoardSeed
from ultron.core.ranker.lexical import LexicalRanker
from ultron.core.web_search.models import SearchHit, WebSearchResult
from ultron.infra.net import HostGate
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.toolkit import gather, gather_links, search
from ultron.toolkit.inspect import run_context


@pytest.fixture
def run(tmp_path, monkeypatch):
    offline(tmp_path, monkeypatch)
    monkeypatch.setattr(search, "SOURCES", ())
    monkeypatch.setattr(search, "local_feeds", list)
    return run_context(profiles.EXAMPLE_SLUG, "fast")


def _seed(vendor, name):
    return AtsBoardSeed(seed_id=f"{vendor}:{name}", company=name, ats=vendor, board_identifier=name)


def test_quick_starts_independent_boards_without_reordering_their_results(run, monkeypatch):
    seeds = [_seed("lever", "first"), _seed("lever", "second"), _seed("greenhouse", "third")]
    started = Event()
    observations = []

    def board(self, seed):
        if seed.ats == "greenhouse":
            started.set()
        else:
            observations.append(started.wait(timeout=2))
        return search._SourceResult(search.seed_key(seed), {"status": "ok"}, [{"name": seed.company}])

    monkeypatch.setattr(search, "WORKERS", 2)
    monkeypatch.setattr(search, "search_seeds", lambda _run: (seeds, 2, 1))
    monkeypatch.setattr(search._Searcher, "board", board)
    found = search.discover_sources(run, [], HostGate(), None, deadline=float("inf"))
    assert [row["name"] for row in found.dossiers] == ["first", "second", "third"]
    assert observations == [True, True]


def _first_page(request):
    if request.url.host.endswith(".icims.com"):
        html = """
        <div class="iCIMS_JobsTable">
          <div class="iCIMS_JobsTable_title"><a href="/jobs/1234/engineer/job">
            Senior Machine Learning Engineer</a></div>
        </div>"""
        return httpx.Response(200, text=html)
    rows = [{"title": "Senior Machine Learning Engineer", "locationsText": "Remote, Spain",
             "externalPath": f"/job/Spain/ML-Engineer_R{i}"} for i in range(20)]
    return httpx.Response(200, json={"jobPostings": rows, "total": 40})


@pytest.mark.parametrize(("vendor", "name", "count"), [
    ("icims", "careers-acme.icims.com", 1),
    ("workday", "acme.wd1.myworkdayjobs.com/External", 20),
])
@pytest.mark.parametrize("reason", ["deadline", "quota", "first"])
def test_deadlines_release_prefixes_but_hard_limits_do_not(run, monkeypatch, vendor, name, count, reason):
    seed = _seed(vendor, name)
    calls = []

    def serve(request):
        calls.append(request)
        return _first_page(request)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, max_requests=1, min_interval_per_host=1.0,
    )
    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    deadline = {"deadline": 10.25, "quota": 50.0, "first": 9.0}[reason]
    result = search.discover_sources(run, [], HostGate(), None, deadline=deadline)
    assert len(calls) == (0 if reason == "first" else 1)
    if reason != "deadline":
        assert not result.dossiers and result.sources["boards"]["failed"] == 1
        return
    assert len(result.dossiers) == count
    assert all(row["status"] == "listed" and row["from_partial_board"] for row in result.dossiers)
    assert result.sources["boards"]["partial"] == 1 and result.sources["boards"]["failed"] == 0


@pytest.mark.parametrize("detail", ["valid", "gone", "landing", "wrong_job", "redirect", "wrong_area"])
def test_a_partial_board_needs_the_requested_job_open_at_the_expected_destination(run, monkeypatch, detail):
    seed = _seed("icims", "careers-acme.icims.com")
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if request.url.path == "/jobs/search":
            return _first_page(request)
        if detail == "gone":
            return httpx.Response(404)
        if detail == "landing":
            return httpx.Response(200, text="<h1>Browse careers</h1><p>Our team has many open opportunities.</p>")
        if detail == "redirect" and len(calls) == 2:
            return httpx.Response(302, headers={"location": "/jobs/5678/engineer/job"})
        title = "Catering Assistant" if detail == "wrong_job" else "Senior Machine Learning Engineer"
        body = EMPLOYER_PAGE.replace("Senior ML Engineer", title)
        if detail == "wrong_area":
            body = body.replace("Spain", "Japan").replace("European Union", "Japan")
        return httpx.Response(200, text=body)

    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr(gather, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(gather, "DISCOVERY_SECONDS", 0.25)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, min_interval_per_host=1.0,
    )
    result = gather.gather_candidates(run["profile_slug"], web_provider="none")
    assert result["sources"]["boards"]["partial"] == 1
    assert calls[:2] == ["/jobs/search", "/jobs/1234/engineer/job"]
    assert len(calls) == (3 if detail == "redirect" else 2)
    assert result["inspected"]["attempted"] == 1
    assert result["inspected"]["requests"] == len(calls) - 1
    assert [r["status"] for r in result["dossiers"]] == (["open"] if detail == "valid" else [])


def test_partial_boards_use_only_spare_targets_and_never_replace_a_direct_hit(run):
    url = "https://careers-acme.icims.com/jobs/1234/engineer/job"
    title = "Senior Machine Learning Engineer"
    row = {"source": "icims:careers-acme.icims.com", "company": "Acme", "url": url,
           "title": title, "from_partial_board": True, "status": "listed"}
    ranker = LexicalRanker(run["profile_snapshot"])
    found = SearchHit(title, EMPLOYER, "", "engineer", "searxng")
    same = SearchHit(title, url, "", "engineer", "searxng")
    web = WebSearchResult("ok", "searxng", 1, 1, (found,))
    opened, items = gather._candidate_pool([row], web, {})
    assert not opened
    plan = gather_links.target_plan(items, ranker, 1, {})
    assert [r["target"] for r in plan] == [EMPLOYER]
    web = WebSearchResult("ok", "searxng", 1, 1, (same,))
    _, items = gather._candidate_pool([row], web, {})
    assert [r["source"] for r in items] == ["web"]


@pytest.mark.parametrize("link", [
    "https://careers-other.icims.com/jobs/9987/job",
    "https://jobs.example.org/jobs/9987/job",
    "http://careers-acme.icims.com/jobs/9987/job",
    "https://careers-acme.icims.com:8443/jobs/9987/job",
])
def test_an_unfinished_board_cannot_supply_a_different_origin(run, monkeypatch, link):
    seed = _seed("icims", "careers-acme.icims.com")

    def page(*_, pagination, **_kwargs):
        pagination.partial = True
        return [AtsPosting(title="Senior Machine Learning Engineer", apply_url=link)]

    monkeypatch.setattr(search, "list_board", page)
    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    result = search.discover_sources(run, [], HostGate(), None, deadline=15)
    assert not result.dossiers and not result.cache
    assert result.sources["boards"]["partial"] == 1 and result.sources["boards"]["failed"] == 0


@pytest.mark.parametrize(("middle", "read"), [("out_of_review_scope", 4), ("unconfirmed_board_detail", 2)])
def test_only_consecutive_unavailable_details_stop_a_partial_board(run, monkeypatch, middle, read):
    from ultron.toolkit import inspect

    outcomes = iter([
        {"status": "failed", "reason": "HttpError"}, {"status": "unusable", "reason": middle},
        {"status": "closed", "reason": ""}, {"status": "open"},
    ])
    inspector = inspect.InspectionSession(run, False, {})
    monkeypatch.setattr(inspector, "_posting", lambda *_: (next(outcomes), None))
    items = [(f"https://careers-acme.icims.com/jobs/{i}/job", "Acme") for i in range(4)]
    dossiers, _ = inspector._postings(items, None, stop_after_unavailable=inspect.PARTIAL_UNAVAILABLE_LIMIT)
    assert len(dossiers) == read


def test_a_partial_posting_never_inherits_a_stored_aggregator_destination(run):
    url = "https://careers-acme.icims.com/jobs/1234/engineer/job"
    row = {"id": "test", "kind": "ats_posting", "company": "Acme", "url": url,
           "from_partial_board": True, "status": "unread", "title": "Machine Learning Engineer"}
    plan = gather_links.target_plan([row], LexicalRanker(run["profile_snapshot"]), 1, {url: EMPLOYER})
    assert [r["target"] for r in plan] == [url]


@pytest.mark.parametrize(("vendor", "locator", "link"), [
    ("icims", "Careers-Acme.icims.com", "https://careers-acme.icims.com/jobs/1234/engineer/job"),
    ("workday", "acme.wd1.myworkdayjobs.com/en-US/External",
     "https://acme.wd1.myworkdayjobs.com/en-US/External/job/Spain/ML-Engineer_R123"),
])
@pytest.mark.parametrize("warning", [True, False])
def test_direct_details_preserve_the_inventory_warning_for_raw_board_spellings(
    run, monkeypatch, vendor, locator, link, warning,
):
    from ultron.toolkit import inspect

    seed = _seed(vendor, locator)
    seed.verification = {"method": "unconfirmed" if warning else "explicit"}
    monkeypatch.setattr(inspect, "inventory_rows", lambda _: [seed])
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=EMPLOYER_PAGE)),
        resolver=lambda *_: ["93.184.216.34"],
    )
    source_key = f"{vendor}:{locator}"
    inspector = inspect.InspectionSession(run, False, {link: source_key})
    result = inspector.inspect([(link, "Acme")], direct_only=True)
    item, = result.dossiers
    row, = result.cache
    assert row["source_key"] == source_key
    assert item["status"] == "open" and item.get("unverified_employer", False) is warning
    assert row.get("unverified_employer", False) is warning


def test_recovered_details_can_only_add_distinct_review_positions(run):
    first = {"id": "watch", "company": "Pine", "title": "ML Engineer", "location": "Spain", "status": "listed"}
    duplicate = {**first, "via": "partial_board", "status": "open", "id": "same-role"}
    added = {**duplicate, "company": "Cedar", "id": "new-role"}
    original = [first]
    gather._append_board_details(original, [added, duplicate, first], LexicalRanker(run["profile_snapshot"]))
    assert original == [first, added]


@pytest.mark.parametrize(("evidence", "accepted"), [
    ("complete", True), ("missing_title", False), ("other_title", False), ("no_body", False), ("selector", True),
])
def test_workday_partial_needs_its_own_title_and_content(run, evidence, accepted):
    from ultron.toolkit import inspect

    link = "https://acme.wd1.myworkdayjobs.com/External/job/Spain/ML-Engineer_R456"
    title = "Senior Machine Learning Engineer"
    text = ("Develop reliable ranking models and machine learning pipelines with the research team. "
            "Our engineering group builds and maintains these models. The role is fully remote in Spain.")
    offered = {"title": title, "jobDescription": text, "location": "Spain"}
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if request.url.path.startswith("/wday/cxs/"):
            return httpx.Response(200, json={"jobPostingInfo": offered})
        if evidence == "selector":
            html = EMPLOYER_PAGE.replace("Senior ML Engineer", title)
            html = html.replace("Apply now.", text * 3 + "<button>Apply</button>").replace("within the EU.", text * 3)
            return httpx.Response(200, text=html)
        return httpx.Response(200, text=f"<html><title>{title}</title><div></div></html>")

    if evidence == "other_title":
        offered["title"] = "Design Manager"
    elif evidence == "no_body":
        offered["jobDescription"] = ""
    elif evidence == "missing_title":
        offered["title"] = ""
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        sleep=lambda _: None, min_interval_per_host=0.0,
    )
    inspector = inspect.InspectionSession(run, False, {}, partial_titles={link: title})
    result = inspector.inspect([(link, "Acme")], direct_only=True)
    assert len(calls) == (1 if evidence == "selector" else 2)
    assert (result.dossiers[0]["status"] == "open") is accepted
    assert bool(result.cache) is accepted


def test_a_same_board_result_keeps_its_original_source_despite_a_pending_partial_target():
    url = "https://careers-acme.icims.com/jobs/1234/engineer/job"
    original = {"url": url, "via": "same_board", "source": "web", "status": "listed"}
    rows = [original.copy()]
    gather._inherit_sources(rows, {url: {"url": url, "from_partial_board": True, "source": "other"}})
    assert rows == [original]


@pytest.mark.parametrize("constrained", ["host", "vendor"])
@pytest.mark.parametrize("when", ["ordinary", "follow_up", "disabled"])
@pytest.mark.parametrize("redirect", [False, True])
def test_board_reads_leave_room_for_a_posting_from_the_web(run, monkeypatch, constrained, when, redirect):
    from ultron.infra.vendor_budget import VendorBudget

    host = "acme.wd1.myworkdayjobs.com"
    seed = _seed("workday", host + "/External")
    wanted = f"https://{host}/External/job/Spain/ML-Engineer_R9999"
    title = "Senior Machine Learning Engineer"
    hit = SearchHit(title, wanted, "", "engineer", "ddg_html")
    results = WebSearchResult("ok", "ddg_html", 1, 1, (hit,))
    empty = WebSearchResult("ok", "ddg_html", 0, 1, ())
    calls = []

    def serve(request):
        calls.append(request)
        if request.method == "POST":
            role = title if when == "follow_up" else "Laboratory Manager"
            rows = [{"title": role, "locationsText": "Remote, Spain",
                     "externalPath": f"/job/Spain/ML-Engineer_R{len(calls)}{i:03d}"} for i in range(20)]
            return httpx.Response(200, json={"jobPostings": rows, "total": 160})
        if redirect and request.url.path.startswith("/External/"):
            return httpx.Response(302, headers={"location": "/en-US" + request.url.path})
        if request.url.path.startswith("/wday/cxs/"):
            info = {"title": title, "jobDescription": "Build models for our Spanish team. " * 8, "location": "Spain"}
            return httpx.Response(200, json={"jobPostingInfo": info if request.url.path.endswith("R9999") else {}})
        return httpx.Response(200, text="<html><title>Workday</title></html>")

    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: results if when == "ordinary" else empty)
    monkeypatch.setattr(gather, "search_phrases", lambda *_a, **_kw: results)
    monkeypatch.setattr(gather, "time", SimpleNamespace(monotonic=lambda: 10.0))
    if when == "follow_up":
        monkeypatch.setattr(gather, "DISCOVERY_SECONDS", 0.25)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, min_interval_per_host=1.0,
    )
    budget = VendorBudget(max_requests=8 if constrained == "vendor" else 120,
                          max_requests_per_host=8 if constrained == "host" else 60)
    options = {"profile_slug": run["profile_slug"], "web_provider": "none" if when == "disabled" else "ddg_html",
               "preset": "fast" if constrained == "host" else "deep", "vendor_budget": budget}
    result = gather.gather_candidates(**options)
    if when == "disabled":
        assert len(calls) == 8 and all(c.method == "POST" for c in calls)
        return
    if when == "follow_up":
        assert not result["dossiers"]
        assert len(calls) == 5  # Keep a potential locale redirect, its landing page and the JSON detail.
        result = gather.gather_candidates(**options, follow_up=["research engineering prospects"])
    final = wanted.replace("/External/", "/en-US/External/") if redirect else wanted
    assert [r["url"] for r in result["dossiers"] if r["status"] == "open"] == [final]
    assert all(c.url.path.endswith("R9999") for c in calls[-(2 + int(redirect)):])
    assert len(calls) == 7 + int(redirect)
    assert budget.host_requests[host] == budget.requests["workday"] == len(calls)


def test_exhausted_partial_boards_do_not_hide_another_hosts_spare_read(run):
    from ultron.infra.vendor_budget import VendorBudget

    def listing(host, n):
        url = f"https://careers-{host}.icims.com/jobs/{n}/engineer/job"
        return {"id": url, "url": url, "title": "Machine Learning Engineer", "company": host,
                "kind": "ats_posting", "from_partial_board": True, "status": "unread"}

    budget = VendorBudget(max_requests=8, max_requests_per_host=4,
                          state={"host_requests": {"careers-first.icims.com": 3, "careers-next.icims.com": 1}})
    rows = [listing("first", 1231), listing("first", 1232), listing("next", 1251), listing("last", 1261)]
    ranker = LexicalRanker(run["profile_snapshot"])
    before = budget.to_dict()
    plan = gather_links.target_plan(rows, ranker, 2, {}, spare_budget=budget)
    assert {row["company"] for row in plan} == {"next", "last"}
    assert budget.to_dict() == before


def test_a_partial_board_cannot_verify_its_own_hints_or_promote_an_aggregator(run):
    from ultron.toolkit.boards import board_job, confirms_board_detail

    link = "https://careers-example.icims.com/jobs/1234/engineer/job"
    title = "Machine Learning Engineer"
    posting = AtsPosting(
        title=title, apply_url=link, description="Build and maintain machine learning applications. " * 4 + "Apply now.",
    )
    job = board_job(_seed("icims", "careers-example.icims.com"), posting)
    job._field_provenance = {"title": "ats_hint"}
    assert not confirms_board_detail(job, title, link, link, run["profile_snapshot"])
    aggregator = {"id": "test", "kind": "aggregator", "company": "Example", "url": link,
                  "from_partial_board": True, "status": "unread", "title": title}
    assert gather_links.target_plan([aggregator], LexicalRanker(run["profile_snapshot"]), 1, {}) == []


def _finite_page(request, pages, title, first):
    if request.method == "POST":
        offset = json.loads(request.content)["offset"]
        rows = [{"title": title if offset + i == first else "Laboratory Manager", "locationsText": "Remote, Spain",
                 "externalPath": f"/job/Spain/ML-Engineer_R{1234 + offset + i}"} for i in range(20)]
        return httpx.Response(200, json={"jobPostings": rows, "total": pages * 20})
    page = int(request.url.params["pr"])
    if page >= pages:
        return httpx.Response(200, text='<div class="iCIMS_JobsTable"></div>')
    card = (f'<div class="iCIMS_JobsTable_title"><a href="/jobs/{1234 + page}/engineer/job">'
            f'{title if not page else "Laboratory Manager"}</a></div>')
    return httpx.Response(200, text=card)


@pytest.mark.parametrize("constrained", ["host", "vendor"])
@pytest.mark.parametrize(("vendor", "pages", "plan"), [
    ("workday", 6, "follow_up"), ("workday", 9, "follow_up"), ("workday", 5, "short"),
    ("workday", 6, "late"), ("workday", 6, "ordinary"),
    ("icims", 6, "follow_up"), ("icims", 9, "follow_up"), ("icims", 9, "ordinary"),
])
def test_one_native_detail_and_a_web_detail_can_share_a_small_budget(
    run, monkeypatch, constrained, vendor, pages, plan,
):
    from ultron.infra.vendor_budget import VendorBudget

    workday = vendor == "workday"
    host = "acme.wd1.myworkdayjobs.com" if workday else "careers-acme.icims.com"
    seed = _seed(vendor, host + "/External" if workday else host)
    path = "/External/job/Spain/ML-Engineer_R9999" if workday else "/jobs/9999/engineer/job"
    title = "Senior Machine Learning Engineer"
    hit = SearchHit(title, f"https://{host}{path}", "", "engineer", "ddg_html")
    results = WebSearchResult("ok", "ddg_html", 1, 1, (hit,))
    first = (pages - 1) * 20 if plan == "late" else 0
    initial = results if plan == "ordinary" else WebSearchResult("ok", "ddg_html", 0, 1, ())
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if request.method == "POST" or request.url.path == "/jobs/search":
            return _finite_page(request, pages, title if plan != "ordinary" else "Laboratory Manager", first)
        if request.url.path == path:
            destination = "/en-US" + path if workday else path.replace("/engineer/", "/senior-engineer/")
            return httpx.Response(302, headers={"location": destination})
        if not workday:
            return httpx.Response(200, text=EMPLOYER_PAGE.replace("Senior ML Engineer", title))
        if request.url.path.startswith("/wday/cxs/"):
            info = {"title": title, "jobDescription": "Design machine learning applications for Spain. " * 7,
                    "location": "Spain"}
            return httpx.Response(200, json={"jobPostingInfo": info})
        return httpx.Response(200, text="<html><title>Workday</title></html>")

    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr(gather, "search_web", lambda *_a, **_kw: initial)
    monkeypatch.setattr(gather, "search_phrases", lambda *_a, **_kw: results)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, min_interval_per_host=0.0,
    )
    budget = VendorBudget(max_requests=8 if constrained == "vendor" else 120,
                          max_requests_per_host=8 if constrained == "host" else 60)
    options = {"profile_slug": run["profile_slug"], "web_provider": "ddg_html", "vendor_budget": budget}
    result = gather.gather_candidates(**options)
    if plan != "ordinary":
        wanted = str(1234 + first)
        assert [(d["status"], wanted in d["url"]) for d in result["dossiers"]] == [("open", True)]
        if plan in {"short", "late"}:
            assert not result["sources"]["boards"].get("partial")
            assert len(calls) == pages + 2
            return
        assert result["sources"]["boards"]["partial"] == 1
        result = gather.gather_candidates(**options, follow_up=["research engineering prospects"])
    assert [(d["status"], "9999" in d["url"]) for d in result["dossiers"]] == [("open", True)]
    assert budget.host_requests[host] == budget.requests[vendor] == len(calls) == 8
    assert calls.count("/jobs/search") == (0 if workday else (6 if plan == "ordinary" else 5))


@pytest.mark.parametrize("failure_mode", ["gone", "landing", "server_error"])
def test_partial_board_stops_after_consecutive_unavailable_details(run, monkeypatch, failure_mode):
    seed = _seed("icims", "careers-acme.icims.com")
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if request.url.path == "/jobs/search":
            cards = "".join(
                f'<div class="iCIMS_JobsTable_title"><a href="/jobs/{1000 + i}/engineer/job">'
                f"Senior Machine Learning Engineer</a></div>"
                for i in range(6)
            )
            return httpx.Response(200, text=f'<div class="iCIMS_JobsTable">{cards}</div>')
        if failure_mode == "gone":
            return httpx.Response(404)
        if failure_mode == "server_error":
            return httpx.Response(503)
        return httpx.Response(200, text="<h1>Browse careers</h1><p>Explore teams.</p>")

    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr(gather, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(gather, "DISCOVERY_SECONDS", 0.25)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, min_interval_per_host=1.0,
    )
    result = gather.gather_candidates(run["profile_slug"], web_provider="none")
    assert result["sources"]["boards"]["partial"] == 1
    assert not result["dossiers"]
    assert len(set(calls)) == 3  # 1 listing page + 2 unavailable detail probes (never touches 1002..1005)
    assert all(f"/jobs/{1000 + i}/" not in calls for i in range(2, 6))


def test_partial_board_continues_past_out_of_scope_details_to_find_open_job(run, monkeypatch):
    seed = _seed("icims", "careers-acme.icims.com")
    calls = []

    def serve(request):
        calls.append(request.url.path)
        if request.url.path == "/jobs/search":
            cards = "".join(
                f'<div class="iCIMS_JobsTable_title"><a href="/jobs/{2000 + i}/engineer/job">'
                f"Senior Machine Learning Engineer</a></div>"
                for i in range(3)
            )
            return httpx.Response(200, text=f'<div class="iCIMS_JobsTable">{cards}</div>')
        body = EMPLOYER_PAGE.replace("Senior ML Engineer", "Senior Machine Learning Engineer")
        if request.url.path in {"/jobs/2000/engineer/job", "/jobs/2001/engineer/job"}:
            body = body.replace("Spain", "Japan").replace("European Union", "Japan")
        return httpx.Response(200, text=body)

    monkeypatch.setattr(search, "search_seeds", lambda _run: ([seed], 0, 1))
    monkeypatch.setattr(gather, "time", SimpleNamespace(monotonic=lambda: 10.0))
    monkeypatch.setattr(gather, "DISCOVERY_SECONDS", 0.25)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(serve), resolver=lambda *_: ["93.184.216.34"],
        clock=lambda: 10.0, sleep=lambda _: None, min_interval_per_host=1.0,
    )
    result = gather.gather_candidates(run["profile_slug"], web_provider="none")
    assert [d["status"] for d in result["dossiers"]] == ["open"]
    assert result["dossiers"][0]["url"].endswith("/jobs/2002/engineer/job")
    assert len(calls) == 4
