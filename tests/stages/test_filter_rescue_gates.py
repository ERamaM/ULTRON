"""A rescue never goes to a posting finalize would drop for its place, or to a level the profile excludes."""

from __future__ import annotations

import copy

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
