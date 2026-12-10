from __future__ import annotations

import json

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.clients.greenhouse import fetch_greenhouse_jobs
from ultron.core.models import AtsBoardSeed, CandidateUrl
from ultron.infra.http_errors import HttpError, RequestBudgetExceeded
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.board_listing import (
    BOARD_LISTING_FIELDS,
    MAX_BOARD_TEXT_CHARS,
    board_listing_fields,
    board_listing_job,
)
from ultron.stages.discover import posting_candidate
from ultron.storage import runs

TEXT = "We are hiring a Finance Manager to own FP&A, budgeting and month-end close. Remote within Europe."
GH_URL = "https://job-boards.greenhouse.io/acme/jobs/42"


@pytest.fixture(autouse=True)
def _no_packs(tmp_path, monkeypatch):
    empty = tmp_path / "no_packs"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)


def _posting(text=TEXT, url=GH_URL, **raw):
    payload = {"absolute_url": url, "first_published": "2026-11-10T10:00:00Z", "updated_at": "2026-11-18T10:00:00Z",
               **raw}
    return AtsPosting(title="Finance Manager", apply_url="https://boards.greenhouse.io/acme/jobs/42",
                      location="Remote - Europe", posted_at="2026-11-10T10:00:00Z", raw_payload=payload,
                      description=text)


def _seed(ats="greenhouse"):
    return AtsBoardSeed(seed_id=f"{ats}:acme", company="Acme", ats=ats, board_identifier="acme",
                        profiles=[profiles.EXAMPLE_SLUG])


def _listed_candidate(**fields) -> CandidateUrl:
    candidate = posting_candidate(_seed(), _posting(**fields))
    assert candidate is not None
    return candidate


def test_a_greenhouse_hosted_listing_carries_its_capped_text_url_and_dates():
    fields = board_listing_fields("greenhouse", _posting(text="x" * (MAX_BOARD_TEXT_CHARS + 500)))
    assert set(fields) == BOARD_LISTING_FIELDS
    assert len(fields["board_text"]) == MAX_BOARD_TEXT_CHARS
    assert fields["board_posting_url"] == GH_URL
    assert fields["board_published_at"] == "2026-11-10T10:00:00Z"
    assert fields["board_updated_at"] == "2026-11-18T10:00:00Z"


def test_an_edit_date_is_never_carried_as_the_publication_date():
    fields = board_listing_fields("greenhouse", _posting(first_published=None))
    assert fields["board_published_at"] == "" and fields["board_updated_at"] == "2026-11-18T10:00:00Z"


@pytest.mark.parametrize("text", ["", "Apply now."])
def test_a_greenhouse_hosted_listing_without_a_usable_text_carries_only_its_url_and_dates(text):
    """A board too large to list with text (ab-fin5 x3: 106 Greenhouse rows): ``fetch`` reads the per-job API."""
    fields = board_listing_fields("greenhouse", _posting(text=text))
    assert fields == {"board_posting_url": GH_URL, "board_published_at": "2026-11-10T10:00:00Z",
                      "board_updated_at": "2026-11-18T10:00:00Z"}


@pytest.mark.parametrize(("vendor", "posting"), [
    ("lever", _posting()),  # only Greenhouse rows are built without a request
    ("lever", _posting(text="")),
])
def test_other_listings_carry_nothing(vendor, posting):
    assert board_listing_fields(vendor, posting) == {}


@pytest.mark.parametrize("url", [
    "https://acme.com/careers?gh_jid=42",  # a board whose postings live on the company's own site
    "http://job-boards.greenhouse.io/acme/jobs/42",
    "https://greenhouse.io.evil.example/acme/jobs/42",
])
def test_a_listing_off_greenhouse_carries_its_text_under_the_greenhouse_job_url(url):
    """Live balanced run: 48 postings of company-site Greenhouse boards went unfetched once their pages (a job URL,
    its redirect and often the per-job API each) had spent Greenhouse's cap; the listing already had their text."""
    fields = board_listing_fields("greenhouse", _posting(url=url))
    assert fields["board_text"] == TEXT
    assert fields["board_posting_url"] == "https://boards.greenhouse.io/acme/jobs/42"  # never the listed URL


