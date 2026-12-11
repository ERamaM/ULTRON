"""Miss trace: the outcome of each relevant job an ULTRON arm did not export."""

from __future__ import annotations

import json

import arm_trace as at
import pytest
from arm_inputs import ComparisonError


def _url(n):
    return f"https://jobs.example.test/{n}"


def _jsonl(rows):
    return "\n".join(json.dumps(r) for r in rows) + "\n"


def _texts():
    identity = at._identity
    return {
        "results.json": json.dumps({"rows": [{"apply_url": _url(1)}, {"apply_url": _url(2)}]}),
        "discarded.jsonl": _jsonl([{"apply_url": _url(3), "stage": "pre_filter", "reason": "non_eu_remote"}]),
        "finalize_discards.jsonl": _jsonl([{"apply_url": _url(4), "stage": "dedup", "reason": "duplicate_role"}]),
        "not_evaluated.jsonl": _jsonl([{"identity_key": identity(_url(5))}]),
        "ambiguous.jsonl": _jsonl([{"identity_key": identity(_url(6)), "job": {"apply_url": _url(6)}},
                                   {"identity_key": identity(_url(7)), "job": {"apply_url": _url(7)}}]),
        "evaluations.jsonl": _jsonl([{"identity_key": identity(_url(6)), "evaluation": {"keep": False}}]),
        "postings.jsonl": _jsonl([{"identity_key": identity(_url(8)), "candidate": {"normalized_url": _url(8)}}]),
        "fetch_errors.jsonl": _jsonl([{"url": _url(9), "error": "inaccessible"}]),
        "candidates.jsonl": _jsonl([{"normalized_url": _url(10), "ats_company": "Agent Only Co"},
                                    {"normalized_url": _url(9), "ats_company": "Other"}]),
        "board_report.jsonl": _jsonl([{"seed_key": "greenhouse:queried", "company": "Queried Co", "listed": 3}]),
    }


@pytest.mark.parametrize("n, company, expected", [
    (1, "", "exported"),
    (2, "", "exported_below_top_n"),
    (3, "", "discarded:pre_filter:non_eu_remote"),
    (4, "", "discarded:dedup:duplicate_role"),
    (5, "", "not_evaluated"),
    (6, "", "evaluated_rejected"),
    (7, "", "not_evaluated"),
    (8, "", "posting_not_queued"),
    (9, "", "fetch_failed"),
    (10, "", "candidate_not_fetched"),
    (11, "Queried Co", "employer_queried_job_missing"),
    (12, "Unknown Co", "employer_never_queried"),
    (13, "Agent Only Co", "employer_seen_board_not_queried"),  # an agent find is not a board query
])
def test_run_view_outcomes(n, company, expected):
    view = at.RunView(_texts())
    assert view.outcome({at._identity(_url(n))}, company, top_n=1) == expected


def test_trace_arm_counts_missed_relevant_jobs():
    jobs = {f"j{n}": {"title": f"T{n}", "company": "Unknown Co", "variants": [{"apply_url": _url(n), "location": ""}]}
            for n in (1, 3, 12)}
    pooled = {"jobs": jobs, "rows": {("scout", "1", 0): "j1", ("baseline", "1", 0): "j3", ("baseline", "1", 1): "j12"}}
    labels = {"j1": {"relevant": True}, "j3": {"relevant": True}, "j12": {"relevant": False}}
    result = at.trace_arm({"top_n": 25}, "scout", pooled, labels, {"1": at.RunView(_texts())})
    assert result["relevant_missed"] == 1
    assert result["outcome_counts"] == {"discarded:pre_filter:non_eu_remote": 1}
    assert result["jobs"][0]["outcomes"] == {"1": "discarded:pre_filter:non_eu_remote"}


def test_load_run_view_reports_unreadable_runs(tmp_path):
    with pytest.raises(ComparisonError, match="cannot be traced"):
        at.load_run_view("not-a-run", str(tmp_path))


