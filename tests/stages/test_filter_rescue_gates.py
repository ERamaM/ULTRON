"""A rescue never goes to a posting finalize would drop for its place, or to a level the profile excludes."""

from __future__ import annotations

import copy

import pytest
from stage_helpers import PROFILE

from ultron.core.models import ExtractedJob
from ultron.core.rules.seniority_levels import names_excluded_student_level
from ultron.stages import filter as filter_stage

THRESHOLD = 0


def _profile(excluded_levels: tuple[str, ...] = ("intern", "junior")) -> dict:
    profile = copy.deepcopy(PROFILE)
    profile["criteria"].setdefault("seniority", {})["excluded_terms"] = list(excluded_levels)
    return profile


def _job(n: int, **overrides) -> dict:
    job = {
        "title": "Machine Learning Engineer",
        "company": f"Acme {n}",
        "location": "Remote EU",
        "remote_text": "Remote EU",
        "body_text": "Build LLM retrieval and evaluation pipelines in production. Applications open.",
        "apply_url": f"https://boards.greenhouse.io/acme{n}/jobs/{n}",
        "domain": "boards.greenhouse.io",
        "apply_available": True,
    }
    job.update(overrides)
    return job


def _rescued(jobs: list[dict], profile: dict) -> list[str]:
    rows = [{"candidate": {}, "job": job, "identity_key": f"id:{n}"} for n, job in enumerate(jobs)]
    _kept, ambiguous, _discarded, _reasons = filter_stage.classify_postings(rows, profile, THRESHOLD)
    return [entry["identity_key"] for entry in ambiguous if "rescued_discard" in entry]


def test_internship_titles_in_other_languages_are_never_rescued():
    jobs = [_job(0),
            _job(1, title="Praktikant:in - Machine Learning (m/w/d)"),
            _job(2, title="Becario/a Machine Learning"),
            _job(3, title="Stage - Machine Learning Engineer"),
            _job(4, title="Junior Machine Learning Engineer")]
    assert _rescued(jobs, _profile()) == ["id:0"]


def test_a_profile_that_excludes_no_intern_level_still_gets_the_rescue():
    jobs = [_job(0), _job(1, title="Praktikant:in - Machine Learning (m/w/d)")]
    assert sorted(_rescued(jobs, _profile(excluded_levels=()))) == ["id:0", "id:1"]


def test_a_posting_limited_to_another_country_is_never_rescued():
    jobs = [_job(0),
            # Selangor names no country, but resolves to Malaysia: finalize would drop the agent's keep.
            _job(1, location="Selangor", remote_text="", body_text="Run SAP data migrations. Applications open."),
            _job(2, location="Quito, Ecuador", remote_text="")]
    assert _rescued(jobs, _profile()) == ["id:0"]


def test_a_country_inside_an_open_region_stays_rescuable():
    profile = _profile()
    profile["criteria"]["location_scope"]["preferred"] = ["Spain", "Europe"]
    jobs = [_job(0, location="Remote - Germany", remote_text="Remote within Germany")]
    assert filter_stage.outside_profile_scope(ExtractedJob(**jobs[0]), profile["criteria"]) is False
    assert _rescued(jobs, profile) == ["id:0"]


def test_outside_profile_scope_follows_finalize_lifts():
    criteria = _profile()["criteria"]
    abroad = ExtractedJob(**_job(0, location="Quito, Ecuador", remote_text=""))
    assert filter_stage.outside_profile_scope(abroad, criteria) is True
    many = ExtractedJob(**_job(0, location="Ecuador, Peru, Chile, Colombia, Uruguay", remote_text=""))
    assert filter_stage.outside_profile_scope(many, criteria) is False
    assert filter_stage.outside_profile_scope(abroad, None) is False


def test_names_excluded_level_reads_profile_terms_and_student_levels():
    criteria = _profile()["criteria"]
    assert filter_stage.names_excluded_level("Praktikant:in - CFO Office (m/w/d)", criteria)
    assert filter_stage.names_excluded_level("Junior Controller", criteria)
    assert not filter_stage.names_excluded_level("Internship Coordinator", criteria)
    assert not filter_stage.names_excluded_level("Senior Controller", criteria)
    assert not filter_stage.names_excluded_level("Praktikant:in", {"seniority": "senior"})
    assert not filter_stage.names_excluded_level("Praktikant:in", None)



def test_names_excluded_level_keeps_a_targeted_student_programme_role():
    # Codex review on PR #256: a direct match of "internship" bypassed the targeted-role exception.
    criteria = _profile(("internship", "junior"))["criteria"]
    roles = ("internship advisor", "internship coordinator")
    assert not filter_stage.names_excluded_level("Internship Advisor", criteria, roles)
    assert not filter_stage.names_excluded_level("Internship Coordinator", criteria, roles)
    assert filter_stage.names_excluded_level("Internship - Finance", criteria, roles)
    assert filter_stage.names_excluded_level("Junior Internship Advisor", criteria, roles)

