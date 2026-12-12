"""Challenge pages and JS-only shells are recorded as fetch errors, not emitted as postings."""

from __future__ import annotations

import json
from urllib.parse import urlsplit

import httpx
import pytest

from ultron import seeds
from ultron.core.models import CandidateUrl
from ultron.infra.home import ultron_home
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.fetch import fetch
from ultron.storage import runs

CAPTCHA_PAGE = """<html><head><title>Attention required</title></head><body>
<h1>Please verify you are human</h1><p>Complete the CAPTCHA below to continue.</p>
<div id="challenge"></div></body></html>"""

JUST_A_MOMENT_PAGE = """<html><head><title>Just a moment...</title>
<script src="/cdn-cgi/challenge-platform/orchestrate.js"></script></head>
<body><noscript>Enable JavaScript and cookies to continue</noscript></body></html>"""

JS_SHELL_PAGE = """<html><head><title>Careers</title>
<script src="/static/js/main.4f2a.js"></script></head>
<body><div id="root"></div></body></html>"""

SHORT_REAL_POSTING = """<html><head><title>Data Engineer - Example Labs</title>
<script src="/analytics.js"></script></head><body>
<h1>Data Engineer</h1>
<p>Example Labs is hiring a Data Engineer, fully remote within Spain.</p>
<p>You will build batch pipelines with Python, SQL and Airflow.</p>
<p>Apply with your CV.</p></body></html>"""

LONG_POSTING_MENTIONING_SECURITY_CHECK = (
    "<html><head><title>Security Engineer</title></head><body><h1>Security Engineer</h1>"
    + "<p>You will run the quarterly security check of our cloud estate and harden CI pipelines.</p>" * 30
    + "</body></html>"
)


SECURITY_CHECK_CHALLENGE_PAGE = """<html><head><title>Security check</title></head><body>
<p>Security check: please enable JavaScript and cookies in your browser.</p></body></html>"""

SPLIT_CHALLENGE_PAGE = """<html><head><title>One more step</title></head><body>
<p>Verify you are <b>human</b></p></body></html>"""

# A JavaScript bot challenge served by some careers sites instead of the page (seen live in a backend run).
CLIENT_CHALLENGE_PAGE = """<html><head><title>Client Challenge</title><script src="/challenge.js"></script></head>
<body><p>JavaScript is disabled in your browser.</p><p>Please enable JavaScript to proceed.</p>
<p>A required part of this site couldn't load. This may be due to a browser extension, network issues, or
browser settings. Please check your connection, disable any ad blockers, or try using a different browser.</p>
</body></html>"""


def _short_posting(sentence: str) -> str:
    return (
        "<html><head><title>Backend Engineer - Example Labs</title></head><body><h1>Backend Engineer</h1>"
        f"<p>Example Labs is hiring a Backend Engineer, fully remote within Spain. {sentence}</p></body></html>"
    )


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _fetch_single(html: str, url: str = "https://careers.example.org/jobs/42") -> tuple[list[dict], list[dict]]:
    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=html)),
        resolver=lambda h, p: ["93.184.216.34"], sleep=lambda s: None, min_interval_per_host=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    d = runs.run_dir(run_id)
    runs.write_jsonl(d / "candidates.jsonl", [
        CandidateUrl(query_id="web:1", query="", source_url=url, normalized_url=url, domain=urlsplit(url).hostname,
                     source_type="web_search", source_key="web_search"),
    ])
    runs.mark_stage(run_id, "discover_ats")
    fetch(run_id)
    return runs.read_jsonl(d / "postings.jsonl"), runs.read_jsonl(d / "fetch_errors.jsonl")


@pytest.mark.parametrize(
    "html", [CAPTCHA_PAGE, JUST_A_MOMENT_PAGE, SPLIT_CHALLENGE_PAGE, SECURITY_CHECK_CHALLENGE_PAGE, CLIENT_CHALLENGE_PAGE]
)
@pytest.mark.parametrize("strict", [False, True])
def test_challenge_page_recorded_as_blocked(html, strict, monkeypatch):
    if strict:
        monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    postings, errors = _fetch_single(html)
    assert postings == []
    assert errors == [{"url": "https://careers.example.org/jobs/42", "error": "blocked", "status": 200}]
    run_folder, = (ultron_home() / "runs").iterdir()
    budget = http_factory.load_vendor_budget(runs.load_run(run_folder.name))
    assert set(budget.host_blocks) == ({"careers.example.org"} if strict else set())



def test_strict_fetch_quarantines_redirected_challenge_before_vendor_enrichment(monkeypatch):
    profiles.install_example()
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    workday = "tenant.wd1.myworkdayjobs.com"
    origin = "careers.example.org"
    sibling = "careers.example.net"
    first_url = f"https://{origin}/jobs/42"
    later_url = f"https://{workday}/External/job/Spain/ML_R-2"
    sibling_url = f"https://{sibling}/jobs/1"
    hits = []

    def handler(request):
        hits.append((request.url.host, request.url.path))
        if request.url.host == origin:
            return httpx.Response(302, headers={"location": f"https://{workday}/External/job/Spain/ML_R-1"})
        if request.url.host == workday:
            return httpx.Response(200, text=CAPTCHA_PAGE)
        return httpx.Response(200, text=SHORT_REAL_POSTING)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0, min_interval_per_vendor=0.0,
    )
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    folder = runs.run_dir(run_id)
    runs.mark_stage(run_id, "discover_ats")
    http_factory.load_vendor_budget(runs.load_run(run_id)).record("workday", 403)

    def record_candidates(*urls):
        runs.write_jsonl(folder / "candidates.jsonl", [
            CandidateUrl(query_id=f"web:{i}", query="", source_url=url, normalized_url=url,
                         domain=urlsplit(url).hostname, source_type="web_search", source_key="web_search")
            for i, url in enumerate(urls)
        ])

    record_candidates(first_url)
    fetch(run_id)
    assert hits == [(origin, "/jobs/42"), (workday, "/External/job/Spain/ML_R-1")]
    error = runs.read_jsonl(folder / "fetch_errors.jsonl")[0]
    assert error["error"] == "blocked" and error["status"] == 200
    budget = http_factory.load_vendor_budget(runs.load_run(run_id))
    assert set(budget.host_blocks) == {workday}
    assert budget.host_blocks[workday]["status"] == 200
    assert budget.strikes("workday") == 1

    monkeypatch.delenv("ULTRON_STRICT_SOURCE_QUARANTINE")
    record_candidates(later_url, sibling_url)
    fetch(run_id)
    assert hits == [(origin, "/jobs/42"), (workday, "/External/job/Spain/ML_R-1"), (sibling, "/jobs/1")]
    assert [row["error"] for row in runs.read_jsonl(folder / "fetch_errors.jsonl")] == ["host_blocked"]
    assert len(runs.read_jsonl(folder / "postings.jsonl")) == 1