def test_run_view_falls_back_to_ats_candidates_without_a_board_report():
    texts = {"candidates.jsonl": _jsonl([{"normalized_url": _url(1), "ats_company": "Expanded Co",
                                          "source_type": "ats_api"}])}
    view = at.RunView(texts)
    assert view.outcome({at._identity(_url(2))}, "Expanded Co", top_n=25) == "employer_queried_job_missing"


def test_run_view_excludes_skipped_boards_from_query_attribution():
    texts = {
        "board_report.jsonl": _jsonl([
            {"seed_key": "smartrecruiters:retired", "company": "Retired Co", "listed": 0,
             "skipped": True, "reason": "vendor_disabled"},
            {"seed_key": "greenhouse:empty", "company": "Queried Co", "listed": 0},
        ]),
    }
    view = at.RunView(texts)
    keys = {at._identity(_url(1))}
    assert view.outcome(keys, "Retired Co", top_n=25) == "employer_never_queried"
    assert view.outcome(keys, "Queried Co", top_n=25) == "employer_queried_job_missing"


def _feed_texts():
    feed = "https://feed.example.test/companies/acme/jobs/finance-lead"
    return {
        "results.json": json.dumps({"rows": [{"apply_url": "https://feed.example.test/x/controller",
                                              "company": "Grüns Co", "title": "Controller (Remote)"}]}),
        "candidates.jsonl": _jsonl([
            {"normalized_url": feed, "ats_company": "Acme", "ats_title": "Finance Lead", "source_type": "feed"},
            {"normalized_url": "https://agg.example.test/flywire-fpa", "company_hint": "Flywire",
             "ats_title": "FP&A Manager", "source_type": "web_search"},
        ]),
        "fetch_capped.jsonl": _jsonl([{"url": feed, "identity_key": at._identity(feed), "error": "max_pages_limit"}]),
        "agent_web.jsonl": _jsonl([{"url": "https://agg.example.test/1", "company": "Seen Co", "title": "Other"}]),
        "board_report.jsonl": _jsonl([{"seed_key": "greenhouse:queried", "company": "Queried Co", "listed": 3}]),
    }


def test_fetch_capped_is_its_own_outcome():
    view = at.RunView(_feed_texts())
    url = "https://feed.example.test/companies/acme/jobs/finance-lead"
    assert view.outcome({at._identity(url)}, "Acme", top_n=25) == "fetch_capped"


@pytest.mark.parametrize("company, title, expected", [
    ("ACME", "Finance Lead", "fetch_capped:by_title"),  # held under the feed URL, not the board URL
    ("Gruns Co", "Controller", "exported:by_title"),  # accents and remote noise folded
    ("Wire", "FP&A Manager", "employer_never_queried"),  # a whole name never matches inside "Flywire"
    ("Seen Co", "Finance Lead", "employer_seen_board_not_queried"),
    ("Queried Co", "Finance Lead", "employer_queried_job_missing"),
])
def test_run_view_matches_company_and_title_across_urls(company, title, expected):
    view = at.RunView(_feed_texts())
    board_url = {at._identity("https://boards.example.test/jobs/1")}
    assert view.outcome(board_url, company, top_n=25, title=title) == expected


def test_trace_arm_passes_titles():
    jobs = {"j1": {"title": "Finance Lead", "company": "Acme",
                   "variants": [{"apply_url": "https://boards.example.test/jobs/1", "location": ""}]}}
    result = at.trace_arm({"top_n": 25}, "ultron", {"jobs": jobs, "rows": {("baseline", "1", 0): "j1"}}, {"j1": {"relevant": True}},
                          {"1": at.RunView(_feed_texts())})
    assert result["jobs"][0]["outcomes"] == {"1": "fetch_capped:by_title"}


@pytest.mark.parametrize("company, title, expected", [
    ("Grüns", "Analyst", "gruns|analyst"),
    ("", "Analyst", ""),
    ("Acme", "", ""),
])
def test_job_key(company, title, expected):
    assert at.job_key(company, title) == expected


