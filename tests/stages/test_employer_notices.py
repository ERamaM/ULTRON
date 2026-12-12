"""First-party notices are opt-in documents, never autonomous keeps."""

from __future__ import annotations

import httpx
import pytest
from employer_pages import KEEP, TITLE, posting, write_rows

from ultron import seeds
from ultron.cli import main
from ultron.cv import extract
from ultron.profiles import store as profiles
from ultron.stages import http_factory, sweep
from ultron.stages.candidates import add_candidates
from ultron.stages.evaluate import RecordError, pending_batch, record_evaluations
from ultron.stages.filter import filter_run
from ultron.stages.finalize import finalize
from ultron.storage import runs

SITE = "https://careers.timber.example"
DIRECTORY = {"url": SITE + "/careers", "company": "Timber", "employer_index": True}
LINK = {**posting("Timber", "research.PDF"), "employer_document": True}
END = "Applications close on 2095-10-25."
HOW = "Please apply using the employer's careers portal."
PROOF = {"deadline_quote": END, "application_quote": HOW}
BODY = (
    f"Timber\n{TITLE}\nRemote - Spain\n"
    "We are hiring a Senior ML Engineer to develop AI models with Python, NLP and LLM systems. "
    "This is a full-time position. Our team works fully remotely from Spain. "
    f"Own research, operations, experiments and production deployment.\n{END}\n{HOW}"
)
PDF = b"%PDF-1.6\n\xaf\x00\n%%EOF"


@pytest.fixture
def site(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    calls = []
    pages = {
        "/robots.txt": "User-agent: *\nDisallow: /jobs/restricted",
        "/careers": f'<a href="/jobs/research.PDF">{TITLE}</a>',
        "/jobs/research.PDF": PDF,
    }

    def handler(request):
        if request.url.host != "careers.timber.example":
            return httpx.Response(404)
        key = request.url.path
        calls.append(key)
        result = pages.get(key, 404)
        if isinstance(result, int):
            return httpx.Response(result)
        return httpx.Response(200, content=result)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([BODY], {"page_count": 1}))
    rid = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    add_candidates(rid, write_rows(rid, [DIRECTORY]))
    return rid, calls, pages


def _extend(rid, rows=None, **options):
    return sweep.extend_run(rid, write_rows(rid, rows or [LINK]), **options)


def _judge(rid, item, proof=PROOF, decision=None):
    if decision is None:
        decision = {**KEEP, "open_status_ok": True}
    row = {"identity_key": item["identity_key"], "evaluation": decision, "document_evidence": proof}
    if item.get("review_token"):
        row["review_token"] = item["review_token"]
    return record_evaluations(rid, write_rows(rid, [row]))


def test_directory_suggests_only_matching_same_host_pdfs_without_opening_them(site):
    rid, calls, pages = site
    pages["/careers"] += f"""
        <a href="/jobs/research.PDF">{TITLE}</a>
        <a href="/jobs/notices.pdf">Financial Controller</a>
        <a href="https://elsewhere.example/jobs/detail.pdf">{TITLE}</a>
        <a href="/jobs/detail.pdf?signature=do-not-show">{TITLE}</a>
        <a rel="nofollow" href="/jobs/ignored.pdf">{TITLE}</a>
        <a hidden href="/jobs/hidden.pdf">{TITLE}</a>
        <a href="/careers/other.pdf"><img alt="{TITLE}"/></a>"""
    result = sweep.sweep_run(rid)["stages"]["discover"]
    assert calls == ["/careers"]
    assert not result["employer_openings"] and not result["employer_leads"]
    assert result["employer_documents"] == [LINK]
    preview = _extend(rid, [LINK, LINK], preview=True)
    assert preview["duplicates"] == 1
    assert preview["selected"] == [
        {"row": 1, "host": "careers.timber.example", "recheck": False, "employer_document": True},
    ]
    assert calls == ["/careers"]


def test_only_a_deliberate_approval_with_evidence_can_keep_the_document(site):
    rid, calls, _ = site
    sweep.sweep_run(rid)
    assert _extend(rid)["new_for_review"] == 1
    assert calls == ["/careers", "/robots.txt", "/jobs/research.PDF"]
    [item] = pending_batch(rid)["items"]
    assert item["document_review"] and item["body_excerpt"] == BODY
    assert item["heuristic"]["verdict"] == "discard"
    filter_run(rid)
    assert pending_batch(rid)["items"] == [item]
    for evidence in (None, {}, {"deadline_quote": END}, {**PROOF, "application_quote": "Send your CV today"}):
        with pytest.raises(RecordError, match="document_evidence"):
            _judge(rid, item, evidence)
    assert _judge(rid, item)["pending"] == 0
    [record] = runs.read_jsonl(runs.run_dir(rid) / "evaluations.jsonl")
    assert record["document_approval"]["deadline"] == "2095-10-25"
    assert HOW not in str(record)
    assert finalize(rid)["roles"] == 1


