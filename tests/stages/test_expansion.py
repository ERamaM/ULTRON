"""Employer expansion helpers: employer-site proposals, proposal order and feed hint gating."""

from __future__ import annotations

from ultron.core.discovery.demand import RoleFamilyTitles
from ultron.stages.expansion import _ordered_proposals, demanded_feed_hints, feed_hint_window, first_party_proposals

PROFILE = {"criteria": {"vocabulary_packs": [], "role_focus_terms": ["financial controller"],
                        "role_signal_terms": ["ifrs"]}}


def _hit(url: str, company: str = "Acme", title: str = "Financial Controller", source: str = "web_search") -> dict:
    return {"source_type": source, "source_url": url, "company_hint": company, "hit_title": title}


def test_only_role_family_hits_on_the_employers_own_site_are_proposed_once_per_site():
    titles = RoleFamilyTitles.from_profile(PROFILE)
    rows = [
        _hit("https://careers.acme.com/jobs/1"),
        _hit("https://careers.acme.com/jobs/2"),  # same site: one proposal
        _hit("https://careers.acme.com/jobs/3", title="Office Manager"),
        _hit("https://jobs.othername.com/1"),  # the domain does not name the company
        _hit("http://careers.plain.com/1", company="Plain"),  # not https
        _hit("https://jobs.lever.co/acme/1"),  # an ATS posting: a demand board instead
        _hit("https://www.linkedin.com/jobs/view/1", company="Linkedin"),  # blocked source
        _hit("https://remotive.com/remote-jobs/1", company="Remotive"),  # aggregator
        _hit("https://acme.github.io/jobs/1"),  # third-party platform
        _hit("https://careers.beta.io/1", company=""),  # no company to tie the site to
        _hit("https://careers.acme.com/jobs/9", source="ats_api"),
    ]
    assert first_party_proposals(rows, titles) == [
        {"company": "Acme", "careers_url": "https://careers.acme.com/jobs/1"}]


def test_demanded_proposals_come_first_then_employer_sites_then_the_rest():
    rows = [{"company": "A", "ats": "lever", "board": "a"}, "not a row", {"company": "B", "ats": "Lever", "board": "B"},
            {"company": "C", "careers_url": "https://c.example/jobs"}]
    site = {"company": "Site", "careers_url": "https://careers.site.com/1"}
    ordered = _ordered_proposals(rows, frozenset({"lever:b"}), [site])
    assert [(row["company"], demanded) for row, demanded in ordered] == [
        ("B", True), ("Site", True), ("A", False), ("C", False)]


def test_feed_hints_keep_invalid_rows_for_the_caller_to_report():
    rows = [{"company": "Bare"}, {"company": "Fit", "title": "Financial Controller"}, ["bad"]]
    kept, skipped = demanded_feed_hints(rows, PROFILE)
    assert kept == [{"company": "Fit", "title": "Financial Controller"}, ["bad"]] and skipped == 1


def test_a_corrupt_seed_file_stores_nothing():
    from ultron import seeds
    from ultron.core.models import AtsBoardSeed
    from ultron.stages.expansion import _save

    path = seeds.auto_seeds_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("seeds: [unclosed", encoding="utf-8")
    seed = AtsBoardSeed(seed_id="lever:acme", company="Acme", ats="lever", board_identifier="acme")
    assert _save([seed], "profile", "EU") == (0, False)
    assert _save([], "profile", "EU") == (0, True)


def test_feed_hint_window_tries_role_family_titles_first_then_evidence_then_the_rest():
    rows = [{"company": "Bare"}, {"company": "Dom", "domain": "dom.example"}, ["bad"],
            {"company": "Fit1", "title": "Financial Controller"}, {"company": "Other", "title": "Sales Director"},
            {"company": "Fit2", "title": "Senior Financial Controller", "ats": "lever", "board": "fit2"}]
    kept, skipped = feed_hint_window(rows, PROFILE, 3)
    assert [r["company"] for r in kept] == ["Fit1", "Fit2", "Dom"] and skipped == 0
    kept, skipped = feed_hint_window(rows, PROFILE, None)
    assert [r["company"] if isinstance(r, dict) else r for r in kept] == ["Fit1", "Fit2", "Dom", ["bad"]]
    assert skipped == 2
    assert feed_hint_window(rows, PROFILE, 0) == ([], 0)


def test_aggregator_employers_are_recorded_once_in_first_seen_order(tmp_path):
    from ultron.stages.expansion import AGGREGATOR_EMPLOYERS_FILE, record_aggregator_employers
    from ultron.storage import runs

    assert record_aggregator_employers(tmp_path, {"Wire": "Head of FP&A", "Grüns": ""}) == 2
    assert record_aggregator_employers(tmp_path, {"wire": "Other", "Beta": "Analyst"}) == 1
    assert record_aggregator_employers(tmp_path, {}) == 0
    assert runs.read_jsonl(tmp_path / AGGREGATOR_EMPLOYERS_FILE) == [
        {"company": "Wire", "title": "Head of FP&A"}, {"company": "Grüns", "title": ""},
        {"company": "Beta", "title": "Analyst"}]


def test_aggregator_leads_skip_tried_and_known_employers_and_stay_under_the_cap(tmp_path):
    from ultron import seeds
    from ultron.core.models import AtsBoardSeed
    from ultron.stages.expansion import AGGREGATOR_LEADS_PER_RUN, aggregator_lead_rows, record_aggregator_employers

    seeds.add_seeds([AtsBoardSeed(seed_id="lever:known", company="Known", ats="lever", board_identifier="known")],
                    profile_slug="p")
    names = {"Known": "", "Tried": "", **{f"Co{i:02d}": "Analyst" for i in range(AGGREGATOR_LEADS_PER_RUN + 3)}}
    record_aggregator_employers(tmp_path, names)
    rows = aggregator_lead_rows("p", tmp_path, ["tried"])
    assert len(rows) == AGGREGATOR_LEADS_PER_RUN - 1
    assert rows[0] == {"company": "Co00", "title": "Analyst"}
    assert aggregator_lead_rows("p", tmp_path, [f"x{i}" for i in range(AGGREGATOR_LEADS_PER_RUN)]) == []
    assert aggregator_lead_rows("p", tmp_path / "missing", []) == []


def test_an_aggregator_board_listing_the_hit_is_a_hint_and_any_other_keeps_the_agent_type():
    from types import SimpleNamespace

    from ultron import seeds
    from ultron.core.models import AtsBoardSeed
    from ultron.stages.expansion import as_aggregator_lead

    seed = AtsBoardSeed(seed_id="lever:wire", company="Wire", ats="lever", board_identifier="wire",
                        source_type="agent_generated")
    proposal = seeds.Proposal(company="Wire", title="Head of FP&A")
    listed = seeds.VerifyResult(proposal, "verified", seed, 1, "", jobs=(SimpleNamespace(title="Head of FP&A"),))
    assert as_aggregator_lead(listed).source_type == seeds.FEED_HINT_SOURCE_TYPE
    other = seeds.VerifyResult(proposal, "verified", seed, 1, "", jobs=(SimpleNamespace(title="Designer"),))
    assert as_aggregator_lead(other).source_type == "agent_generated"
    assert as_aggregator_lead(seeds.VerifyResult(proposal, "unresolved", None, 0, "no_board")) is None