def _office_texts():
    feed = "https://feed.example.test/acme/finance-lead-berlin"
    return {
        "candidates.jsonl": _jsonl([{"normalized_url": feed, "ats_company": "Acme", "ats_title": "Finance Lead",
                                     "ats_location": "Berlin, Germany", "source_type": "feed"}]),
        "fetch_capped.jsonl": _jsonl([{"url": feed, "identity_key": at._identity(feed), "error": "max_pages_limit"}]),
        "board_report.jsonl": _jsonl([{"seed_key": "greenhouse:acme", "company": "Acme", "listed": 3}]),
    }


@pytest.mark.parametrize("locations, expected", [
    (("Madrid, Spain",), "employer_queried_job_missing"),  # another office's posting is not the missed job
    (("Madrid, Spain", "Germany, Berlin"), "fetch_capped:by_title"),  # one pooled variant is that office
    (("",), "fetch_capped:by_title"),  # no pooled location: nothing contradicts the match
])
def test_title_fallback_needs_a_compatible_location(locations, expected):
    view = at.RunView(_office_texts())
    board_url = {at._identity("https://boards.example.test/jobs/1")}
    assert view.outcome(board_url, "Acme", top_n=25, title="Finance Lead", locations=locations) == expected


@pytest.mark.parametrize("first, second, expected", [
    ("Remote", "Remote - Spain", True),  # the same remote posting written more or less precisely
    ("Remote - Germany", "Remote - Spain", False),
    ("Spain (Remote)", "remote, spain", True),
    ("Berlin", "Remote", False),
    ("", "Berlin", True),
])
def test_locations_compatible(first, second, expected):
    assert at.locations_compatible(first, second) is expected
    assert at.locations_compatible(second, first) is expected


def test_trace_arm_passes_variant_locations():
    jobs = {"j1": {"title": "Finance Lead", "company": "Acme",
                   "variants": [{"apply_url": "https://boards.example.test/jobs/1", "location": "Madrid, Spain"}]}}
    result = at.trace_arm({"top_n": 25}, "ultron", {"jobs": jobs, "rows": {("baseline", "1", 0): "j1"}}, {"j1": {"relevant": True}},
                          {"1": at.RunView(_office_texts())})
    assert result["jobs"][0]["outcomes"] == {"1": "employer_queried_job_missing"}



def test_trace_arm_attributes_a_board_query_across_company_display_names():
    url = "https://example-tenant.recruitee.com/o/mechanical-engineer"
    jobs = {"j1": {"title": "Engineer", "company": "Example GmbH",
                   "variants": [{"apply_url": url, "location": "Berlin"}]}}
    result = at.trace_arm(
        {"top_n": 25}, "ultron", {"jobs": jobs, "rows": {("baseline", "1", 0): "j1"}}, {"j1": {"relevant": True}},
        {"1": at.RunView({"board_report.jsonl": _jsonl([
            {"seed_key": "recruitee:example-tenant", "company": "Example", "listed": 70},
        ])})},
    )
    assert result["jobs"][0]["outcomes"] == {"1": "employer_queried_job_missing"}


@pytest.mark.parametrize(("wanted", "result"), [
    ("https://jobs.lever.co/acme/02345678-9abc-4def-b012-001122334455", "employer_queried_job_missing"),
    ("https://jobs.eu.lever.co/acme/12345678-9abc-4def-b012-001122334455?lever-source=direct", "exported"),
    ("https://careers.example.test/copy/1", "exported:by_title"),
])
def test_same_title_trace_respects_distinct_requisitions_on_one_board(wanted, result):
    exported = {"company": "Acme", "title": "Design Engineer", "location": "Paris",
                "apply_url": "https://jobs.lever.co/acme/12345678-9abc-4def-b012-001122334455"}
    run = at.RunView({
        "results.json": json.dumps({"rows": [exported]}),
        "board_report.jsonl": json.dumps({"company": "Acme", "seed_key": "lever:acme"}),
    })

    assert run.outcome({at._identity(wanted)}, "Acme", 25, "Design Engineer", ("Paris",), urls=(wanted,)) == result