def test_without_approval_or_with_stale_evidence_no_notice_reaches_results(site):
    rid, _, _ = site
    sweep.sweep_run(rid)
    assert _extend(rid)["fetched"] == 1
    assert pending_batch(rid)["pending"] == 1
    assert finalize(rid)["roles"] == 0


def test_documents_reuse_shared_limits_and_skip_robots_denials(site):
    rid, calls, pages = site
    sweep.sweep_run(rid)
    pages["/jobs/brief"] = PDF
    rows = [dict(LINK, url=SITE + "/jobs/" + key) for key in ("restricted.pdf", "brief")]
    out = _extend(rid, rows)
    assert (out["fetched"], out["failed"], out["requests"]) == (1, 1, 2)
    assert calls == ["/careers", "/robots.txt", "/jobs/brief"]
    assert pending_batch(rid)["items"][0]["document_review"] is True


def test_wrong_site_malformed_or_mixed_nominations_are_rejected_before_claiming(site):
    rid, calls, _ = site
    sweep.sweep_run(rid)
    bad = [dict(LINK, **overrides) for overrides in (
        {"company": "Another"}, {"title": ""}, {"employer_document": "true"}, {"review_role": True},
        {"url": LINK["url"] + "?q=private"}, {"url": LINK["url"] + "#part"}, {"posting_confirmed": True},
    )]
    assert _extend(rid, bad)["rejected"] == len(bad)
    assert calls == ["/careers"]
    assert _extend(rid)["fetched"] == 1


@pytest.mark.parametrize("body", [
    BODY.replace("Timber", "Oak"), BODY.replace("ML Engineer", "PM Analyst"),
    BODY.replace("2095-10-25", "2010-01-01"), BODY.replace(END, ""), "Too short.",
])
def test_missing_employer_role_or_live_date_never_yields_a_posting(site, monkeypatch, body):
    rid, _, _ = site
    sweep.sweep_run(rid)
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([body], {"page_count": 1}))
    assert _extend(rid)["failed"] == 1
    assert not pending_batch(rid)["pending"]


def test_document_limit_is_checked_before_network_and_does_not_consume_the_batch(site):
    rid, calls, _ = site
    sweep.sweep_run(rid)
    rows = [dict(LINK, url=SITE + f"/jobs/notice-{i}.pdf") for i in range(9)]
    with pytest.raises(ValueError, match="8"):
        _extend(rid, rows)
    assert calls == ["/careers"]
    assert main(["run", "extend", "--run", rid, "--from", str(write_rows(rid, [LINK]))]) == 0
    assert pending_batch(rid)["pending"] == 1


def test_a_subsequent_ordinary_sweep_never_resubmits_a_pdf_as_a_careers_page(site):
    rid, calls, pages = site
    initial = sweep.sweep_run(rid)
    assert sweep.sweep_run(rid)["employer_documents"] == initial["stages"]["discover"]["employer_documents"]
    assert _extend(rid)["fetched"] == 1
    assert sweep.sweep_run(rid)["ran"] == []
    [item] = pending_batch(rid)["items"]
    _judge(rid, item)
    pages["/jobs/research.PDF"] = "<html><title>New site</title></html>"
    add_candidates(rid, write_rows(rid, [{"url": SITE + "/jobs/extra"}]))
    assert "fetch" in sweep.sweep_run(rid)["ran"]
    assert calls.count("/jobs/research.PDF") == 1
    assert not pending_batch(rid)["items"]
    assert not finalize(rid)["roles"]


def test_an_explicit_discard_keeps_its_reason_without_any_proof(site):
    rid, _, _ = site
    sweep.sweep_run(rid)
    _extend(rid)
    [item] = pending_batch(rid)["items"]
    decision = {**KEEP, "keep": False, "verdict": "discard", "discard_reason": "No application details"}
    _judge(rid, item, None, decision)
    assert not finalize(rid)["roles"]
    [discard] = runs.read_jsonl(runs.run_dir(rid) / "finalize_discards.jsonl")
    assert discard["reason"] == "No application details"


