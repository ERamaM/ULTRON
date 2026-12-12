"""Reusing a complete posting from its own public ATS board, with no extra page or provider budget."""

from __future__ import annotations

import json

import httpx
import pytest

from ultron import seeds
from ultron.core.ats.clients.ashby import fetch_ashby_jobs
from ultron.core.ats.clients.lever import fetch_lever_jobs
from ultron.core.models import AtsBoardSeed, CandidateUrl
from ultron.core.rules.hard_filters import apply_hard_filters, is_open_status_ok
from ultron.infra.http_errors import RequestBudgetExceeded, VendorBlocked
from ultron.profiles import store as profiles
from ultron.stages import fetch as fetch_stage
from ultron.stages import http_factory
from ultron.stages.board_listing import BOARD_LISTING_FIELDS, MAX_BOARD_TEXT_CHARS, board_listing_job
from ultron.stages.discover import clean_posting, discover_ats, posting_candidate
from ultron.stages.evaluate import pending_batch
from ultron.stages.filter import filter_run
from ultron.stages.finalize import finalize
from ultron.storage import runs

ID = "11111111-2222-4333-8444-555555555555"
NEXT = "22222222-3333-4444-8555-666666666666"
TITLE = "Senior Machine Learning Engineer"
TEXT = "We hire colleagues to work together in a diverse team.\nYou will build and maintain distributed systems."
LIMIT = "You must live in Canada."
ASHBY = f"https://jobs.ashbyhq.com/Acme/{ID}"
LEVER = f"https://jobs.lever.co/Acme/{ID}"
EU = f"https://jobs.eu.lever.co/Acme/{ID}"


def _ashby(url=ASHBY, **overrides):
    return {
        "id": ID, "title": TITLE, "jobUrl": url, "applyUrl": f"{url}/application",
        "isListed": True, "isRemote": False, "workplaceType": "On-site",
        "location": "Toronto", "secondaryLocations": [{"location": "Vancouver"}],
        "publishedAt": "2026-10-10T12:00:00.000+00:00", "descriptionPlain": f"{TEXT}\n{LIMIT}",
        **overrides,
    }


def _lever(url=LEVER, **overrides):
    return {
        "id": ID, "text": TITLE, "hostedUrl": url, "applyUrl": f"{url}/apply",
        "createdAt": 1759000000000, "workplaceType": "remote",
        "categories": {"location": "Remote", "allLocations": ["Remote", "Boston"]}, "country": "US",
        "descriptionPlain": TEXT, "lists": [{"text": "Experience", "content": "<ul><li>A</li><li>B</li></ul>"}],
        "additionalPlain": LIMIT, **overrides,
    }


def _candidate(payload, board=None, *, eu=False, duplicate=None, unverified=False):
    vendor = "ashby" if "jobUrl" in payload else "lever"
    token = board or ("acme" if vendor == "ashby" else "Acme")
    seed = AtsBoardSeed(seed_id="id", company="Acme", ats=vendor, board_identifier=token)
    rows = [None, payload] if duplicate is None else [payload, duplicate]

    class Client:
        def request_json(self, url, **kwargs):
            if vendor == "ashby":
                return {"jobs": rows}
            return [] if eu and "api.eu." not in url else rows

    loader = fetch_ashby_jobs if vendor == "ashby" else fetch_lever_jobs
    posting = loader(token, client=Client())[0]
    candidate = posting_candidate(seed, clean_posting(posting), unverified_employer=unverified)
    assert candidate is not None
    return candidate


@pytest.mark.parametrize(("url", "eu"), [(LEVER, False), (EU, True)])
def test_lever_uses_the_matching_region_and_complete_sections_without_promoting_created_at(url, eu):
    candidate = _candidate(_lever(url), eu=eu)
    job = board_listing_job(candidate)
    assert job is not None
    assert (job.apply_url, job.title, job.company) == (url, TITLE, "Acme")
    assert (job.location, job.remote_text) == ("Remote, United States; Boston", "remote")
    assert job.body_text == f"{TEXT}\nExperience\nA\nB\n{LIMIT}"
    assert job.apply_available and not job.posting_date_verified and job.posting_date is None