@pytest.mark.parametrize("html, posted, error", [
    (_short_posting("Our forms are protected by reCAPTCHA."), True, ""),
    (_short_posting("You will improve captchas in browser sessions."), False, "blocked"),
    (JS_SHELL_PAGE, False, "js_shell"),
])
def test_strict_fetch_distinguishes_challenge_from_job_text_or_js_shell(monkeypatch, html, posted, error):
    monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    postings, errors = _fetch_single(html)
    assert bool(postings) is posted
    assert [row["error"] for row in errors] == ([error] if error else [])
    run_folder, = (ultron_home() / "runs").iterdir()
    budget = http_factory.load_vendor_budget(runs.load_run(run_folder.name))
    assert not budget.host_blocks


def test_js_only_shell_recorded():
    postings, errors = _fetch_single(JS_SHELL_PAGE)
    assert postings == []
    assert errors == [{"url": "https://careers.example.org/jobs/42", "error": "js_shell", "status": 200}]


@pytest.mark.parametrize("html", [SHORT_REAL_POSTING, LONG_POSTING_MENTIONING_SECURITY_CHECK])
def test_real_postings_still_pass(html):
    postings, errors = _fetch_single(html)
    assert errors == [] and len(postings) == 1


@pytest.mark.parametrize("sentence", [
    "Our signup flow is captchaless.",
    "You will maintain our security checker service.",
    "Our forms are protected by reCAPTCHA.",
    "Applicants must pass a security check.",
    "You will run regular security checks.",
    "You will solve each client challenge with our browser extension team.",
])
def test_challenge_words_inside_other_words_do_not_block(sentence):
    postings, errors = _fetch_single(_short_posting(sentence))
    assert errors == [] and len(postings) == 1


# Campaign E16: with the Workday API blocked, an empty Workday posting page was shown as unsure (it was closed).
def test_bodiless_workday_page_is_a_js_shell_failure():
    url = "https://rovi.wd3.myworkdayjobs.com/es/ROVI_Careers/job/Madrid/Accountant_JR-0000001196"
    page = ("<html><head><title>Careers - rovi.wd3.myworkdayjobs.com</title></head>"
            "<body><div id='root'></div><script src='/wday/assets/app.js'></script></body></html>")
    postings, errors = _fetch_single(page, url)
    assert postings == []
    assert [error["error"] for error in errors] == ["js_shell"]


@pytest.mark.parametrize("host", [
    "jobs.smartrecruiters.com", "careers.smartrecruiters.com", "api.smartrecruiters.com",
    "www.comeet.com", "www.comeet.co", "www.careers-page.com",
])
def test_fetch_rejects_blocked_careers_sources_before_request(host):
    url = f"https://{host}/jobs/example/123"
    postings, errors = _fetch_single(SHORT_REAL_POSTING, url)
    assert postings == []
    assert errors == [{"url": url, "error": "blocked_source"}]


@pytest.mark.parametrize("strict", [False, True])
def test_long_structured_description_cannot_mask_a_challenge(strict, monkeypatch):
    if strict:
        monkeypatch.setenv("ULTRON_STRICT_SOURCE_QUARANTINE", "1")
    postings, errors = _fetch_single(_embedded_job() + CAPTCHA_PAGE)
    assert not postings and errors[0]["error"] == "blocked"


def _embedded_job(*, deadline=""):
    data = json.dumps({
        "@type": "JobPosting",
        "url": "/jobs/42",
        "title": "Field Educator",
        "hiringOrganization": {"name": "Example Learning"},
        "jobLocation": "Nairobi",
        "validThrough": deadline,
        "description": "Deliver classes and organize outreach workshops. " * 32,
    })
    return f'<script type="application/ld+json">{data}</script>'


def test_script_rendered_vacancy_with_its_own_substantive_description_is_fetchable():
    postings, errors = _fetch_single(_embedded_job())
    assert not errors
    assert len(postings) == 1
    assert "outreach workshops" in postings[0]["job"]["body_text"]
    assert postings[0]["job"]["apply_available"] is False


def test_a_known_expiry_takes_priority_over_a_script_shell():
    html = _embedded_job(deadline="2001-01-01")
    postings, errors = _fetch_single(html)
    assert not postings and errors[0]["error"] == "expired_or_closed"


def test_an_expired_posting_is_not_a_way_to_hide_a_challenge():
    postings, errors = _fetch_single(_embedded_job(deadline="2001-01-01") + CAPTCHA_PAGE)
    assert not postings and errors[0]["error"] == "blocked"