def test_decisions_are_bound_to_this_run_and_the_whole_notice_even_when_quotes_are_unchanged(site):
    rid, _, _ = site
    sweep.sweep_run(rid)
    _extend(rid)
    [item] = pending_batch(rid)["items"]
    with pytest.raises(RecordError, match="review_token"):
        _judge(rid, {**item, "review_token": None})
    with pytest.raises(RecordError, match="document_evidence"):
        _judge(rid, item, decision={**KEEP, "open_status_ok": False})
    path = runs.run_dir(rid) / "ambiguous.jsonl"
    [entry] = runs.read_jsonl(path)
    entry["job"]["body_text"] += "\nOnly candidates based in another region."
    runs.write_jsonl(path, [entry])
    with pytest.raises(RecordError, match="review_token"):
        _judge(rid, item)
    [current] = pending_batch(rid)["items"]
    assert item["review_token"] != current["review_token"]
    assert _judge(rid, current, decision={**KEEP, "open_status_ok": True})["pending"] == 0


def test_a_keep_requires_explicit_confirmation_of_open_status(site):
    rid, _, _ = site
    sweep.sweep_run(rid)
    _extend(rid)
    [item] = pending_batch(rid)["items"]
    with pytest.raises(RecordError, match="document_evidence"):
        _judge(rid, item, decision=KEEP)


def test_declared_documents_are_never_accepted_as_ordinary_pages_or_directories(site):
    rid, calls, _ = site
    plain = posting("Timber", "research.PDF")
    rows = [LINK, plain, dict(plain, employer_index=True), dict(plain, posting_confirmed=True)]
    assert add_candidates(rid, write_rows(rid, rows))["rejected"] == len(rows)
    sweep.sweep_run(rid)
    assert _extend(rid, [plain])["rejected"] == 1
    assert calls == ["/careers"]
    assert _extend(rid, [LINK])["new_for_review"] == 1


def test_a_rejected_notice_cannot_hide_a_distinct_vacancy_with_the_same_title_and_place(site, monkeypatch):
    rid, _, pages = site
    pages["/jobs/other.pdf"] = pages["/jobs/copy.pdf"] = PDF
    sweep.sweep_run(rid)
    other = BODY.replace("Own research", "Own design")
    bodies = iter([BODY.replace(HOW, "This is a role outline only."), other, other])
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([next(bodies)], {"page_count": 1}))
    links = [LINK, dict(LINK, url=SITE + "/jobs/other.pdf"), dict(LINK, url=SITE + "/jobs/copy.pdf")]
    assert _extend(rid, links)["new_for_review"] == 2
    first, second = pending_batch(rid)["items"]
    _judge(rid, first, None, {**KEEP, "keep": False, "verdict": "discard"})
    _judge(rid, second)
    assert finalize(rid)["roles"] == 1


@pytest.mark.parametrize("reason", [429, 403])
def test_denial_stops_same_host_documents(site, reason):
    rid, calls, pages = site
    pages["/jobs/research.PDF"] = reason
    sweep.sweep_run(rid)
    result = _extend(rid, [LINK, dict(LINK, url=SITE + "/jobs/other.pdf")])
    assert calls == ["/careers", "/robots.txt", "/jobs/research.PDF"]
    assert result["failed"] == 2
    assert not pending_batch(rid)["items"]


@pytest.mark.parametrize("exception,reason", [
    (extract.CvDependencyMissing, "document_dependency_missing"), (extract.CvPdfTimeout, "document_unreadable"),
])
def test_unavailable_or_failed_reader_only_writes_a_short_error(site, monkeypatch, exception, reason):
    rid, _, _ = site

    def failure(data, **options):
        raise exception()

    monkeypatch.setattr(extract, "subprocess_pdf_inspector", failure)
    sweep.sweep_run(rid)
    assert _extend(rid)["failed"] == 1
    [error] = runs.read_jsonl(runs.run_dir(rid) / "fetch_errors.jsonl")
    assert error == {"url": LINK["url"], "error": reason}


@pytest.mark.parametrize("texts", [[BODY, " "], [BODY], []])
def test_a_partial_notice_never_reaches_a_reader(site, monkeypatch, texts):
    rid, _, _ = site
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: (texts, {"page_count": 2}))
    sweep.sweep_run(rid)
    assert _extend(rid)["failed"] == 1
    assert not pending_batch(rid)["pending"]