def test_student_level_helper_respects_the_profiles_own_role():
    assert names_excluded_student_level("Stagiaire Finance", ("intern",))
    assert not names_excluded_student_level("Stage Manager", ("intern",))
    assert not names_excluded_student_level("Internship Advisor", ("intern",), ("internship advisor",))
    assert not names_excluded_student_level("Praktikant", ("junior",))


def test_a_remote_limited_to_a_region_outside_the_scope_is_never_rescued():
    # Session ab-fin7 x2: "Home Based - Americas", "Americas" and "Global - Remote North America" rows took
    # rescue slots of a Spain + Remote EU profile.
    jobs = [_job(0),
            _job(1, location="Home Based - Americas", remote_text="Home Based - Americas"),
            _job(2, location="Americas", remote_text="Americas"),
            _job(3, location="Global - Remote North America", remote_text="Global - Remote North America"),
            _job(4, location="Remote - LATAM", remote_text="Remote - LATAM"),
            _job(5, location="APAC", remote_text="Remote")]
    assert _rescued(jobs, _profile()) == ["id:0"]


def test_a_region_inside_or_open_to_the_scope_stays_rescuable():
    jobs = [_job(0, location="EMEA", remote_text="Remote"),
            _job(1, location="Worldwide", remote_text="Remote"),
            _job(2, location="Americas or Europe", remote_text="Remote"),
            _job(3, location="Americas", remote_text="Remote",
                 body_text="Build LLM pipelines. This role can be based anywhere in Europe. Applications open.")]
    assert sorted(_rescued(jobs, _profile())) == ["id:0", "id:1", "id:2", "id:3"]


def test_a_region_the_profile_accepts_stays_rescuable():
    accepts = _profile()
    accepts["criteria"]["location_scope"]["eligibility_terms"].append("americas")
    wide = _profile()
    wide["criteria"]["location_scope"]["preferred"] = ["Spain", "Worldwide"]
    latam = _profile()
    latam["criteria"]["location_scope"] = {"preferred": ["Remote LATAM", "Brazil"], "eligibility_terms": ["latam"]}
    region = [_job(0, location="Americas", remote_text="Americas")]
    assert _rescued(region, accepts) == ["id:0"]
    assert _rescued(region, wide) == ["id:0"]
    assert _rescued([_job(0, location="Remote - LATAM", remote_text="Remote - LATAM")], latam) == ["id:0"]


def test_a_region_only_european_profile_skips_a_region_outside_europe():
    profile = _profile()
    profile["criteria"]["location_scope"] = {"preferred": ["Remote EU", "Remote EMEA"], "eligibility_terms": []}
    jobs = [_job(0), _job(1, location="APAC", remote_text="Remote"), _job(2, location="Americas", remote_text="Remote")]
    assert _rescued(jobs, profile) == ["id:0"]


def _onsite_job(n: int, **overrides) -> dict:
    fields = {"title": "Senior Machine Learning Engineer", "location": "Northfield", "remote_text": "",
              "body_text": "Build LLM retrieval and evaluation pipelines in production. Join our team. Applications open."}
    return _job(n, **{**fields, **overrides})


def test_a_posting_that_never_states_remote_work_is_never_rescued_for_a_remote_only_profile():
    # Session ab-fin7 x2: Workday and Personio office roles that name no work mode took rescue slots.
    jobs = [_job(0), _onsite_job(1), _onsite_job(2, location="Madrid")]
    assert _rescued(jobs, _profile()) == ["id:0"]


def test_a_remote_policy_discard_whose_page_text_is_missing_stays_rescuable():
    # Nothing was read, so nothing says the work is done on site: the agent may still open the page.
    assert _rescued([_onsite_job(0, body_text="")], _profile()) == ["id:0"]


def test_a_remote_policy_discard_that_names_no_place_stays_rescuable():
    assert _rescued([_onsite_job(0, location="")], _profile()) == ["id:0"]


@pytest.mark.parametrize("words", ["Homeoffice möglich.", "Télétravail complet.", "Mobiles Arbeiten an allen Tagen.",
                                   "Home based role."])
def test_a_posting_that_names_working_from_home_in_another_language_stays_rescuable(words):
    job = _onsite_job(0, body_text=f"Build LLM retrieval pipelines in production. {words} Applications open.")
    assert _rescued([job], _profile()) == ["id:0"]


def test_a_remote_title_keeps_an_office_looking_posting_rescuable():
    office = _job(0, location="Madrid, Spain", remote_text="", body_text="Build LLM pipelines in production.")
    assert filter_stage.states_no_remote_work(ExtractedJob(**office)) is True
    remote_title = {**office, "title": "Senior Machine Learning Engineer (Remote)"}
    assert filter_stage.states_no_remote_work(ExtractedJob(**remote_title)) is False
