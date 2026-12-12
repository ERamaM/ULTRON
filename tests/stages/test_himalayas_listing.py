"""A Himalayas role-search posting whose only link is its Himalayas page becomes a posting built from the API.

A/B session ab-fin2: every ``applicationLink`` the Himalayas search API returned was the job's Himalayas page, so
Veta Virtual's "Senior Financial Analyst" (open to Spain) only ever became a company hint and was never found. The
page itself is behind a browser challenge, so the posting is built from the API answer, with no page request.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import yaml

from ultron import seeds
from ultron.core.models import CandidateUrl
from ultron.profiles import store as profiles
from ultron.stages import feed_listing, http_factory
from ultron.stages.feeds import discover_feeds
from ultron.stages.fetch import fetch
from ultron.stages.filter import allows_outside_allowlist, classify_postings
from ultron.storage import runs

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
VETA = json.loads((FIXTURES / "feeds" / "himalayas_search_veta.json").read_text(encoding="utf-8"))
VETA_JOB = VETA["jobs"][0]
APPLICATION_LINK = VETA_JOB["applicationLink"]  # its Himalayas page, with Himalayas' own tracking parameter
LISTING = VETA_JOB["guid"]
SLUG = "finance-fpna-remote-eu"


@pytest.fixture(autouse=True)
def _no_feeds(tmp_path, monkeypatch):
    # The archived example has a real deadline. These tests exercise an active vacancy.
    future = int((datetime.now(UTC) + timedelta(days=30)).timestamp())
    monkeypatch.setitem(VETA_JOB, "expiryDate", future)
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    monkeypatch.setattr("ultron.stages.feeds.load_sources", list)  # only the role-search APIs answer


def _run(handler) -> str:
    profile = yaml.safe_load((FIXTURES / "profiles" / f"{SLUG}.yaml").read_text(encoding="utf-8"))
    profiles.save_profile(profile, force=True)
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return runs.new_run(SLUG, "deep")


def _himalayas_answers(payload, asked: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(str(request.url))
        if request.url.host == "himalayas.app" and request.url.path == "/jobs/api/search":
            return httpx.Response(200, json=payload)
        if request.url.host == "himalayas.app":
            return httpx.Response(403, text="Just a moment...")  # the job pages are behind a browser challenge
        return httpx.Response(200, json={"jobs": []})
    return handler


def test_a_fitting_himalayas_listing_becomes_a_candidate_carrying_its_application_link():
    run_id = _run(_himalayas_answers(VETA, []))
    out = discover_feeds(run_id)
    candidates = [row for row in runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
                  if row["source_type"] == "feed:role_himalayas"]
    assert out["candidates"] == len(candidates) == 1
    [candidate] = candidates
    assert candidate["ats_title"] == "Senior Financial Analyst" and candidate["ats_company"] == "Veta Virtual"
    assert candidate["listing_url"] == LISTING and candidate["source_label"] == "Himalayas"
    assert candidate["application_url"] == APPLICATION_LINK  # unchanged, as Himalayas' terms ask
    assert "Spain" in candidate["ats_location"]
    assert "financial" in candidate["board_text"].lower() and "<p>" not in candidate["board_text"]


def test_the_listing_posting_is_built_without_any_request_and_passes_the_filter():
    asked: list[str] = []
    run_id = _run(_himalayas_answers(VETA, asked))
    discover_feeds(run_id)
    runs.mark_stage(run_id, "discover_ats")
    asked.clear()
    summary = fetch(run_id)
    assert asked == [] and summary["fetched"] == 1
    [posting] = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")
    job = posting["job"]
    assert job["title"] == "Senior Financial Analyst" and job["company"] == "Veta Virtual"
    assert job["domain"] == "himalayas.app" and job["apply_available"] is True
    assert job["posting_date"] == "2026-11-30"
    assert allows_outside_allowlist(posting)
    profile = runs.load_run(run_id)["profile_snapshot"]
    kept, ambiguous, discarded, _reasons = classify_postings([posting], profile, 0.5)
    assert discarded == [] and len(kept) + len(ambiguous) == 1


def test_a_listing_with_only_a_teaser_stays_a_company_hint():
    teaser = {"jobs": [{**VETA_JOB, "description": ""}]}  # the excerpt is one line: not a posting body
    run_id = _run(_himalayas_answers(teaser, []))
    out = discover_feeds(run_id)
    assert out["candidates"] == 0 and out["company_hints"] == 1


def test_an_unfitting_himalayas_listing_is_not_a_candidate():
    sales = {"jobs": [{**VETA_JOB, "title": "Account Executive", "guid": LISTING + "-ae",
                       "applicationLink": APPLICATION_LINK.replace("senior-financial-analyst", "ae")}]}
    run_id = _run(_himalayas_answers(sales, []))
    assert discover_feeds(run_id)["candidates"] == 0


def test_only_a_feed_listing_skips_the_allowlist_never_a_web_find_on_the_same_page():
    job = {"apply_url": LISTING, "domain": "himalayas.app"}
    listed = CandidateUrl(query_id="feed:role_himalayas", query="", source_url=APPLICATION_LINK,
                          normalized_url=LISTING, domain="himalayas.app", source_type="feed:role_himalayas",
                          listing_url=LISTING)
    web = listed.model_copy(update={"source_type": "web_search", "query_id": "web:001"})
    assert allows_outside_allowlist({"candidate": listed.model_dump(), "job": job})
    assert not allows_outside_allowlist({"candidate": web.model_dump(), "job": job})
    elsewhere = {"apply_url": "https://evil.example/jobs/1", "domain": "evil.example"}
    assert not allows_outside_allowlist({"candidate": listed.model_dump(), "job": elsewhere})


def test_a_feed_listing_job_needs_its_text_and_a_himalayas_page():
    base = CandidateUrl(query_id="feed:role_himalayas", query="", source_url=APPLICATION_LINK,
                        normalized_url=LISTING, domain="himalayas.app", source_type="feed:role_himalayas",
                        ats_title="Senior Financial Analyst", ats_company="Veta Virtual", listing_url=LISTING,
                        board_text="Own the monthly forecast and variance analysis. " * 3, board_posting_url=LISTING)
    assert feed_listing.feed_listing_job(base) is not None
    assert feed_listing.feed_listing_job(base.model_copy(update={"board_text": "Apply now."})) is None
    assert feed_listing.feed_listing_job(base.model_copy(update={"board_posting_url": "https://evil.example/1"})) is None
    assert feed_listing.feed_listing_job(base.model_copy(update={"source_type": "web_search"})) is None


def test_a_kept_listing_reaches_the_shortlist_with_himalayas_credit_and_its_application_link(capsys, tmp_path):
    from ultron.cli import main

    run_id = _run(_himalayas_answers(VETA, []))
    discover_feeds(run_id)
    runs.mark_stage(run_id, "discover_ats")
    fetch(run_id)
    assert main(["filter", "--run", run_id]) == 0
    folder = runs.run_dir(run_id)
    [entry] = runs.read_jsonl(folder / "kept.jsonl") + runs.read_jsonl(folder / "ambiguous.jsonl")
    verdict = {"keep": True, "verdict": "keep", "is_senior": True, "is_allowed_family": True,
               "is_full_remote": True, "fit_signals": ["FP&A analysis"]}
    path = tmp_path / "ev.jsonl"
    path.write_text(json.dumps({"identity_key": entry["identity_key"], "evaluation": verdict}) + "\n", encoding="utf-8")
    assert main(["evaluate", "record", "--run", run_id, "--from", str(path)]) == 0
    capsys.readouterr()
    assert main(["finalize", "--run", run_id]) == 0
    [row] = json.loads((folder / "results.json").read_text(encoding="utf-8"))["rows"]
    assert (row["title"], row["company"], row["evaluation_verdict"]) == ("Senior Financial Analyst", "Veta Virtual", "keep")
    assert row["apply_url"] == APPLICATION_LINK  # Himalayas' application link, unchanged
    assert row["source_label"] == "Himalayas" and row["listing_url"] == LISTING
    assert row["eligibility"] == "confirmed"  # Spain is one of the countries the job is open to


def test_a_listing_with_a_long_excerpt_but_no_description_stays_a_company_hint():
    # Codex P2 (PR #244): an excerpt of at least MIN_BOARD_TEXT_CHARS is still not the API's full description.
    excerpt_only = {"jobs": [{**VETA_JOB, "description": "", "excerpt": "Senior FP&A analyst role. " * 3 + "x" * 23}]}
    assert len(excerpt_only["jobs"][0]["excerpt"]) == 101
    run_id = _run(_himalayas_answers(excerpt_only, []))
    out = discover_feeds(run_id)
    assert out["candidates"] == 0 and out["company_hints"] == 1


def test_the_listing_text_keeps_its_lines_so_a_required_language_is_caught_without_a_request():
    # Codex P2 (PR #244): the language rule reads line boundaries, which a collapsed text would lose.
    description = ("<div><p>Senior Financial Analyst at Veta Virtual, remote across Europe.</p>"
                   "<h3>Requirements</h3><ul><li>German required</li>"
                   "<li>Experience with financial planning and advanced Excel skills</li></ul></div>")
    run_id = _run(_himalayas_answers({"jobs": [{**VETA_JOB, "description": description}]}, []))
    discover_feeds(run_id)
    runs.mark_stage(run_id, "discover_ats")
    assert fetch(run_id)["fetched"] == 1
    [posting] = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")
    assert "German required\nExperience with financial planning" in posting["job"]["body_text"]
    profile = runs.load_run(run_id)["profile_snapshot"]
    profile["criteria"]["spoken_languages"] = ["en"]
    kept, ambiguous, discarded, _reasons = classify_postings([posting], profile, 0.5)
    assert kept == ambiguous == [] and len(discarded) == 1
    assert "required_language_mismatch" in json.dumps(discarded[0])


def test_inline_formatting_keeps_a_language_clause_on_one_line():
    # Codex review of #244: inline tags must not split "German required" across lines.
    from ultron.core.extractors.text import html_to_text

    text = html_to_text("<p>Requirements</p><ul><li><strong>German</strong> required</li>"
                        "<li>Advanced <em>Excel</em> skills<br>and SQL</li></ul>")
    assert text.splitlines() == ["Requirements", "German required", "Advanced Excel skills", "and SQL"]


def test_a_feed_listing_job_is_remote_because_himalayas_lists_only_remote_jobs():
    """A/B session ab-fin6: Himalayas rows whose text never says "remote" were discarded as
    ``hybrid_or_not_explicit_remote`` and came back as rescues. The listing's places stay its location."""
    from ultron.core.rules.hard_filters import is_full_remote_only

    places = "Lithuania, Spain"
    candidate = CandidateUrl(query_id="feed:role_himalayas", query="", source_url=APPLICATION_LINK,
                             normalized_url=LISTING, domain="himalayas.app", source_type="feed:role_himalayas",
                             ats_title="Senior Financial Analyst", ats_company="Veta Virtual", ats_location=places,
                             listing_url=LISTING, board_posting_url=LISTING,
                             board_text="Own the monthly forecast and variance analysis for the group. " * 3)
    job = feed_listing.feed_listing_job(candidate)
    assert job is not None and job.location == places
    assert places not in job.remote_text
    assert is_full_remote_only(job.remote_text, job.body_text)



@pytest.mark.parametrize(("description", "expected"), [
    ("Location: United States", "United States"),
    ("Job location: Canada", "Canada"),
    ("Location: Madrid, Spain", "Madrid, Spain"),
    ("Office location: Canada", "Spain"),
    ("Location: Remote", "Spain"),
    ("Location: Canada\nWork location: France", "Spain"),
])
def test_feed_uses_a_specific_work_location_in_the_posting(description, expected):
    candidate = CandidateUrl(
        query_id="feed", query="analyst", normalized_url=LISTING, source_url=LISTING, domain="himalayas.app",
        source_type="feed:role_himalayas", board_posting_url=LISTING, ats_title="Senior Financial Analyst",
        ats_company="Example", ats_location="Spain", board_text=description + "\n" + "Finance duties. " * 25,
    )
    job = feed_listing.feed_listing_job(candidate)
    assert job is not None
    assert job.location == expected
    assert job.applicant_locations == ""
    assert candidate.ats_location == "Spain"