def test_only_redacted_text_is_exposed_and_no_private_pdf_cache_is_used(site, monkeypatch):
    rid, _, _ = site
    exposed = BODY + "\nReturn forms to recruitment@timber.example\n"
    monkeypatch.setattr(extract, "inspect_pdf", lambda *a, **k: pytest.fail("unexpected cache access"))
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([exposed], {"page_count": 1}))
    sweep.sweep_run(rid)
    _extend(rid)
    [item] = pending_batch(rid)["items"]
    assert "[contact]" in item["body_excerpt"]
    assert "recruitment@" not in str(runs.read_jsonl(runs.run_dir(rid) / "postings.jsonl"))


@pytest.mark.parametrize("place", ["Location: Boston, USA - 2030-10-01", "Hybrid in Madrid from 2030-10-01"])
def test_a_date_on_the_workplace_line_never_hides_a_constraint(site, monkeypatch, place):
    rid, _, _ = site
    text = BODY.replace("Remote - Spain", place)
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([text], {"page_count": 1}))
    sweep.sweep_run(rid)
    assert _extend(rid)["new_for_review"] == 0
    assert not pending_batch(rid)["items"]
    assert finalize(rid)["roles"] == 0


@pytest.mark.parametrize("heading", ["Junior\nML Engineer", "ML Engineer\nInternship"])
def test_a_short_card_title_cannot_remove_the_level_from_a_wrapped_heading(site, monkeypatch, heading):
    rid, _, _ = site
    text = BODY.replace(TITLE, heading, 1)
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([text], {"page_count": 1}))
    sweep.sweep_run(rid)
    assert _extend(rid, [dict(LINK, title="ML Engineer")])["new_for_review"] == 0
    assert not pending_batch(rid)["items"]


@pytest.mark.parametrize(("refs", "expected"), [
    (("OX-301", "OX-302", "OX-302"), 2),
    (("OX-301", "OX-301", "OX-301"), 1),
    (("OX-301", "OX-302", ""), 1),
])
def test_separate_matching_roles_only_when_every_notice_cites_its_own_application_reference(
    site, monkeypatch, refs, expected,
):
    rid, _, pages = site
    sweep.sweep_run(rid)
    docs = []
    links = []
    for index, code in enumerate(refs):
        path = f"/jobs/notice-{index}.pdf"
        links.append(dict(LINK, url=SITE + path))
        pages[path] = PDF
        how = f"Apply through our portal with reference {code}." if code else HOW
        docs.append(f"Published 2024-02-01 / {code}\n" + BODY.replace(HOW, how) + f"\nEdition {index}")
    bodies = iter(docs)
    monkeypatch.setattr(extract, "subprocess_pdf_inspector", lambda data, **kw: ([next(bodies)], {"page_count": 1}))
    assert _extend(rid, links)["new_for_review"] == 3
    for item in pending_batch(rid)["items"]:
        how = item["body_excerpt"].splitlines()[-2]
        code = how.rstrip(".").split()[-1] if how != HOW else ""
        _judge(rid, item, {**PROOF, "application_quote": how, "opening_reference": code})
    assert finalize(rid)["roles"] == expected
    assert len(runs.read_jsonl(runs.run_dir(rid) / "finalize_discards.jsonl")) == len(refs) - expected


def test_a_document_endpoint_without_a_file_suffix_uses_one_opt_in_read(site):
    rid, calls, pages = site
    path = "/hr/download/HR-12345"
    pages[path] = PDF
    pages["/careers"] = f'<a href="{path}">{TITLE}</a>'
    lead = dict(LINK, url=SITE + path)
    result = sweep.sweep_run(rid)["stages"]["discover"]
    assert calls == ["/careers"]
    assert result["employer_documents"] == [lead]
    assert _extend(rid, [lead])["new_for_review"] == 1
    assert calls.count(path) == 1
    _judge(rid, pending_batch(rid)["items"][0])
    assert finalize(rid)["roles"] == 1


@pytest.mark.parametrize("path", ["/jobs/download/a.zip", "/jobs/123.doc", "/jobs/123.xls", "/files/123"])
def test_no_document_request_for_an_unrelated_file(site, path):
    rid, calls, _ = site
    sweep.sweep_run(rid)
    assert _extend(rid, [dict(LINK, url=SITE + path)], preview=True)["rejected"] == 1
    assert calls == ["/careers"]


def test_a_company_can_offer_all_document_slots_but_no_more(site):
    rid, calls, pages = site
    pages["/careers"] = "".join(f'<a href="/jobs/opening-{i}.pdf">{TITLE}</a>' for i in range(10))
    out = sweep.sweep_run(rid)
    assert [r["url"] for r in out["employer_documents"]] == [SITE + f"/jobs/opening-{i}.pdf" for i in range(8)]
    assert calls == ["/careers"]