def test_ashby_preserves_its_board_case_location_list_and_explicit_workplace_when_the_page_is_out_of_budget():
    candidate = _candidate(_ashby())
    assert board_listing_job(candidate) is None  # the page can supply applicant restrictions
    job = board_listing_job(candidate, allow_fallback=True)
    assert job is not None
    assert (job.apply_url, job.title, job.company) == (ASHBY, TITLE, "Acme")
    assert (job.location, job.remote_text) == ("Toronto; Vancouver", "On-site")
    assert job.body_text == f"{TEXT}\n{LIMIT}"
    assert job.posting_date_verified and job.posting_date == "2026-10-10"
    assert not job.apply_available and not job.applicant_locations


def test_no_publication_claim_from_an_invalid_ashby_date_or_timestamp_of_an_edit():
    job = board_listing_job(_candidate(_ashby(publishedAt="2026-02-31", updatedAt="2026-02-10")), allow_fallback=True)
    assert job is not None and job.posting_date is None and not job.posting_date_verified


@pytest.mark.parametrize("row", [
    _ashby(isListed=None), _ashby(isListed="false"), _ashby(isArchived="true"),
    _ashby(url=ASHBY.replace("Acme", "Other")), _ashby(url=LEVER), _ashby(id=NEXT),
    _ashby(validThrough="2020-01-01"), _ashby(secondaryLocations=[None]),
    _ashby(descriptionPlain={"text": TEXT}), _ashby(descriptionPlain="Click here"),
    _ashby(descriptionPlain="A" * MAX_BOARD_TEXT_CHARS + " Applications are closed."),
    _lever(url=EU), _lever(url=ASHBY), _lever(id=NEXT), _lever(url=LEVER.replace("Acme", "acme")),
    _lever(url=LEVER.replace(ID, "not-a-posting"), id="not-a-posting"), _lever(url=LEVER.replace("https", "http")),
    _lever(url=LEVER.replace("lever.co", "lever.co.example.com")), _lever(url=LEVER.replace("jobs", "name@jobs")),
    _lever(url=LEVER + "?job=" + NEXT), _lever(url=LEVER + "#apply"), _lever(url=LEVER + "/apply"),
    _lever(applyUrl=EU + "/apply"), _lever(applyUrl=""), _lever(applyUrl=LEVER.replace(ID, NEXT) + "/apply"),
    _lever(state="closed"), _lever(isListed=False), _lever(lists=[{"text": "Required"}]),
    _lever(descriptionPlain=None), _lever(additionalPlain=["closing soon"]), _lever(categories=None),
    _lever(salaryDescriptionPlain="X" * MAX_BOARD_TEXT_CHARS),
    _lever(descriptionPlain="Verify you are human.\n" + TEXT), _lever(categories={"location": "Berlin", "allLocations": [None]}),
])
def test_unusable_or_ambiguous_evidence_stays_on_the_normal_page_path(row):
    # A missing visibility flag is still eligible for an ordinary page read.
    if row.get("isListed", True) is None:
        row = dict(row)
        del row["isListed"]
    candidate = _candidate(row)
    assert not candidate.board_text and not candidate.board_posting_url


@pytest.mark.parametrize("overrides", [
    {"domain": "example.com"}, {"matched_vendor": "ashby"}, {"source_type": "web_search"},
    {"source_key": "lever:acme"}, {"source_key": "lever:other"}, {"ats_company": ""},
    {"hit_title": "Another title"}, {"source_url": EU}, {"normalized_url": EU}, {"board_posting_url": EU},
    {"board_text": TEXT * 400}, {"board_text": ""}, {"board_published_at": "2026-02-01"},
])
def test_a_mismatched_candidate_never_reuses_listing_evidence(overrides):
    candidate = _candidate(_lever()).model_copy(update=overrides)
    assert board_listing_job(candidate, allow_fallback=True) is None