def test_a_listing_with_no_greenhouse_url_carries_nothing():
    posting = _posting(url="https://acme.com/careers?gh_jid=42")
    posting.apply_url = "https://acme.com/careers?gh_jid=42"
    assert board_listing_fields("greenhouse", posting) == {}


def test_the_listed_job_has_the_fields_of_the_per_job_api_fallback():
    job = board_listing_job(_listed_candidate())
    assert job is not None
    assert (job.title, job.company, job.location, job.remote_text) == (
        "Finance Manager", "Acme", "Remote - Europe", "Remote - Europe")
    assert job.body_text == TEXT and job.apply_url == GH_URL and job.domain == "job-boards.greenhouse.io"
    assert job.posting_date == "2026-11-10T10:00:00Z" and job.posting_date_verified
    assert job.updated_at == "2026-11-18T10:00:00Z" and job.apply_available


def test_rows_without_listing_text_are_not_built():
    web = CandidateUrl(query_id="q", query="finance", source_url=GH_URL, normalized_url=GH_URL,
                       domain="job-boards.greenhouse.io", source_type="web_search", board_text=TEXT,
                       board_posting_url=GH_URL)
    assert board_listing_job(web) is None
    assert board_listing_job(_listed_candidate(text="")) is None
    assert board_listing_job(_listed_candidate().model_copy(update={"board_posting_url": ""})) is None


def _run(handler):
    profiles.install_example()
    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return runs.new_run(profiles.EXAMPLE_SLUG, "balanced")


