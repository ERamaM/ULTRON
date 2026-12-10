"""An early-career title drops one match band for a profile that prefers a mid or senior level (A/B session fs2)."""

from __future__ import annotations

import pytest

from ultron.core.models import ExtractedJob
from ultron.core.ranker.match_score import compute_match_score
from ultron.core.rules.seniority_levels import names_level_below_profile

MID = ("mid", "intermediate", "engineer", "developer")


@pytest.mark.parametrize(("title", "preferred", "expected"), [
    # Session fs2: "Software Engineer, New Grad - Frontend" ranked in the top 25 of a mid-level profile.
    ("Software Engineer, New Grad - Frontend", MID, True),
    ("Graduate Software Engineer", MID, True),
    ("Graduate Programme Software Engineer", MID, True),
    ("Trainee Manager", MID, True),
    ("Graduate Programme Coordinator", MID, False),
    ("Trainee Program Coordinator", MID, False),
    ("Trainee Program Coordinator / Junior Analyst", MID, True),
    ("Junior Python Developer", ("senior",), True),
    ("Junior/Mid Python Developer", MID, False),  # also names a preferred level
    ("Junior/Senior Python Developer", MID, False),  # a range that spans the profile's level
    ("Senior Software Engineer", MID, False),
    ("Software Engineer", MID, False),
    ("Junior Python Developer", ("junior", "mid"), False),  # the profile takes early-career roles too
    ("Junior Python Developer", ("engineer", "developer"), False),  # no level preferred
    ("Junior Python Developer", (), False),
])
def test_names_level_below_profile(title, preferred, expected):
    assert names_level_below_profile(title, preferred) is expected


def _score(title: str, criteria: dict):
    evaluation = {
        "is_allowed_family": True, "role_evidence": "Role in title.", "is_senior": True, "seniority_evidence": title,
        "is_full_remote": True, "remote_evidence": "Remote.", "eligibility": "confirmed",
        "eligibility_evidence": "Spain.", "open_status_ok": True, "open_status_evidence": "Open.",
        "discard_category": None,
    }
    source = ExtractedJob(apply_url="https://jobs.example.test/1", domain="jobs.example.test", title=title)
    return compute_match_score(evaluation, criteria, source=source)


@pytest.mark.parametrize("required", [False, True])
def test_an_early_career_title_drops_one_band_for_a_mid_level_profile(required):
    criteria = {"seniority": {"required": required, "preferred_terms": list(MID)},
                "location_scope": {"preferred": ["Spain"]}}
    junior = _score("Software Engineer, New Grad - Frontend", criteria)
    mid = _score("Software Engineer", criteria)
    assert mid.band == "strong"
    assert junior.band == "good"
    assert junior.value == mid.value  # the score itself is unchanged: only the band, which ranks first, drops
    assert "early-career" in junior.dimensions["seniority"].evidence


def test_an_early_career_profile_keeps_the_band_of_an_early_career_title():
    criteria = {"seniority": {"required": False, "preferred_terms": ["junior", "graduate"]},
                "location_scope": {"preferred": ["Spain"]}}
    assert _score("Graduate Software Engineer", criteria).band == "strong"