@pytest.mark.parametrize("row", [_lever(), _ashby()])
def test_conflicting_duplicates_in_one_board_require_the_page(row):
    other = {**row, "descriptionPlain": f"{TEXT}\nThis position is closed."}
    assert not _candidate(row, duplicate=other).board_text


def test_a_late_closing_notice_is_reviewed_by_the_usual_rules():
    job = board_listing_job(_candidate(_lever(additionalPlain=f"{TEXT * 30}\nThis position is closed.")))
    assert job is not None
    assert not is_open_status_ok(job.body_text, job.apply_available, job.is_open_hint)


@pytest.fixture
def run_board(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()

    def run(candidates, *, max_pages=10, handler=None, used=(), blocked=None, profile=None):
        requests = []

        def page(request):
            requests.append(str(request.url))
            if handler:
                return handler(request)
            return httpx.Response(200, text=f"<h1>{TITLE}</h1><p>{TEXT * 4}</p>")

        http_factory.set_test_overrides(
            transport=httpx.MockTransport(page), resolver=lambda h, p: ["93.184.216.34"],
            sleep=lambda s: None, min_interval_per_host=0.0, min_interval_per_vendor=0.0,
        )
        run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
        run.run_id = run_id
        snapshot = runs.load_run(run_id)
        if profile:
            snapshot["profile_snapshot"] = profile
        snapshot["settings"].update(max_pages=max_pages, max_requests_per_vendor=1)
        runs._write_run(run_id, snapshot)
        budget = http_factory.load_vendor_budget(snapshot, stage="discover")
        for vendor in used:
            budget.charge(vendor)
        if blocked:
            budget.record(blocked, 429)
            budget.record(blocked, 429)
        out = runs.run_dir(run_id)
        runs.write_jsonl(out / "candidates.jsonl", candidates)
        runs.mark_stage(run_id, "discover_ats")
        summary = fetch_stage.fetch(run_id)
        return summary, requests, runs.read_jsonl(out / "postings.jsonl"), runs.read_jsonl(out / "fetch_errors.jsonl")

    return run


def test_a_complete_lever_listing_only_costs_one_page_slot_and_carries_no_ownership_claim(run_board):
    candidate = _candidate(_lever(EU), eu=True, unverified=True)
    summary, requests, rows, errors = run_board([candidate, candidate], max_pages=1)
    assert summary["fetched"] == 1 and not errors and summary["capped"] == summary["requests"] == 0
    assert not requests
    [row] = rows
    assert row["candidate"]["unverified_employer"] and row["ats_fingerprint"]
    assert row["job"]["apply_url"] == EU and LIMIT in row["job"]["body_text"]
    assert not BOARD_LISTING_FIELDS.intersection(row["candidate"])


def test_an_available_ashby_page_keeps_its_own_text_and_applicant_requirements(run_board):
    details = {"@context": "https://schema.org", "@type": "JobPosting", "title": TITLE,
               "applicantLocationRequirements": {"@type": "Country", "name": "Australia"}}
    html = (f'<script type="application/ld+json">{json.dumps(details)}</script>'
            f"<h1>{TITLE}</h1><p>{'Ordinary page evidence. ' * 20}</p>")
    _, requests, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [ASHBY] and not errors
    [job] = [row["job"] for row in rows]
    assert "Ordinary page evidence" in job["body_text"] and LIMIT not in job["body_text"]
    assert "Australia" in job["applicant_locations"]


def _web():
    url = "https://employer.example.org/career/72"
    return CandidateUrl(query_id="q", query="engineer", source_type="web_search", domain="employer.example.org",
                        source_url=url, normalized_url=url, hit_title=TITLE)


def test_spare_slots_recover_both_first_and_later_exhausted_ashby_rows_in_order(run_board):
    first = _candidate(_ashby())
    second = _candidate(_ashby(ASHBY.replace(ID, NEXT), id=NEXT))
    summary, requests, rows, errors = run_board([first, second, _web()], used=["ashby"], max_pages=3)
    assert requests == [_web().source_url] and not errors
    assert summary["fetched"] == 3 and summary["requests"] == 1
    assert [row["job"]["apply_url"] for row in rows] == [_web().source_url, ASHBY, second.source_url]
    assert not rows[1]["job"]["apply_available"] and rows[1]["job"]["body_text"].endswith(LIMIT)


@pytest.mark.parametrize("row, vendor", [(_ashby(), "ashby"), (_lever(), "lever")])
def test_exhausted_board_never_displaces_another_source_at_the_page_cap(run_board, row, vendor):
    summary, requests, rows, errors = run_board([_candidate(row), _web()], max_pages=1, used=[vendor])
    assert requests == [_web().source_url]
    assert summary["fetched"] == 1 and summary["failed"] == 1 and summary["capped"] == 0
    assert rows[0]["job"]["apply_url"] == _web().source_url
    assert errors[0]["error"] == f"vendor_budget_exhausted: {vendor}"


@pytest.mark.parametrize("status", [403, 404, 410])
def test_a_negative_page_response_is_never_replaced_by_a_board_description(run_board, status):
    _, _, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(status))
    assert not rows and errors


