"""A profile scoped to one constituent country of a state is not at home in another (A/B session rn1).

"Cardigan, Wales, United Kingdom" was a heuristic keep for a profile in England, because "united kingdom" is one of
its eligibility terms and every spelling of the United Kingdom counted as a home.
"""

from __future__ import annotations

import pytest

from ultron.core.models import ExtractedJob
from ultron.core.rules.constituent_countries import other_constituent
from ultron.core.rules.geography import other_country_restriction, restricted_countries_label
from ultron.stages import filter as filter_stage

ENGLAND = {"location_scope": {"preferred": ["London", "South East England", "England"],
                              "eligibility_terms": ["england", "united kingdom", "uk"]}}
WHOLE_UK = {"location_scope": {"preferred": ["United Kingdom"], "eligibility_terms": ["uk"]}}
ENGLAND_AND_WALES = {"location_scope": {"preferred": ["England", "Wales"]}}


@pytest.mark.parametrize(("location", "expected"), [
    ("Cardigan, Wales, United Kingdom; Pembroke, Wales, United Kingdom", "wales"),
    ("Edinburgh, Scotland, United Kingdom", "scotland"),
    ("Belfast, Northern Ireland", "northern ireland"),
    ("Cardiff, Wales; Bristol, England", None),  # one entry is in England
    ("Wells, England, United Kingdom", None),
    ("St Austell, Saint Austell, United Kingdom", None),  # names no constituent country
    ("Newport, United Kingdom, Isle of Wight", None),
    ("Prince of Wales Hospital, London", None),  # "Wales" inside a name is no place
    ("Sydney, New South Wales", "australia"),  # no Wales limit, and no England home either
])
def test_a_posting_in_another_constituent_country_is_limited(location, expected):
    assert other_country_restriction(location, "", ENGLAND, "", remote_job=False) == expected


def test_a_profile_naming_the_whole_state_or_that_country_stays_open():
    location = "Cardigan, Wales, United Kingdom"
    assert other_country_restriction(location, "", WHOLE_UK, "", remote_job=False) is None
    assert other_country_restriction(location, "", ENGLAND_AND_WALES, "", remote_job=False) is None
    assert other_country_restriction("Glasgow, Scotland", "", ENGLAND_AND_WALES, "", remote_job=False) == "scotland"


def test_an_accepted_constituent_or_a_remote_job_is_not_limited():
    accepting = {"location_scope": {"preferred": ["England"], "eligibility_terms": ["scotland"]}}
    assert other_constituent("Edinburgh, Scotland", ["England"], ["scotland"]) is None
    assert other_country_restriction("Edinburgh, Scotland", "", accepting, "", remote_job=False) is None
    # A remote job's place is where the hire lives, read with its body as before.
    assert other_country_restriction("Edinburgh, Scotland", "", ENGLAND, "", remote_job=True) is None


def test_a_work_mode_field_does_not_open_the_location():
    location = "Cardigan, Wales, United Kingdom"
    assert other_country_restriction(location, "On-site", ENGLAND, "", remote_job=False) == "wales"
    assert other_country_restriction("", "Swansea, Wales", ENGLAND, "", remote_job=False) == "wales"


def test_the_label_names_the_constituent_country():
    assert restricted_countries_label("wales", "Cardigan, Wales, United Kingdom") == "wales"


def test_the_filter_drops_such_postings_before_the_agent():
    job = ExtractedJob(title="Registered Nurse", company="Agency", location="Cardigan, Wales, United Kingdom",
                       remote_text="", body_text="Shifts across hospitals and care homes.",
                       apply_url="https://example.com/1", domain="example.com")
    assert filter_stage.outside_profile_scope(job, ENGLAND) is True
    assert filter_stage.outside_profile_scope(job, WHOLE_UK) is False


def test_a_preferred_locality_in_another_constituent_country_stays_open():
    # Codex review of #267: a profile naming Cardiff as well as England is at home in Cardiff, Wales.
    profile = {"location_scope": {"preferred": ["England", "Cardiff"]}}
    assert other_country_restriction("Cardiff, Wales, United Kingdom", "", profile, "", remote_job=False) is None
    assert other_country_restriction("Swansea, Wales, United Kingdom", "", profile, "", remote_job=False) == "wales"
