"""An opt-in menu for role misses from already confirmed boards."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import httpx
import pytest

from ultron import seeds
from ultron.cli import main
from ultron.core.ats.clients.base import AtsPosting
from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.core.models import AtsBoardSeed, ExtractedJob
from ultron.profiles import store as profiles
from ultron.stages import http_factory, sweep, title_options
from ultron.stages.candidates import add_candidates, web_candidate
from ultron.stages.discover import posting_candidate
from ultron.stages.evaluate import pending_batch
from ultron.stages.finalize import finalize
from ultron.storage import runs

_TITLE = "Senior Prediction Architect"
_HOST = "https://job-boards.greenhouse.io"
_URL = f"{_HOST}/acme/jobs/4002"
_ML = "Senior ML Engineer"
_PLACE = "Remote Spain"


def _seed(board="acme", vendor="greenhouse"):
    return AtsBoardSeed(seed_id=f"{vendor}:{board}", company=board.title(), ats=vendor, board_identifier=board,
                        priority=100, profiles=[profiles.EXAMPLE_SLUG])


@pytest.fixture
def board(tmp_path, monkeypatch):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setattr(seeds.inventory, "packs_dir", lambda: empty)
    profiles.install_example()
    seeds.add_seeds([_seed()], profile_slug=profiles.EXAMPLE_SLUG)
    requests, pages = [], {}

    def handler(request):
        requests.append(str(request.url))
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.host == "boards-api.greenhouse.io":
            jobs = [{"id": number, "absolute_url": f"{_HOST}/acme/jobs/{number}", "title": name,
                     "location": {"name": place}}
                    for number, name, place in (
                        (4001, _ML, _PLACE),
                        (4002, _TITLE, _PLACE),
                        (4003, _TITLE, "US only"),
                        (4004, "Junior Prediction Architect", _PLACE),
                    )]
            return httpx.Response(200, json={"jobs": jobs})
        return pages.get(str(request.url), httpx.Response(410))

    http_factory.set_test_overrides(
        transport=httpx.MockTransport(handler), resolver=lambda h, p: ["93.184.216.34"],
        sleep=lambda s: None, min_interval_per_host=0.0,
    )
    return requests, pages


def _begin_board():
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    runs.write_jsonl(runs.run_dir(run_id) / "aggregator_employers.jsonl", [{"company": "Acme", "title": _ML}])
    return run_id


def _choose(run_id, *rows):
    path = runs.run_dir(run_id) / "selected.jsonl"
    runs.write_jsonl(path, list(rows))
    return path


@pytest.mark.parametrize("unconfirmed", [True, False])
def test_a_board_with_only_alternatives_still_needs_ownership(board, monkeypatch, unconfirmed):
    from ultron.stages import discover

    original = discover.sweep_boards

    def without_regular(*args, **kwargs):
        outcomes = original(*args, **kwargs)
        for outcome in outcomes.values():
            if outcome.postings:
                outcome.postings[:] = [p for p in outcome.postings if p.title != _ML]
        return outcomes

    monkeypatch.setattr(discover, "sweep_boards", without_regular)
    if unconfirmed:
        monkeypatch.setattr(discover, "is_unconfirmed_board", lambda seed, claims: True)
    run_id = _begin_board()
    result = sweep.sweep_run(run_id, suggest_titles=True)
    assert not runs.read_jsonl(runs.run_dir(run_id) / "candidates.jsonl")
    assert [entry["title"] for entry in result["title_options"]] == ([] if unconfirmed else [_TITLE])


@pytest.mark.parametrize("initial", ["", "Baker"])
@pytest.mark.parametrize("separate", [False, True])
def test_a_later_relevant_aggregator_title_supplies_demand_only(board, initial, separate):
    seen, _ = board
    run_id = runs.new_run(profiles.EXAMPLE_SLUG, "balanced")
    rows = [{"url": f"https://remotive.com/remote/jobs/{i}", "company": "Acme", "title": title}
            for i, title in enumerate((initial, _ML))]
    for batch in ([[r] for r in rows] if separate else [rows]):
        assert add_candidates(run_id, _choose(run_id, *batch))["added"] == 0
    [lead] = runs.read_jsonl(runs.run_dir(run_id) / "aggregator_employers.jsonl")
    assert lead["title"] == initial
    result = sweep.sweep_run(run_id, suggest_titles=True)
    assert [entry["title"] for entry in result["title_options"]] == [_TITLE]
    calls = [httpx.URL(url) for url in seen]
    assert all(url.path.startswith("/api/") for url in calls if url.host == "remotive.com")
    assert result["stages"]["feed_companies"].get("aggregator_leads", 0) == 0


def test_a_second_title_pass_does_not_spend_a_second_board_request(board, capsys):
    seen, _ = board
    run_id = _begin_board()
    assert main(["run", "sweep", "--run", run_id, "--title-options"]) == 0
    data = json.loads(capsys.readouterr().out)
    [option] = data["title_options"]
    assert option["title"] == _TITLE and option["location"] == _PLACE
    assert "url" not in option and "company" not in option
    assert _URL not in seen and len([u for u in seen if "/acme/jobs" in u and "/4001" not in u]) == 1
    before = list(seen)
    path = _choose(run_id, {"title_choice": option["title_choice"]})
    assert main(["run", "extend", "--run", run_id, "--from", str(path), "--preview"]) == 0
    assert json.loads(capsys.readouterr().out)["selected"] == [
        {"row": 1, "host": "job-boards.greenhouse.io", "recheck": False, "review_role": True}
    ]
    assert seen == before
    assert main(["run", "extend", "--run", run_id, "--from", str(path)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["failed"] == 1
    assert seen[len(before):].count(_URL) == 1
    assert all(httpx.URL(u).host != "boards-api.greenhouse.io" for u in seen[len(before):])


def _page(company, title):
    schema = {"@type": "JobPosting", "title": title, "hiringOrganization": {"name": company},
              "jobLocation": {"address": {"addressCountry": "Spain"}}, "jobLocationType": "TELECOMMUTE",
              "description": (f"{company} is hiring a {title} to build LLM systems with NLP and Python. "
                              "Work fully remotely from Spain. You will build models and test AI software. Apply now.")}
    html = (f'<html><head><script type="application/ld+json">{json.dumps(schema)}</script></head>'
            f'<body><h1>{title}</h1><p>{_PLACE}</p><p>{schema["description"]}</p></body></html>')
    return httpx.Response(200, text=html)


@pytest.mark.parametrize("company,title", [("Other", _TITLE), ("Acme", "Senior Prediction Artist")])
def test_board_search_hints_cannot_vouch_for_the_posting_they_nominated(board, company, title):
    _, pages = board
    run_id = _begin_board()
    [option] = sweep.sweep_run(run_id, suggest_titles=True)["title_options"]
    pages[_URL] = _page(company, title)
    summary = sweep.extend_run(run_id, _choose(run_id, {"title_choice": option["title_choice"]}))
    assert summary["new_for_review"] == 0
    assert not any(row.get("role_review") for row in runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl"))


def test_selecting_a_board_alternative_checks_the_page_without_inheriting_board_evidence(board):
    seen, pages = board
    run_id = _begin_board()
    [option] = sweep.sweep_run(run_id, suggest_titles=True)["title_options"]
    assert sweep.sweep_run(run_id, suggest_titles=True)["title_options"] == [option]
    pages[_URL] = _page("Acme", _TITLE)
    result = sweep.extend_run(run_id, _choose(run_id, {"title_choice": option["title_choice"]}))
    assert result["new_for_review"] == 1 and seen.count(_URL) == 1
    [item] = pending_batch(run_id)["items"]
    assert item["role_review"] and item["heuristic"]["verdict"] == "discard"
    row = runs.read_jsonl(runs.run_dir(run_id) / "postings.jsonl")[-1]
    assert row["candidate"]["source_type"] == "web_search"
    assert row["candidate"]["query_bucket"] == "extension"
    assert finalize(run_id)["roles"] == 0


def test_sweep_never_repeats_discovery_to_build_a_menu(board):
    seen, _ = board
    run_id = _begin_board()
    assert "title_options" not in sweep.sweep_run(run_id)
    before = list(seen)
    assert sweep.sweep_run(run_id, suggest_titles=True)["title_options"] == []
    assert seen == before


def test_a_choice_cannot_cross_runs_or_override_the_url_and_failed_input_leaves_capacity(board):
    seen, _ = board
    first = _begin_board()
    second = _begin_board()
    [a] = sweep.sweep_run(first, suggest_titles=True)["title_options"]
    [b] = sweep.sweep_run(second, suggest_titles=True)["title_options"]
    assert a["title_choice"] != b["title_choice"]
    before = list(seen)
    for row in ({"title_choice": a["title_choice"]}, {"title_choice": b["title_choice"], "url": _URL},
                {"title_choice": 1}, {"title_choice": []}):
        with pytest.raises(ValueError, match="title_choice"):
            sweep.extend_run(second, _choose(second, row))
    path = _choose(second, {"title_choice": b["title_choice"]}, {"url": _URL})
    result = sweep.extend_run(second, path, preview=True)
    assert result["duplicates"] == 1
    assert len(result["selected"]) == 1 and result["selected"][0]["review_role"]
    assert seen == before


def test_changing_a_stored_link_invalidates_the_menu(board):
    seen, _ = board
    run_id = _begin_board()
    [option] = sweep.sweep_run(run_id, suggest_titles=True)["title_options"]
    before = list(seen)
    path = runs.run_dir(run_id) / sweep.SWEEP_STATE_FILE
    state = json.loads(path.read_text(encoding="utf-8"))
    state["extension"]["options"][0]["url"] += "0"
    path.write_text(json.dumps(state), encoding="utf-8")
    with pytest.raises(ValueError, match="capacity"):
        sweep.extend_run(run_id, _choose(run_id, {"title_choice": option["title_choice"]}))
    assert seen == before


def _panel(*boards, leads=()):
    profile = {"criteria": {"role_focus_terms": ["ML Engineer"], "exclude_title_terms": ["volunteer"]}}
    return title_options.BoardOptions(profile, RoleFamilyTitles.from_profile(profile), frozenset(boards), list(leads))


def _known(company="acme", vendor="greenhouse", url="", *, unverified=False):
    posting = AtsPosting(_ML, url or f"{_HOST}/{company}/jobs/4001")
    return posting_candidate(_seed(company, vendor), posting, unverified_employer=unverified)


def test_demand_is_not_board_ownership_and_misses_must_belong_to_the_observed_board():
    acme = "greenhouse:acme"
    miss = AtsPosting(_TITLE, _URL)
    unrelated = _panel(leads=[{"company": "Acme", "title": "Baker"}])
    unrelated.collect(_seed(), [_known()], [miss])
    assert unrelated.remaining("run", []) == []
    panel = _panel(acme)
    panel.collect(_seed(), [_known(unverified=True), _known("other")], [miss])
    assert panel.remaining("run", []) == []
    panel.collect(_seed(), [_known()], [
        AtsPosting("Other job", _URL.replace("acme", "other")),
        AtsPosting("Vendor landing", f"{_HOST}/acme"),
        AtsPosting("Contact: person@example.com", _URL),
        AtsPosting("Long" * 50, _URL),
        AtsPosting(_TITLE, _URL, "Not printable\x00"),
        AtsPosting("Another job", _URL, raw_payload={"absolute_url": _URL + "0"}),
        AtsPosting("Unknown", _URL, raw_payload={"absolute_url": "https://example.com/job/1"}),
        AtsPosting("Unavailable", "http://example.org/job"),
        AtsPosting("Bad port", "https://boards.greenhouse.io:bad/acme/jobs/4001"),
        AtsPosting("Unusual port", f"{_HOST}:8100/acme/jobs/4001"),
    ])
    assert panel.remaining("run", []) == []


def test_rotate_boards_filter_known_links_and_limit_the_menu(monkeypatch):
    panel = _panel("greenhouse:acme", "greenhouse:beta")
    monkeypatch.setattr(title_options, "MAX_OPTIONS", 3)
    known = _known()
    for name in ("acme", "beta"):
        panel.collect(_seed(name), [_known(name)], [
            AtsPosting(f"Option {i}", f"{_HOST}/{name}/jobs/{4001+i}", location="City")
            for i in [0, 1, 1, 2, 3]
        ])
    panel.collect(_seed(), [known], [])
    chosen = panel.remaining("run", [known.model_dump()])
    assert [r["company"] for r in chosen] == ["Acme", "Beta", "Acme"]
    assert chosen[0]["title"] == "Option 1" and chosen[2]["title"] == "Option 2"
    assert len({r["title_choice"] for r in chosen}) == 3


def test_other_vendors_use_the_reviewed_board_and_the_same_public_posting():
    url = "https://jobs.lever.co/harbor/18029bf1-33bb-4a81-83b8-8ddf44e5da97"
    old = _known("harbor", "lever", url=url[:-1] + "1")
    panel = _panel("lever:harbor")
    panel.collect(_seed("harbor", "lever"), [old], [AtsPosting(_TITLE, url), AtsPosting(_ML, old.source_url)])
    [entry] = panel.remaining("run", [old])
    assert entry["url"] == url
    candidate = web_candidate(entry, url, set(), 1)
    job = ExtractedJob(apply_url=url, domain="jobs.lever.co", title=_TITLE, company="Harbor", apply_available=True)
    assert not title_options.confirms_role_title(candidate, job, employer=False)
    job._field_provenance = {"title": "jsonld", "company": "jsonld"}
    assert title_options.confirms_role_title(candidate, job, employer=False)
    job.apply_url = old.source_url
    assert not title_options.confirms_role_title(candidate, job, employer=False)


@pytest.mark.parametrize(("observed", "listed", "offered", "accepted"), [
    ("jobs.eu.lever.co/Harbor", "jobs.eu.lever.co/Harbor", "jobs.eu.lever.co/Harbor", True),
    ("jobs.lever.co/Harbor", "jobs.lever.co/Harbor", "jobs.lever.co/harbor", False),
    ("jobs.lever.co/harbor", "jobs.lever.co/harbor", "jobs.lever.co/harbor", False),
    ("jobs.lever.co/Harbor", "jobs.lever.co/Harbor", "jobs.eu.lever.co/Harbor", False),
    ("jobs.lever.co/Harbor", "jobs.eu.lever.co/Harbor", "jobs.lever.co/Harbor", False),
    ("jobs.eu.lever.co/Harbor", "jobs.lever.co/Harbor", "jobs.lever.co/Harbor", False),
])
def test_a_lever_alternative_keeps_the_exact_board_token_and_region(observed, listed, offered, accepted):
    job_id = "18029bf1-33bb-4a81-83b8-8ddf44e5da9"
    old = _known("Harbor", "lever", url=f"https://{observed}/{job_id}1")
    posting = AtsPosting(_TITLE, f"https://{offered}/{job_id}2", listing_board=f"https://{listed}")
    panel = _panel("lever:harbor")
    panel.collect(_seed("Harbor", "lever"), [old], [posting])
    assert bool(panel.remaining("run", [old])) is accepted


def test_a_lever_option_with_no_matching_sibling_requires_its_listing_board():
    source = "https://jobs.eu.lever.co/Harbor"
    panel = _panel("lever:harbor")
    panel.collect(_seed("Harbor", "lever"), [], [
        AtsPosting(_TITLE, f"{source}/18029bf1-33bb-4a81-83b8-8ddf44e5da91"),
        AtsPosting(_TITLE, f"{source}/18029bf1-33bb-4a81-83b8-8ddf44e5da92", listing_board=source),
    ])
    [entry] = panel.remaining("r", [])
    assert entry["url"].endswith("da92")


def test_a_recent_verified_date_can_back_an_opening_without_application_keywords():
    hit = web_candidate({"title": _TITLE, "company": "Harbor"}, _URL, set(), 1)
    job = ExtractedJob(apply_url=_URL, domain=hit.domain, title=_TITLE, company="Harbor")
    job._field_provenance = {"title": "jsonld", "company": "jsonld"}
    assert not title_options.confirms_role_title(hit, job, employer=False)
    job.posting_date_verified = True
    for date in ["invalid", "2005-04-04", "2999-01-01"]:
        job.posting_date = date
        assert not title_options.confirms_role_title(hit, job, employer=False)
    job.posting_date = datetime.now(UTC).date().isoformat()
    assert title_options.confirms_role_title(hit, job, employer=False)
    job.company = "Elsewhere"
    assert not title_options.confirms_role_title(hit, job, employer=False)


def test_same_title_in_two_eligible_locations_and_deduplication_by_ordinary_links():
    def opening(i, place, title=_TITLE):
        return AtsPosting(title, f"{_HOST}/acme/jobs/{i}", location=place)
    panel = _panel(leads=[{"company": "Acme", "title": _ML}])
    panel.collect(_seed(), [_known()], [
        opening(4400, "City A"), opening(4401, "City B"),
        opening(4402, "City C"), opening(4402, "City C", "Repeated link"),
    ])
    ordinary = _known(url=f"{_HOST}/acme/jobs/4400")
    selected = panel.remaining("r", [ordinary])
    assert [r["location"] for r in selected] == ["City B", "City C"]


def test_a_rejected_title_option_is_not_a_stored_board_approval():
    primary = _known()
    other = "https://boards.greenhouse.io/elsewhere/jobs/4002"
    assert not title_options.confirms_role_title(
        primary, ExtractedJob(apply_url=other, domain=primary.domain, title=primary.hit_title,
                              company=primary.ats_company, apply_available=True), employer=True,
    )


@pytest.mark.parametrize(("suggestion", "actual", "correct"), [
    ("株式会社未来", "株式会社未来", True),
    ("未来 Labs", "東京 Labs", False),
    ("未来 Labs", "Labs", False),
    ("Société d'Études GmbH", "Societe d'Etudes", True),
])
def test_company_match_preserves_distinct_scripts(suggestion, actual, correct):
    hit = web_candidate({"title": _TITLE, "company": suggestion}, _URL, set(), 1)
    job = ExtractedJob(apply_url=_URL, domain=hit.domain, title=_TITLE, company=actual, apply_available=True)
    job._field_provenance = {"title": "jsonld", "company": "jsonld"}
    assert title_options.confirms_role_title(hit, job, employer=False) is correct


@pytest.mark.parametrize("old_first", [False, True])
def test_known_link_does_not_hide_another_requisition_at_the_same_place(old_first):
    known = _known(url=f"{_HOST}/acme/jobs/4000")
    misses = [AtsPosting(_TITLE, known.source_url), AtsPosting(_TITLE, _URL)]
    panel = _panel("greenhouse:acme")
    panel.collect(_seed(), [_known()], misses if old_first else misses[::-1])
    assert [r["url"] for r in panel.remaining("r", [known])] == [_URL]


@pytest.mark.parametrize("ordinary_first", [True, False])
@pytest.mark.parametrize("ordinary_host", [_HOST, "https://boards.greenhouse.io"])
def test_a_duplicate_keeps_the_request_and_first_position(board, ordinary_first, ordinary_host):
    seen, pages = board
    run_id = _begin_board()
    [option] = sweep.sweep_run(run_id, suggest_titles=True)["title_options"]
    rows = [{"url": _URL.replace(_HOST, ordinary_host)}, {"title_choice": option["title_choice"]}]
    pages[_URL] = _page("Acme", _TITLE)
    path = _choose(run_id, *(rows if ordinary_first else rows[::-1]))
    preview = sweep.extend_run(run_id, path, preview=True)
    assert preview["duplicates"] == 1
    [chosen] = preview["selected"]
    assert chosen["row"] == (2 if ordinary_first else 1) and chosen["review_role"]
    assert chosen["host"] == "job-boards.greenhouse.io"
    result = sweep.extend_run(run_id, path)
    assert result["added"] == 1 and result["new_for_review"] == 1
    assert seen.count(_URL) == 1


def test_a_local_title_needs_the_same_observation_and_verified_live_vendor_fields():
    title = "Senior Projektentwickler"
    terms = ("Projektentwickler",)
    hit = web_candidate({"title": title, "company": "Acme"}, _URL, set(), 1)
    job = ExtractedJob(apply_url=_URL, domain=hit.domain, title=title, company="Acme", apply_available=True)
    job._field_provenance = {"title": "jsonld", "company": "microdata"}
    evidence = title_options.local_title_evidence
    assert evidence(hit, job, terms) == "ats"
    assert not evidence(hit, job, ())
    assert not evidence(hit, job, ("Entwickler",))
    for changes in ({"hit_title": ""}, {"hit_title": "Projektentwickler"}, {"company_hint": "Boreal"},
                    {"source_type": "ats_api"}, {"query_bucket": "extension"}, {"unverified_employer": True},
                    {"normalized_url": _URL.replace("https:", "http:")}):
        assert not evidence(hit.model_copy(update=changes), job, terms)
    for field in ("title", "company"):
        copy = job.model_copy(deep=True)
        copy._field_provenance[field] = "ats_hint"
        assert not evidence(hit, copy, terms)
    job.apply_available = False
    assert not evidence(hit, job, terms)