@pytest.mark.parametrize("failure", [
    VendorBlocked("ashby", "jobs.ashbyhq.com"), RequestBudgetExceeded(scope="host", host="jobs.ashbyhq.com"),
    RequestBudgetExceeded(scope="global"), RequestBudgetExceeded(scope="vendor", vendor="lever"),
])
def test_other_stops_do_not_authorize_an_ashby_backup(monkeypatch, run_board, failure):
    def fail(*args, **kwargs):
        raise failure

    monkeypatch.setattr(fetch_stage, "fetch_posting", fail)
    _, _, rows, errors = run_board([_candidate(_ashby())])
    assert not rows and errors


@pytest.mark.parametrize("row, region", [
    (_ashby(), False),
    (_lever(EU, applyUrl=""), True),
])
def test_an_unambiguous_shell_recovery_does_not_replace_a_missing_application_form(run_board, row, region):
    candidate = _candidate(row, eu=region)
    html = f"<html><head><title>{TITLE}</title></head><body><script src='app.js'></script></body></html>"
    _, requests, rows, errors = run_board([candidate], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [candidate.source_url]
    if region:  # no matching Lever application form
        assert not rows or LIMIT not in rows[0]["job"]["body_text"]
    else:
        assert not errors and rows[0]["job"]["body_text"].endswith(LIMIT)
        assert not rows[0]["job"]["apply_available"]


@pytest.mark.parametrize("visible", ["Verify you are human", "This position is closed.", "Australia only."])
def test_a_short_page_with_challenge_closure_or_restrictions_is_not_replaced(run_board, visible):
    html = f"<html><body>{visible}<script src='app.js'></script></body></html>"
    _, _, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(200, text=html))
    assert errors or visible in rows[0]["job"]["body_text"]
    assert all(LIMIT not in row["job"]["body_text"] for row in rows)


def test_an_empty_page_with_a_structured_deadline_is_not_reopened(run_board):
    details = {"@context": "https://schema.org", "@type": "JobPosting", "title": TITLE, "validThrough": "2000-01-01"}
    html = f'<script type="application/ld+json">{json.dumps(details)}</script>'
    _, _, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(200, text=html))
    assert errors or rows[0]["job"]["valid_through_expired"]
    assert all(LIMIT not in row["job"]["body_text"] for row in rows)


@pytest.mark.parametrize("missing", ["id", "applyUrl"])
def test_ashby_requires_two_independent_matching_references(missing):
    row = _ashby()
    del row[missing]
    assert _candidate(row).board_text
    row.pop("id", None)
    row.pop("applyUrl", None)
    assert not _candidate(row).board_text


