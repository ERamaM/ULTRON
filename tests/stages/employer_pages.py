"""Synthetic employer pages and decisions for the two Full review paths."""

from __future__ import annotations

import json

import httpx

from ultron import seeds
from ultron.profiles import store as profiles
from ultron.stages import http_factory
from ultron.stages.evaluate import record_evaluations
from ultron.storage import runs

TITLE = "Senior ML Engineer"
KEEP = {"keep": True, "verdict": "keep", "is_senior": True, "is_allowed_family": True, "is_full_remote": True}


def posting(company, path="opening"):
    return {"url": f"https://careers.{company.lower()}.example/jobs/{path}", "title": TITLE, "company": company}


def page_html(company, title=TITLE, *, place="Spain", note="", expired=False, hide=False):
    body = (f"{company} is hiring a {title} to build LLM systems with NLP and Python. "
            f"Work fully remotely from {place}. You will work with a cross-functional team "
            f"building models and testing AI software for {company}. {note} Apply now.")
    schema = {"@type": "JobPosting", "title": title, "description": body,
              "jobLocation": {"@type": "Place", "address": {"addressCountry": place}},
              "jobLocationType": "TELECOMMUTE"}
    if not hide:
        schema["hiringOrganization"] = {"@type": "Organization", "name": company}
    if expired:
        schema["validThrough"] = "2001-02-01"
    return (f'<html><head><script type="application/ld+json">{json.dumps(schema)}</script></head>'
            f"<body><h1>{title}</h1><p>Remote - {place}</p><p>{body}</p></body></html>")


def mock_pages(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    seen, changes = [], {}

    def handler(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        url = str(request.url)
        seen.append(url)
        content = changes.get(url, page_html(request.url.host.split(".")[1].capitalize()))
        if isinstance(content, int):
            return httpx.Response(content)
        return httpx.Response(200, text=content)

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return seen, changes


def write_rows(run_id, rows):
    path = runs.run_dir(run_id) / "agent_records.jsonl"
    runs.write_jsonl(path, rows)
    return path


def review(run_id, items):
    decisions = [{"identity_key": item["identity_key"], "evaluation": KEEP} for item in items]
    record_evaluations(run_id, write_rows(run_id, decisions))
    return decisions