def test_fetch_builds_a_listed_greenhouse_posting_without_any_request(capsys):
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(500)

    run_id = _run(handler)
    d = runs.run_dir(run_id)
    runs.write_jsonl(d / "candidates.jsonl", [_listed_candidate().model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    assert main(["fetch", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert requests == [] and out["fetched"] == 1 and out["requests"] == 0
    [posting] = runs.read_jsonl(d / "postings.jsonl")
    assert posting["ats_fingerprint"] is True
    assert posting["job"]["body_text"] == TEXT and posting["job"]["apply_url"] == GH_URL
    assert posting["job"]["posting_date"] == "2026-11-10T10:00:00Z"
    assert not BOARD_LISTING_FIELDS & set(posting["candidate"])  # the text is stored once, in the job


def test_fetch_reads_a_listing_without_text_from_the_job_api_in_one_request(capsys):
    """ab-fin5 x3: 49 Greenhouse postings skipped for budget; each one cost a redirect and a page, not one call."""
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        if request.url.host == "boards-api.greenhouse.io" and request.url.path == "/v1/boards/acme/jobs/42":
            return httpx.Response(200, json={
                "id": 42, "title": "Finance Manager", "company_name": "Acme", "location": {"name": "Remote - Europe"},
                "absolute_url": GH_URL, "content": f"&lt;p&gt;{TEXT}&lt;/p&gt;",
                "first_published": "2026-11-10T10:00:00Z", "updated_at": "2026-11-18T10:00:00Z"})
        return httpx.Response(500)

    run_id = _run(handler)
    d = runs.run_dir(run_id)
    runs.write_jsonl(d / "candidates.jsonl", [_listed_candidate(text="").model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    assert main(["fetch", "--run", run_id]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["fetched"] == 1 and requests == ["https://boards-api.greenhouse.io/v1/boards/acme/jobs/42"]
    [posting] = runs.read_jsonl(d / "postings.jsonl")
    assert posting["ats_fingerprint"] is True and posting["job"]["apply_available"] is True
    assert posting["job"]["body_text"] == TEXT and posting["job"]["apply_url"] == GH_URL  # escaped HTML read
    assert posting["job"]["posting_date"] == "2026-11-10T10:00:00Z"


def test_fetch_reads_the_page_of_a_listing_without_text(capsys):
    page = ("<html><head><title>Finance Manager at Acme</title></head><body><h1>Finance Manager</h1>"
            f"<p>{TEXT * 6}</p></body></html>")
    requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.host)
        return httpx.Response(200, text=page) if request.url.host == "boards.greenhouse.io" else httpx.Response(404)

    run_id = _run(handler)
    d = runs.run_dir(run_id)
    runs.write_jsonl(d / "candidates.jsonl", [_listed_candidate(text="").model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    assert main(["fetch", "--run", run_id]) == 0
    assert requests.count("boards.greenhouse.io") >= 1
    [posting] = runs.read_jsonl(d / "postings.jsonl")
    assert "month-end close" in posting["job"]["body_text"]


def test_a_listed_posting_survives_an_exhausted_greenhouse_budget(monkeypatch):
    from ultron.stages import fetch as fetch_stage

    def exhausted(candidate, *args, **kwargs):
        raise RequestBudgetExceeded("vendor", scope="vendor", vendor="greenhouse", host=candidate.domain)

    monkeypatch.setattr(fetch_stage, "fetch_posting", exhausted)
    run_id = _run(lambda request: httpx.Response(500))
    d = runs.run_dir(run_id)
    no_text = _listed_candidate(text="").model_copy(update={
        "source_url": "https://boards.greenhouse.io/acme/jobs/7", "normalized_url": "https://boards.greenhouse.io/acme/jobs/7"})
    runs.write_jsonl(d / "candidates.jsonl", [no_text.model_dump(mode="json"), _listed_candidate().model_dump(mode="json")])
    runs.mark_stage(run_id, "discover_ats")
    summary = fetch_stage.fetch(run_id)
    assert summary["fetched"] == 1
    assert [e["error"] for e in runs.read_jsonl(d / "fetch_errors.jsonl")] == ["vendor_budget_exhausted: greenhouse"]


class _Client:
    def __init__(self, responses):
        self.urls: list[str] = []
        self.responses = responses

    def request_json(self, url, timeout=None):
        self.urls.append(url)
        answer = self.responses(url)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_removed_board_is_not_listed_again_without_text():
    client = _Client(lambda url: HttpError("HTTP 404", status_code=404))
    with pytest.raises(HttpError):
        fetch_greenhouse_jobs("gone", client=client, include_content=True)
    assert all("content=true" in url for url in client.urls)


def test_a_listing_with_text_that_failed_in_transit_is_listed_without_it():
    def responses(url):
        if "content=true" in url:
            return HttpError("response body exceeds byte limit")
        return {"jobs": [{"id": 1, "title": "Finance Manager", "absolute_url": GH_URL}]}

    client = _Client(responses)
    [posting] = fetch_greenhouse_jobs("acme", client=client, include_content=True)
    assert posting.title == "Finance Manager" and posting.description == ""
    assert any("content=false" in url for url in client.urls)


def test_discover_lists_greenhouse_boards_with_text(capsys):
    content = f"<p>{TEXT}</p>"
    asked: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io" and request.url.path == "/v1/boards/acme/jobs":
            asked.append(request.url.params.get("content"))
            return httpx.Response(200, json={"jobs": [{
                "id": 42, "title": "Senior Machine Learning Engineer", "location": {"name": "Remote - Spain"},
                "absolute_url": GH_URL, "first_published": "2026-11-10T10:00:00Z", "content": content,
            }]})
        return httpx.Response(404)

    profiles.install_example()
    seeds.add_seeds([_seed()], profile_slug=profiles.EXAMPLE_SLUG)
    run_id = _run(handler)
    assert main(["discover", "ats", "--run", run_id]) == 0
    assert asked == ["true"]
    [row] = runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert row["board_text"] == TEXT and row["board_posting_url"] == GH_URL