@pytest.mark.parametrize("row, board", [
    (_ashby(applyUrl=ASHBY.replace(ID, NEXT) + "/application"), "acme"),
    (_ashby(applyUrl=ASHBY.replace("Acme", "Other") + "/application"), "acme"),
    (_ashby(isRemote=True, workplaceType=""), "acme"),
    (_ashby(url=ASHBY.replace("Acme", "jobs")), "jobs"),
    (_lever(url=LEVER.replace("Acme", "Jobgether")), "Jobgether"),
    (_lever(description="<p>Different text. No longer accepting applications.</p>"), "Acme"),
    (_lever(additional="<p>Applicants must be based in Spain.</p>"), "Acme"),
    (_lever(lists=1), "Acme"),
])
def test_another_reference_or_unaccounted_evidence_requires_the_page(row, board):
    assert not _candidate(row, board).board_text


def test_a_hidden_duplicate_cannot_leave_its_visible_copy_eligible():
    assert not _candidate(_ashby(), duplicate=_ashby(isListed=False)).board_text


def test_ashby_keeps_a_vendor_issued_encoded_space_in_the_board_token():
    url = ASHBY.replace("Acme", "Acme%20SA")
    assert _candidate(_ashby(url), "acme%20sa").board_posting_url == url


def test_board_bodies_retain_the_restrictions_needed_by_the_profile_filters():
    requirement = "Candidates must be based in Canada to collaborate with our UK team."
    row = _lever(categories={"location": "London"}, country="GB", additionalPlain=requirement,
                 salaryDescriptionPlain="Compensation depends on location.")
    job = board_listing_job(_candidate(row))
    assert job is not None and f"\n{requirement}\nCompensation" in job.body_text
    assert apply_hard_filters(job, ["lever.co"], target_regions=["United Kingdom", "Remote Europe"],
                              home_countries=["united kingdom"]) == (False, "non_eu_remote")
    ashby = board_listing_job(_candidate(_ashby()), allow_fallback=True)
    assert apply_hard_filters(ashby, ["ashbyhq.com"]) == (False, "hybrid_or_not_explicit_remote")


def test_a_contradictory_page_canonical_is_not_an_empty_posting(run_board):
    canonical = ASHBY.replace(ID, NEXT)
    html = f'<title>{TITLE}</title><link rel="canonical" href="{canonical}"><script src="app.js"></script>'
    _, _, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(200, text=html))
    assert errors or LIMIT not in rows[0]["job"]["body_text"]


def test_a_page_retried_after_a_response_does_not_count_as_unrequested(run_board):
    _, requests, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(503))
    assert requests == [ASHBY] and not rows and errors


def test_a_legacy_web_row_carrying_board_fields_stays_a_web_read(run_board):
    candidate = _candidate(_lever()).model_copy(update={"source_type": "web_search"})
    _, requests, rows, _ = run_board([candidate])
    assert requests == [LEVER] and LIMIT not in rows[0]["job"]["body_text"]