@pytest.mark.parametrize("seed_key, skipped, url", [
    ("recruitee:example-tenant", True, "https://example-tenant.recruitee.com/o/engineer"),
    ("recruitee:nearby-tenant", False, "https://example-tenant.recruitee.com/o/engineer"),
    ("greenhouse:example-tenant", False, "https://example-tenant.test/jobs?gh_jid=123"),
])
def test_board_query_attribution_requires_same_active_vendor_board(seed_key, skipped, url):
    view = at.RunView({"board_report.jsonl": _jsonl([
        {"seed_key": seed_key, "company": "Other", "listed": 0, "skipped": skipped},
    ])})
    assert view.outcome({at._identity(url)}, "Example GmbH", top_n=25, urls=(url,)) == "employer_never_queried"


@pytest.mark.parametrize("ingested, submitted, expected", [
    (False, False, "search_result_not_ingested"),
    (False, True, "employer_seen_board_not_queried"),
    (True, True, "candidate_not_fetched"),
])
def test_recorded_search_result_precedes_employer_attribution_but_not_job_stages(ingested, submitted, expected):
    url = "https://example.test/karriere.html"
    texts = {
        "agent_web_search_log.jsonl": "partial JSON\n" + _jsonl([
            {"returned_allowed_urls": f"{url}?utm_source=ignored-scalar"},
            {"returned_allowed_urls": [None, f"{url}?utm_source=test"]},
        ]),
    }
    if ingested:
        texts["candidates.jsonl"] = _jsonl([{"url": url}])
    if submitted:
        texts["agent_web.jsonl"] = _jsonl([{"url": url, "company": "Example GmbH"}])
    view = at.RunView(texts)
    assert view.outcome({at._identity(url)}, "Example GmbH", top_n=25, urls=(url,)) == expected
    other = "https://example.test/unrelated"
    assert view.outcome({at._identity(other)}, "Other", top_n=25, urls=(other,)) == "employer_never_queried"


def test_load_run_view_reads_optional_returned_urls(tmp_path):
    run_id = "20261211-030000-abcdef"
    run = tmp_path / "runs" / run_id
    run.mkdir(parents=True)
    (run / "run.json").write_text("{}", encoding="utf-8")
    (run / "postings.jsonl").write_text("", encoding="utf-8")
    url = _url(1)
    (run / "agent_web_search_log.jsonl").write_text(_jsonl([{"returned_allowed_urls": [url]}]), encoding="utf-8")
    view = at.load_run_view(run_id, str(tmp_path))
    assert view.outcome({at._identity(url)}, "Example GmbH", top_n=25, urls=(url,)) == "search_result_not_ingested"



@pytest.mark.parametrize(("title_url", "listed_title", "candidate_url", "returned", "expected"), [
    ("https://example-tenant.recruitee.com/o/wanted", "Mechanical Engineer (m/w/d)", "", False,
     "board_title_seen_not_candidate:by_title"),
    ("https://different-tenant.recruitee.com/o/wanted", "Mechanical Engineer", "", False,
     "employer_never_queried"),
    ("https://example-tenant.recruitee.com/o/wanted", "Manufacturing Engineer", "", False,
     "employer_queried_job_missing"),
    ("https://example-tenant.recruitee.com/o/wanted", "Mechanical Engineer",
     "https://example-tenant.recruitee.com/o/other-office", False, "employer_queried_job_missing"),
    ("https://example-tenant.recruitee.com/o/wanted", "Mechanical Engineer",
     "https://example-tenant.recruitee.com/o/wanted", True, "candidate_not_fetched"),
    ("https://example-tenant.recruitee.com/o/wanted", "Mechanical Engineer",
     "https://example.test/ats-candidate", False, "employer_queried_job_missing"),
    ("https://example-tenant.recruitee.com/o/wanted", "Mechanical Engineer", "", True,
     "search_result_not_ingested"),
])
def test_title_only_listing_evidence_tracks_board_and_yields_to_exact_job_stages(
    title_url, listed_title, candidate_url, returned, expected,
):
    texts = {
        "board_report.jsonl": _jsonl([{"seed_key": "recruitee:example-tenant", "listed": 70}]),
        "board_listings.jsonl": _jsonl([{"seed_key": "recruitee:example-tenant", "titles": [listed_title]}]),
    }
    if candidate_url:
        candidate = {"url": candidate_url, "title": "Mechanical Engineer", "location": "Hamburg", "company": "Example"}
        if candidate_url.endswith("/ats-candidate"):
            candidate.update(source_type="ats_api", source_key="recruitee:example-tenant")
        texts["candidates.jsonl"] = _jsonl([candidate])
    if returned:
        texts["agent_web_search_log.jsonl"] = _jsonl([{"returned_allowed_urls": [title_url]}])
    assert at.RunView(texts).outcome(
        {at._identity(title_url)}, "Example", top_n=25, title="Mechanical Engineer", locations=("Berlin",),
        urls=(title_url,),
    ) == expected

