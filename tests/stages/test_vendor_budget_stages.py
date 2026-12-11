"""The vendor budget and breaker in discover, fetch and `seeds verify` (self-improvement session 4).

Session 3 queried 18 Workday tenants in one balanced run (about 1,100 requests to ``*.myworkdayjobs.com``) and the
vendor answered 429. Per-host caps never bounded the vendor as a whole.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.core.models import CandidateUrl
from ultron.infra.http_errors import HostBlocked, HttpError, VendorBlocked
from ultron.profiles import store as profiles
from ultron.seeds import rounds as seed_rounds
from ultron.stages import fetch as fetch_stage
from ultron.stages import http_factory
from ultron.stages.discover import discover_ats
from ultron.storage import runs

PAGE = (Path(__file__).resolve().parents[1] / "fixtures" / "pages" / "greenhouse_job.html").read_text(encoding="utf-8")


@pytest.fixture
def pack_dir(tmp_path, monkeypatch):
    path = tmp_path / "packs"
    path.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: path)
    profiles.install_example()
    return path


def _workday_pack(pack_dir: Path, count: int) -> list[str]:
    hosts = [f"tenant{i}.wd{1 + i % 5}.myworkdayjobs.com" for i in range(count)]
    rows = [{"company": f"Tenant {i}", "ats": "workday", "board_identifier": f"{host}/External",
             "priority": 10 + i, "sectors": ["technology"]} for i, host in enumerate(hosts)]
    (pack_dir / "wd.yaml").write_text(yaml.safe_dump({"pack": {"id": "wd", "usage": "active"}, "seeds": rows}),
                                      encoding="utf-8")
    return hosts


def _overrides(handler) -> None:
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )


def _jobs(offset: int, total: int, prefix: str = "Senior ML Engineer") -> dict:
    count = max(0, min(20, total - offset))
    return {"total": total if offset == 0 else 0, "jobPostings": [
        {"title": f"{prefix} {offset + i}", "externalPath": f"/job/Remote-EU/ML_R-{offset + i}",
         "locationsText": "Remote EU"} for i in range(count)]}


def test_two_429_responses_skip_every_other_workday_board(pack_dir):
    hosts = _workday_pack(pack_dir, 8)
    hits: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        hits[request.url.host] = hits.get(request.url.host, 0) + 1
        return httpx.Response(429)

    _overrides(handler)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_seeds_per_run": 20})
    result = discover_ats(run_id)
    assert list(hits.values()) == [2]
    errors = runs.read_jsonl(runs.run_dir(run_id) / "seed_errors.jsonl")
    # Workday's 60 s pause outlasts the grace once only its lane is left: its deferred boards are skipped unrequested.
    vendor_rows = [e for e in errors if e.get("error") in {"vendor_blocked", "vendor_paused_timeout"}]
    # The first board trips the breaker during its retry, so its HTML fallback is also blocked.
    assert len(vendor_rows) == len(hosts) and all(e.get("vendor") == "workday" for e in vendor_rows)
    assert result["vendors_blocked"] == ["workday"]

    # The breaker holds for the rest of the run: fetch sends nothing to any Workday tenant.
    url = f"https://{hosts[5]}/External/job/Remote-EU/ML_R-1"
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [CandidateUrl(
        query_id="ats:x", query="", source_url=url, normalized_url=url, domain=hosts[5],
        source_type="ats_api", source_key="ats:workday:x").model_dump(mode="json")])
    before = sum(hits.values())
    fetch_stage.fetch(run_id)
    assert sum(hits.values()) == before
    assert runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl")[0]["error"] == "vendor_blocked"


@pytest.mark.parametrize("blocked_status", [403, 429])
def test_strict_host_quarantine_persists_across_run_clients(pack_dir, monkeypatch, blocked_status):
    blocked, sibling = _workday_pack(pack_dir, 2)
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.host)
        return httpx.Response(blocked_status if request.url.host == blocked else 200, json={"ok": True})

    _overrides(handler)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    run = runs.load_run(run_id)
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    url = f"https://{blocked}/wday/cxs/blocked/External/job/one"
    with http_factory.client_for_run(run, stage="fetch") as client:
        with pytest.raises(HttpError) as first:
            client.request_json(url)
        assert first.value.status_code == blocked_status
        assert hits == [blocked]
        with pytest.raises(HostBlocked):
            client.get_text(url)
        assert client.request_json(f"https://{sibling}/wday/cxs/sibling/External/job/one") == {"ok": True}

    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    with http_factory.client_for_run(run, stage="discover") as client:
        with pytest.raises(HostBlocked):
            client.request_json(url)
        assert client.request_json(f"https://{sibling}/wday/cxs/sibling/External/job/two") == {"ok": True}
    assert hits == [blocked, sibling, sibling]


def test_default_sweep_allows_later_request_after_isolated_403(pack_dir, monkeypatch):
    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE", raising=False)
    host, = _workday_pack(pack_dir, 1)
    replies = iter([403, 200])
    _overrides(lambda _: httpx.Response(next(replies), json={"ok": True}))
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    url = f"https://{host}/wday/cxs/tenant/External/job/one"
    with http_factory.client_for_run(run) as client:
        with pytest.raises(HttpError) as first:
            client.request_json(url)
        assert first.value.status_code == 403
        assert client.request_json(url) == {"ok": True}
    assert not http_factory.load_vendor_budget(run).strict_source_quarantine


@pytest.mark.parametrize("blocked_status", [403, 429])
def test_strict_fetch_does_not_fall_back_to_greenhouse_api(pack_dir, monkeypatch, blocked_status):
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    requests = []

    def handler(request):
        requests.append(request.url.host)
        assert request.url.host == "job-boards.greenhouse.io"
        return httpx.Response(blocked_status)

    _overrides(handler)
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    url = "https://job-boards.greenhouse.io/example/jobs/123"
    candidate = CandidateUrl(
        query_id="web:example", query="example", normalized_url=url, source_url=url,
        source_type="web", domain="job-boards.greenhouse.io",
    )
    with http_factory.client_for_run(run, stage="fetch") as client:
        assert fetch_stage.fetch_posting(candidate, client, []).error["status"] == blocked_status
        assert fetch_stage.fetch_posting(candidate, client, []).error["error"] == "host_blocked"
    assert requests == ["job-boards.greenhouse.io"]


@pytest.mark.parametrize("vendor_already_blocked", [False, True])
def test_strict_fetch_does_not_fall_back_to_html_after_api_denial(pack_dir, monkeypatch, vendor_already_blocked):
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    requests = []

    def handler(request):
        requests.append(request.url.host)
        assert request.url.host == "boards-api.greenhouse.io"
        return httpx.Response(429)

    _overrides(handler)
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    url = "https://job-boards.greenhouse.io/example/jobs/123"
    candidate = CandidateUrl(
        query_id="ats:example", query="", normalized_url=url, source_url=url,
        source_type="ats_api", source_key="greenhouse:example", domain="job-boards.greenhouse.io",
        board_posting_url=url,
    )
    with http_factory.client_for_run(run, stage="fetch") as client:
        if vendor_already_blocked:
            client.vendor_budget.record("greenhouse", 429)
            client.vendor_budget.record("greenhouse", 429)
            with pytest.raises(VendorBlocked):
                fetch_stage.fetch_posting(candidate, client, [])
            assert requests == []
            return
        assert fetch_stage.fetch_posting(candidate, client, []).error["status"] == 429
        assert fetch_stage.fetch_posting(candidate, client, []).error["error"] == "host_blocked"
    assert requests == ["boards-api.greenhouse.io"]


def test_strict_flag_is_saved_before_network_and_non_vendor_hosts_are_quarantined(pack_dir, monkeypatch):
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    run = runs.load_run(runs.new_run(profiles.EXAMPLE_SLUG, "balanced"))
    assert http_factory.load_vendor_budget(run).strict_source_quarantine
    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    requests = []
    url = "https://jobs.example.com/vacancies/123"

    def handler(request):
        requests.append(request.url.host)
        return httpx.Response(403)

    _overrides(handler)
    with http_factory.client_for_run(run) as client:
        assert client.get_text(url)[0] == 403
        with pytest.raises(HostBlocked):
            client.get_text(url)
    assert requests == ["jobs.example.com"]


def test_discover_shares_the_vendor_allowance_between_workday_tenants(pack_dir):
    _workday_pack(pack_dir, 4)
    pages: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        pages[request.url.host] = pages.get(request.url.host, 0) + 1
        return httpx.Response(200, json=_jobs(json.loads(request.content)["offset"], 400))

    _overrides(handler)
    # 40 vendor requests per run, discover may use half: 20 pages over 4 tenants, 5 each.
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_requests_per_vendor": 40})
    result = discover_ats(run_id)
    assert sorted(pages.values()) == [5, 5, 5, 5]
    assert result["requests_by_vendor"] == {"workday": 20}
    assert result["seeds_failed"] == 0 and result["candidates"] > 0


def test_workday_keeps_collected_postings_when_the_vendor_budget_runs_out_mid_board():
    from ultron.core.ats.clients.workday import fetch_workday_jobs
    from ultron.infra.net import RequestBudgetExceeded

    class TwoPages:
        calls = 0

        def request_json(self, url, method="GET", json_body=None, timeout=None):
            self.calls += 1
            if self.calls > 2:
                raise RequestBudgetExceeded("vendor", scope="vendor", host="acme.wd1.myworkdayjobs.com",
                                            vendor="workday")
            return _jobs(json_body["offset"], 400)

        def request_text(self, url, timeout=None):
            raise AssertionError("no HTML fallback when postings were collected")

    jobs = fetch_workday_jobs("acme.wd1.myworkdayjobs.com/External", client=TwoPages())
    assert len(jobs) == 40


def test_fetch_skips_the_vendor_once_its_run_budget_is_spent(pack_dir):
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.host)
        return httpx.Response(200, text=PAGE)

    _overrides(handler)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_requests_per_vendor": 3})
    cands = []
    for i in range(6):
        host = f"tenant{i}.wd1.myworkdayjobs.com"
        url = f"https://{host}/External/job/Remote-EU/ML_R-{i}"
        cands.append(CandidateUrl(query_id="ats:x", query="", source_url=url, normalized_url=url, domain=host,
                                  source_type="ats_api", source_key=f"ats:workday:{i}").model_dump(mode="json"))
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", cands)
    runs.mark_stage(run_id, "discover_ats")
    result = fetch_stage.fetch(run_id)
    assert len(hits) == 3  # page fetches and enrichment calls share the vendor's 3 requests
    errors = [e["error"] for e in runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl")]
    assert errors and all(e.startswith(("vendor_budget_exhausted", "skipped_vendor_budget_exhausted")) for e in errors)
    assert result["requests_by_vendor"] == {"workday": 3}


def test_seeds_verify_reports_a_spent_vendor_budget_as_unchecked():
    calls = {"n": 0}

    class Spent:
        def request_json(self, *args, **kwargs):
            calls["n"] += 1
            from ultron.infra.net import RequestBudgetExceeded
            raise RequestBudgetExceeded("vendor budget", scope="vendor", host="acme.wd1.myworkdayjobs.com",
                                        vendor="workday")

        request_text = request_json

    result = seeds.verify_proposal(
        seeds.Proposal(company="Acme", ats="workday", board="acme.wd1.myworkdayjobs.com/External"),
        client=Spent(), timeout=5, verify_only=True,
    )
    assert result.reason == "vendor_budget_exhausted"
    assert "vendor_budget_exhausted" in seeds.UNCHECKED_REASONS


def test_postings_skipped_by_the_vendor_budget_leave_their_page_slot_to_capped_candidates(pack_dir):
    # Session 4, S6 balanced: 222 Workday postings skipped by the vendor cap (no request) still used page slots,
    # while 31 postings of other vendors were left out by max_pages.
    hits: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        hits.append(request.url.host)
        return httpx.Response(200, text=PAGE)

    _overrides(handler)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_requests_per_vendor": 1, "max_pages": 3})
    cands = []
    for i in range(4):  # four lanes listed first: they lead the round robin
        host = f"tenant{i}.wd1.myworkdayjobs.com"
        url = f"https://{host}/External/job/Remote-EU/ML_R-{i}"
        cands.append(CandidateUrl(query_id="ats:x", query="", source_url=url, normalized_url=url, domain=host,
                                  source_type="ats_api", source_key=f"ats:workday:{i}").model_dump(mode="json"))
    url = "https://employer.example.org/jobs/1"
    cands.append(CandidateUrl(query_id="web:1", query="", source_url=url, normalized_url=url,
                              domain="employer.example.org", source_type="web_search",
                              source_key="web:employer").model_dump(mode="json"))
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", cands)
    runs.mark_stage(run_id, "discover_ats")
    result = fetch_stage.fetch(run_id)
    assert any(host == "employer.example.org" for host in hits)
    assert runs.read_jsonl(runs.run_dir(run_id) / "fetch_capped.jsonl") == []
    assert result["capped"] == 0


def test_a_large_workday_share_never_exceeds_the_client_safety_cap():
    from ultron.core.ats.clients.workday import fetch_workday_jobs

    class Endless:
        calls = 0

        def request_json(self, url, method="GET", json_body=None, timeout=None):
            self.calls += 1
            return _jobs(json_body["offset"], 100_000)

        def request_text(self, url, timeout=None):
            raise AssertionError("not reached")

    client = Endless()
    fetch_workday_jobs("acme.wd1.myworkdayjobs.com/External", client=client, max_pages=500)
    assert client.calls == 100


def _blocked_run(vendor: str = "workday") -> str:
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    (runs.run_dir(run_id) / http_factory.VENDOR_STATE_FILE).write_text(
        json.dumps({"requests": {}, "rate_limited": {vendor: 2}, "forbidden_streak": {}, "blocked": [vendor]}),
        encoding="utf-8")
    return run_id


def test_skips_without_a_request_do_not_dilute_the_navigation_failure_stop(pack_dir):
    # Codex review: 100 vendor-blocked skips + 60 connection failures counted 160 attempts, so fetch never stopped.
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    _overrides(handler)
    run_id = _blocked_run()
    cands = []
    for i in range(100):
        host = f"tenant{i}.wd1.myworkdayjobs.com"
        url = f"https://{host}/External/job/Remote-EU/ML_R-{i}"
        cands.append(CandidateUrl(query_id="ats:x", query="", source_url=url, normalized_url=url, domain=host,
                                  source_type="ats_api", source_key=f"ats:workday:{i}").model_dump(mode="json"))
    for i in range(80):
        url = f"https://down{i}.example.org/jobs/{i}"
        cands.append(CandidateUrl(query_id="web:1", query="", source_url=url, normalized_url=url,
                                  domain=f"down{i}.example.org", source_type="web_search",
                                  source_key=f"web:down{i}").model_dump(mode="json"))
    runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", cands)
    runs.mark_stage(run_id, "discover_ats")
    result = fetch_stage.fetch(run_id)
    assert result.get("stopped") == "navigation_failures"


@pytest.mark.parametrize(("vendor", "board"), [
    ("icims", "careers-acme.icims.com"),
    ("taleo", "acme.taleo.net/careersection/ex/jobsearch.ftl"),
])
def test_a_blocked_vendor_is_not_reported_as_a_checked_board(pack_dir, vendor, board):
    # Codex review: iCIMS and Taleo turned VendorBlocked into AtsClientError("browser_fallback_unavailable"), so
    # `seeds verify` said no_board_found (a checked company) instead of host_blocked.
    from ultron.core.ats.clients import fetch_vendor_jobs
    from ultron.infra.net import VendorBlocked

    _overrides(lambda request: httpx.Response(500))
    run_id = _blocked_run(vendor)
    with pytest.raises(VendorBlocked):
        fetch_vendor_jobs(vendor, board, client=http_factory.client_for_run(runs.load_run(run_id)), timeout=5)
    result = seeds.verify_proposal(seeds.Proposal(company="Acme", ats=vendor, board=board),
                                   client=http_factory.client_for_run(runs.load_run(run_id)), timeout=5,
                                   verify_only=True)
    assert result.reason == "host_blocked"


@pytest.mark.parametrize("vendor", ["bamboohr", "factorial", "greenhouse", "jobvite", "lever", "personio",
                                    "pinpoint", "workday"])
def test_every_client_with_a_fallback_propagates_a_blocked_vendor(vendor):
    from ultron.core.ats.clients import fetch_vendor_jobs
    from ultron.infra.net import VendorBlocked

    calls = {"n": 0}

    class Blocked:
        def request_json(self, url, *args, **kwargs):
            calls["n"] += 1
            raise VendorBlocked(vendor, "x")

        request_text = request_json

    board = {"workday": "acme.wd1.myworkdayjobs.com/External"}.get(vendor, "acme")
    with pytest.raises(VendorBlocked):
        fetch_vendor_jobs(vendor, board, client=Blocked(), timeout=5)
    assert calls["n"] == 1  # no fallback request (EU host, HTML page) after the block


def test_fetch_retries_the_pages_of_a_paused_vendor_after_the_pause(pack_dir):
    # Campaign C16: a Workable pause made fetch skip a valid employer's posting pages for good.
    from ultron.infra.vendor_budget import VendorBudget

    hosts = _workday_pack(pack_dir, 1)
    clock = {"now": 1_000_000.0}
    waits: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=PAGE)

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=sleep, min_interval_per_host=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    runs.mark_stage(run_id, "discover_ats")
    budget = VendorBudget(max_requests=100, cooldowns={"workday": 60.0}, clock=lambda: clock["now"])
    budget.record("workday", 429)
    budget.record("workday", 429)  # paused for 60 s
    original = http_factory.load_vendor_budget
    http_factory.load_vendor_budget = lambda run, **_: budget
    try:
        url = f"https://{hosts[0]}/External/job/Remote-EU/ML_R-1"
        runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [CandidateUrl(
            query_id="ats:x", query="", source_url=url, normalized_url=url, domain=hosts[0],
            source_type="ats_api", source_key="ats:workday:x").model_dump(mode="json")])
        fetch_stage.fetch(run_id)
    finally:
        http_factory.load_vendor_budget = original
    errors = runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl")
    assert not any(e.get("error") == "vendor_blocked" for e in errors)
    assert waits and 60 <= sum(waits) <= fetch_stage.MAX_PAUSE_WAIT + 1


def test_deferred_pages_share_one_pause_wait_and_skip_it_once_capped(pack_dir):
    # Codex review of #189: each deferred page waited up to the cap on its own, and capped pages waited too.
    from ultron.infra.vendor_budget import VendorBudget

    hosts = _workday_pack(pack_dir, 1)
    clock = {"now": 1_000_000.0}
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=PAGE)),
        resolver=lambda h, p: ["93.184.216.34"], sleep=sleep, min_interval_per_host=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_pages": 3})
    runs.mark_stage(run_id, "discover_ats")
    budget = VendorBudget(max_requests=100, cooldowns={"workday": 1800.0}, max_pause=1800.0,
                              clock=lambda: clock["now"])
    budget.record("workday", 429)
    budget.record("workday", 429)  # paused for 30 minutes
    original = http_factory.load_vendor_budget
    http_factory.load_vendor_budget = lambda run, **_: budget
    try:
        urls = [f"https://{hosts[0]}/External/job/Remote-EU/ML_R-{i}" for i in range(5)]
        runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [CandidateUrl(
            query_id="ats:x", query="", source_url=url, normalized_url=url, domain=hosts[0],
            source_type="ats_api", source_key="ats:workday:x").model_dump(mode="json") for url in urls])
        fetch_stage.fetch(run_id)
    finally:
        http_factory.load_vendor_budget = original
    assert sum(waits) <= fetch_stage.MAX_PAUSE_WAIT


def test_a_deferred_page_does_not_wait_once_the_page_cap_is_reached(pack_dir):
    # Codex review of #189: a paused vendor's page waited for its pause although no page slot was left.
    from ultron.infra.vendor_budget import VendorBudget

    hosts = _workday_pack(pack_dir, 1)
    clock = {"now": 1_000_000.0}
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        clock["now"] += seconds

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, text=PAGE)),
        resolver=lambda h, p: ["93.184.216.34"], sleep=sleep, min_interval_per_host=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_pages": 1})
    runs.mark_stage(run_id, "discover_ats")
    budget = VendorBudget(max_requests=100, cooldowns={"workday": 60.0}, clock=lambda: clock["now"])
    budget.record("workday", 429)
    budget.record("workday", 429)
    original = http_factory.load_vendor_budget
    http_factory.load_vendor_budget = lambda run, **_: budget
    try:
        paused = f"https://{hosts[0]}/External/job/Remote-EU/ML_R-1"
        other = "https://boards.greenhouse.io/example/jobs/1"
        runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [CandidateUrl(
            query_id="ats:x", query="", source_url=url, normalized_url=url, domain=domain,
            source_type="ats_api", source_key=key).model_dump(mode="json")
            for url, domain, key in ((paused, hosts[0], "ats:workday:x"),
                                     (other, "boards.greenhouse.io", "ats:greenhouse:example"))])
        fetch_stage.fetch(run_id)
    finally:
        http_factory.load_vendor_budget = original
    assert waits == []
    assert [row["url"] for row in runs.read_jsonl(runs.run_dir(run_id) / "fetch_capped.jsonl")] == [paused]


def test_discover_keeps_its_share_after_verification_spent_the_first_half(pack_dir):
    # Campaign C22: guessed slugs in verification spent half the Jobvite cap, and discover, capped at the same half
    # of the run total, skipped the verified Zalando and Liferay boards as ``vendor_budget_exhausted``.
    _workday_pack(pack_dir, 4)
    pages: dict[str, int] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        pages[request.url.host] = pages.get(request.url.host, 0) + 1
        return httpx.Response(200, json=_jobs(json.loads(request.content)["offset"], 400))

    _overrides(handler)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced", {"max_requests_per_vendor": 40})
    budget = http_factory.load_vendor_budget(runs.load_run(run_id))
    for _ in range(20):
        budget.charge("workday")  # what earlier verification spent
    result = discover_ats(run_id)
    # Discover may spend up to 30 of 40 (fetch keeps 10): 10 pages, where the old ceiling allowed none.
    assert result["requests_by_vendor"] == {"workday": 10}
    assert sum(pages.values()) == 10 and result["candidates"] > 0


def test_fetch_waits_out_a_later_longer_pause_and_skips_one_it_cannot(pack_dir):
    # A/B session rn1: discover's pauses made fetch's Workday pause last 480 s (60 s doubled three times); fetch
    # waited 150 s of it and skipped 107 Workday postings as vendor_blocked.
    from ultron.infra.vendor_budget import VendorBudget

    hosts = _workday_pack(pack_dir, 1)

    def run_fetch(pauses_done: int) -> tuple[list[dict], list[float]]:
        clock = {"now": 1_000_000.0}
        waits: list[float] = []

        def sleep(seconds: float) -> None:
            waits.append(seconds)
            clock["now"] += seconds

        http_factory.set_test_overrides(
            transport=httpx.MockTransport(lambda request: httpx.Response(200, text=PAGE)),
            resolver=lambda h, p: ["93.184.216.34"], sleep=sleep, min_interval_per_host=0.0,
        )
        run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
        runs.mark_stage(run_id, "discover_ats")
        budget = VendorBudget(max_requests=100, cooldowns={"workday": 60.0}, state={"pauses": {"workday": pauses_done}},
                              clock=lambda: clock["now"])
        budget.record("workday", 429)
        budget.record("workday", 429)
        original = http_factory.load_vendor_budget
        http_factory.load_vendor_budget = lambda run, **_: budget
        try:
            urls = [f"https://{hosts[0]}/External/job/Remote-EU/ML_R-{i}" for i in range(3)]
            runs.write_jsonl(runs.run_dir(run_id) / "candidates.jsonl", [CandidateUrl(
                query_id="ats:x", query="", source_url=url, normalized_url=url, domain=hosts[0],
                source_type="ats_api", source_key="ats:workday:x").model_dump(mode="json") for url in urls])
            fetch_stage.fetch(run_id)
        finally:
            http_factory.load_vendor_budget = original
        return runs.read_jsonl(runs.run_dir(run_id) / "fetch_errors.jsonl"), waits

    errors, waits = run_fetch(3)  # the fourth pause: 480 s
    assert not any(e.get("error") == "vendor_blocked" for e in errors)
    assert 480 <= sum(waits) <= fetch_stage.MAX_PAUSE_WAIT
    errors, waits = run_fetch(4)  # the fifth pause, 960 s, outlasts the wait: skipped at once, no partial wait
    assert sum(e.get("error") == "vendor_blocked" for e in errors) == 3
    assert sum(waits) == 0


class _PausedWorkday:
    """A client whose run budget paused Workday (two 429s) or blocked it for the run."""

    def __init__(self, *, for_run: bool = False) -> None:
        from ultron.infra.vendor_budget import VendorBudget

        self.vendor_budget = VendorBudget(max_requests=100, cooldowns={} if for_run else {"workday": 60.0})
        self.vendor_budget.record("workday", 429)
        self.vendor_budget.record("workday", 429)

    def request_json(self, url, *args, **kwargs):
        from ultron.infra.net import VendorBlocked

        raise VendorBlocked("workday", "acme.wd1.myworkdayjobs.com")

    request_text = request_json


@pytest.mark.parametrize(("for_run", "reason"), [(False, "vendor_paused"), (True, "host_blocked")])
def test_seeds_verify_tells_a_vendor_pause_from_a_block(for_run, reason):
    # A/B ab-sc1: one Workday pause reported the call's 23 other Workday proposals host_blocked (blocked for the run).
    result = seeds.verify_proposal(
        seeds.Proposal(company="Acme", ats="workday", board="acme.wd1.myworkdayjobs.com/External"),
        client=_PausedWorkday(for_run=for_run), timeout=5, verify_only=True,
    )
    assert result.reason == reason
    assert reason in seeds.UNCHECKED_REASONS


def test_seeds_plan_does_not_exclude_companies_a_pause_left_unchecked(pack_dir):
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    rows = [{"company": "Checked Co", "ats": "lever", "board": "checked"},
            {"company": "Paused Co", "ats": "workday", "board": "paused.wd1.myworkdayjobs.com/External"}]
    results = [seeds.VerifyResult(seeds.proposal_from_row(rows[0]), "unresolved", None, 0, "no_board_found"),
               seeds.VerifyResult(seeds.proposal_from_row(rows[1]), "unresolved", None, 0, "vendor_paused")]
    record = seed_rounds.round_record(number=1, received=2, repeats=[], rows=rows, results=results,
                                      fitting_before=0, fitting_after=0)
    assert record["vendor_paused"] == 1 and record["checked"] == 1
    assert record["unchecked_companies"] == ["Paused Co"]
    assert not any("paused" in board for board in record["boards"])
    _companies, _boards, names = seed_rounds.tried(runs.load_run(run_id), [record])
    assert "Checked Co" in names and "Paused Co" not in names