def test_discovery_keeps_the_public_url_from_the_regional_endpoint_without_a_second_read(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    seed = AtsBoardSeed(seed_id="lever:Acme", company="Acme", ats="lever", board_identifier="Acme",
                        profiles=[profiles.EXAMPLE_SLUG])
    seeds.add_seeds([seed], profile_slug=profiles.EXAMPLE_SLUG)
    requests = []

    def handler(request):
        requests.append(request.url.host)
        if request.url.host == "api.eu.lever.co" and request.url.path == "/v0/postings/Acme":
            return httpx.Response(200, json=[_lever(EU, categories={"location": "Remote - Spain"}, country="ES")])
        return httpx.Response(404)

    http_factory.set_test_overrides(transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
                                    sleep=lambda s: None, min_interval_per_host=0.0, min_interval_per_vendor=0.0)
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    discover_ats(run_id)
    summary = fetch_stage.fetch(run_id)
    assert summary["fetched"] == 1 and summary["requests"] == 0
    assert requests == ["api.lever.co", "api.eu.lever.co"]
    [row] = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")
    assert row["job"]["apply_url"] == EU and row["job"]["body_text"].endswith(LIMIT)


def test_a_blocked_vendor_is_not_a_budget_shortfall(run_board):
    _, requests, rows, errors = run_board([_candidate(_lever())], blocked="lever")
    assert not rows and not requests and errors[0]["error"] == "vendor_blocked"


def test_when_only_one_slot_is_left_the_next_eligible_listing_wins(run_board):
    candidates = []
    for index in range(8):
        identifier = f"{ID[:-4]}{index:04d}"
        candidates.append(_candidate(_ashby(ASHBY.replace(ID, identifier), id=identifier)))
    summary, requests, rows, errors = run_board([*candidates, _web()], max_pages=3)
    assert requests == [candidates[0].source_url, _web().source_url]
    assert [row["job"]["apply_url"] for row in rows] == [*requests, candidates[1].source_url]
    assert summary["capped"] == 0 and summary["failed"] == len(errors) == 6


def test_a_large_matching_lever_board_uses_its_body_once_per_unique_posting(run_board):
    payload, board_requests = [], []
    for index in range(60):
        identifier = f"{ID[:-4]}{index:04d}"
        payload.append(_lever(LEVER.replace(ID, identifier), id=identifier))

    class Client:
        def request_json(self, url, **kwargs):
            board_requests.append(url)
            return payload

    seed = AtsBoardSeed(seed_id="id", company="Acme", ats="lever", board_identifier="Acme")
    postings = fetch_lever_jobs(seed.board_identifier, client=Client())
    candidates = [posting_candidate(seed, clean_posting(posting)) for posting in postings]
    summary, requests, rows, errors = run_board([*candidates, *candidates], max_pages=60)
    assert board_requests == ["https://api.lever.co/v0/postings/Acme?mode=json"]
    assert summary["requests"] == 0 and not requests and not errors
    assert summary["fetched"] == len({row["identity_key"] for row in rows}) == 60


@pytest.mark.parametrize("changes", [
    {"isRemote": True, "workplaceType": "Remote"}, {"isRemote": True, "workplaceType": "Hybrid"},
    {"workplaceType": ""}, {"workplaceType": "Hybrid"}, {"isRemote": True}, {"location": "Remote"},
    {"workplaceType": "O-n-s-i-t-e"}, {"descriptionPlain": f"{TEXT}\nNo office attendance is required."},
    {"descriptionPlain": f"{TEXT}\nThis position may be performed remotely."},
    {"title": f"{TITLE} (Hybrid)"}, {"secondaryLocations": [{"location": "Remote - Germany"}]},
])
def test_an_unread_ashby_page_cannot_promote_uncertain_eligibility_even_without_an_agent(run_board, changes):
    raw = _ashby(location="Madrid", secondaryLocations=[], descriptionPlain=TEXT)
    raw.update(changes)
    _, requests, rows, errors = run_board([_candidate(raw)], used=["ashby"])
    run_id = run_board.run_id
    filter_run(run_id)
    batch = pending_batch(run_id)
    assert finalize(run_id)["roles"] == 0
    assert not requests and not rows and errors[0]["error"] == "vendor_budget_exhausted: ashby"
    assert batch["pending"] == 0


@pytest.mark.parametrize("workplace", ["Remote", "Hybrid"])
def test_a_read_ashby_shell_keeps_both_the_applicant_country_and_workplace(run_board, workplace):
    candidate = _candidate(_ashby(isRemote=True, workplaceType=workplace))
    details = {"@context": "https://schema.org", "@type": "JobPosting", "title": TITLE,
               "applicantLocationRequirements": {"@type": "Country", "name": "Australia"}}
    html = f'<title>{TITLE}</title><script type="application/ld+json">{json.dumps(details)}</script>'
    _, requests, rows, errors = run_board([candidate], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [ASHBY] and not errors
    [job] = [row["job"] for row in rows]
    assert "Australia" in job["applicant_locations"] and job["remote_text"] == workplace
    assert job["body_text"].endswith(LIMIT) and not job["apply_available"]


def test_a_remote_ashby_shell_without_structured_applicant_evidence_stays_a_shell(run_board):
    candidate = _candidate(_ashby(isRemote=True, workplaceType="Remote"))
    html = f"<html><title>{TITLE}</title><script src='app.js'></script></html>"
    _, requests, rows, errors = run_board([candidate], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [ASHBY] and not rows and errors[0]["error"] == "js_shell"


def test_a_matching_on_site_profile_can_actually_keep_a_recovered_local_role(run_board):
    row = _ashby(title="Senior Logistics Coordinator", location="Madrid", secondaryLocations=[],
                 descriptionPlain="Lead the logistics team and coordinate shipments across our warehouses.\n"
                                  "Work on-site in Madrid and plan supplier deliveries.")
    profile = {"criteria": {"location_scope": {"preferred": ["Spain"]}, "role_focus_terms": ["logistics"],
                            "remote_policy": {"required": "any"}}}
    _, requests, rows, errors = run_board([_candidate(row)], profile=profile, used=["ashby"])
    assert not requests and not errors and len(rows) == 1
    run_id = run_board.run_id
    filter_run(run_id)
    [item] = pending_batch(run_id)["items"]
    assert item["location"] == "Madrid" and "plan supplier deliveries" in item["body_excerpt"]
    assert finalize(run_id)["roles"] == 1


@pytest.mark.parametrize("extra", [
    {"description": "Applications are closed."}, {"description": "Applicants must live in Australia."},
    {"hiringOrganization": {"@type": "Organization", "name": "Other Company"}},
    {"url": ASHBY.replace(ID, NEXT)}, {"identifier": NEXT},
])
def test_an_empty_page_with_conflicting_or_unread_structured_evidence_cannot_be_filled(run_board, extra):
    details = {"@context": "https://schema.org", "@type": "JobPosting", "title": TITLE, **extra}
    html = f'<title>{TITLE}</title><script type="application/ld+json">{json.dumps(details)}</script>'
    _, _, rows, errors = run_board([_candidate(_ashby())], handler=lambda r: httpx.Response(200, text=html))
    assert errors or LIMIT not in rows[0]["job"]["body_text"]


def test_empty_ashby_page_can_include_unrelated_organization_microdata(run_board):
    candidate = _candidate(_ashby())
    html = (f'<title>{TITLE}</title><div itemscope itemtype="https://schema.org/Organization"></div>'
            '<script src="/app.js"></script>')
    _, requests, rows, errors = run_board([candidate], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [ASHBY] and not errors
    assert rows[0]["job"]["body_text"].endswith(LIMIT)


def test_ashby_recovers_a_matching_shell_without_losing_microdata_applicant_limits(run_board):
    candidate = _candidate(_ashby(isRemote=True, workplaceType="Remote"))
    html = (f'<title>{TITLE}</title><div itemscope itemtype="https://schema.org/JobPosting">'
            f'<meta itemprop="title" content="{TITLE}"><link itemprop="url" href="{ASHBY}">'
            '<span itemscope itemprop="applicantLocationRequirements" itemtype="https://schema.org/Country">'
            '<meta itemprop="name" content="Australia"></span></div>')
    _, requests, rows, errors = run_board([candidate], handler=lambda r: httpx.Response(200, text=html))
    assert requests == [ASHBY] and not errors
    assert rows[0]["job"]["applicant_locations"] == "Australia" and rows[0]["job"]["body_text"].endswith(LIMIT)