@pytest.mark.parametrize(("attempt", "reports", "expected"), [
    ("recruitee:sample", [], "employer_board_attempted_without_listings"),
    ("recruitee:other", [], "employer_never_queried"),
    ("recruitee:sample", [{"seed_key": "recruitee:sample", "listed": 0}], "employer_queried_job_missing"),
    ("recruitee:sample", [{"seed_key": "recruitee:sample", "skipped": True}], "employer_never_queried"),
    ("recruitee:sample", [{"seed_key": "recruitee:other", "company": "Example GmbH", "listed": 0}],
     "employer_board_attempted_without_listings"),
])
def test_recorded_board_attempt_without_listings_requires_same_tenant(attempt, reports, expected):
    url = "https://sample.recruitee.com/o/wanted"
    view = at.RunView({
        "seed_attempts.jsonl": _jsonl([{"seed_key": attempt}]),
        "board_report.jsonl": _jsonl(reports),
    })
    assert view.outcome({at._identity(url)}, "Example GmbH", top_n=25, urls=(url,)) == expected


@pytest.mark.parametrize(("exports", "expected"), [
    (["https://boards.greenhouse.io/acme/jobs/4001234567"], "exported"),
    (["https://boards.eu.greenhouse.io/acme/jobs/4001234567"], "exported_with_other_greenhouse_region"),
    (["https://boards.eu.greenhouse.io/acme/jobs/4001234567",
      "https://boards.greenhouse.io/acme/jobs/4001234567"], "exported_below_top_n"),
    (["https://boards.greenhouse.io/acme/jobs/4001234567",
      "https://boards.eu.greenhouse.io/acme/jobs/4001234567"], "exported"),
])
def test_export_trace_preserves_pooled_greenhouse_region(exports, expected):
    url = "https://job-boards.greenhouse.io/acme/jobs/4001234567"
    view = at.RunView({"results.json": json.dumps({"rows": [{"apply_url": item} for item in exports]})})
    pooled = {"jobs": {"j1": {"title": "Engineer", "company": "Acme", "variants": [{"apply_url": url}]}}, "rows": {("baseline", "1", 0): "j1"}}
    result = at.trace_arm({"top_n": 1}, "ultron", pooled, {"j1": {"relevant": True}}, {"1": view})
    assert result["outcome_counts"] == {expected: 1}

@pytest.mark.parametrize(("evidence", "expected"), [
    ("search", "search_result_not_ingested"),
    ("same_region_discard", "discarded:pre_filter:closed"),
    ("other_region_discard", "exported_with_other_greenhouse_region"),
])
def test_other_region_export_does_not_hide_exact_evidence(evidence, expected):
    url = "https://boards.eu.greenhouse.io/acme/jobs/4001234567"
    other = "https://boards.greenhouse.io/acme/jobs/4001234567"
    texts = {"results.json": json.dumps({"rows": [{"apply_url": other}]})}
    if evidence == "search":
        texts["agent_web_search_log.jsonl"] = _jsonl([{"returned_allowed_urls": [url]}])
    else:
        discarded = url if evidence == "same_region_discard" else other
        texts["discarded.jsonl"] = _jsonl([{"apply_url": discarded, "stage": "pre_filter", "reason": "closed"}])
    view = at.RunView(texts)
    assert view.outcome({at._identity(url)}, "Acme", top_n=1, urls=(url,)) == expected
