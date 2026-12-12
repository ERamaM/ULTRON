"""Regression tests for geography rule findings from the repository audit."""

from __future__ import annotations

import pytest

from ultron.core.decision.unit import characterize_job
from ultron.core.models import ExtractedJob
from ultron.core.rules.city_countries import structured_postal_country
from ultron.core.rules.geo_eu import has_region_red_flags
from ultron.core.rules.geography import (
    assess_geography,
    body_states_open_eligibility,
    listed_countries,
    names_home_place,
    other_country_restriction,
)
from ultron.core.rules.hard_filters import apply_hard_filters


def _job(location: str, remote_text: str, body_text: str = "Apply now.") -> ExtractedJob:
    return ExtractedJob(
        apply_url="https://boards.greenhouse.io/acme/jobs/1", domain="boards.greenhouse.io", title="Engineer",
        location=location, remote_text=remote_text, body_text=body_text,
    )


def _crit(*preferred: str) -> dict:
    return {"location_scope": {"preferred": list(preferred)}}


# --- US state codes in the EU red-flag check -------------------------------------------------------------


def test_ms_office_in_body_is_no_us_state_code():
    job = _job("Remote", "Remote", "About the role\nThis is a fully remote position. You use Excel, MS Office daily.")
    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Spain", "Remote EU"]) == (True, None)


def test_italian_province_code_is_no_us_state_code():
    job = _job("Milano, MI", "Hybrid")
    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Italy"], remote_required=False) == (True, None)


def test_italian_province_with_postal_code_is_lifted_for_an_italy_home():
    geo = assess_geography(location="Modena, MO 41121", remote_text="Hybrid", body_text="", target_regions=["Italy"],
                           home_countries=["italy"])
    assert geo.red_flags is False


def test_upper_case_irish_county_is_no_us_state_code():
    geo = assess_geography(location="MULLINGAR, CO. WESTMEATH", remote_text="", body_text="",
                           target_regions=["Ireland"], home_countries=["ireland"])
    assert geo.conflict is False


def test_us_state_code_still_flags_a_us_place():
    geo = assess_geography(location="Austin, TX", remote_text="Remote", body_text="", target_regions=["Spain"])
    assert geo.conflict is True


# --- Dutch province codes -----------------------------------------------------------------------------


@pytest.mark.parametrize("location", ["Amsterdam, NH", "Almere, FL"])
def test_dutch_province_code_is_home_for_a_netherlands_profile(location):
    assert other_country_restriction(location, "", _crit("Netherlands"), "", remote_job=False) is None


def test_florida_code_still_limits_a_spain_profile():
    assert other_country_restriction("Tampa, FL", "", _crit("Spain"), "", remote_job=False) == "united states"


# --- HSA / FSA acronyms -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("location", "preferred", "body"),
    [("Dublin", "Ireland", "Experience with HSA required."),
     ("Cork", "Ireland", "Ensure site compliance with HSA regulations."),
     ("Manchester", "United Kingdom", "Lead FSA food hygiene audits.")],
)
def test_agency_acronyms_are_no_us_payroll(location, preferred, body):
    assert other_country_restriction(location, "", _crit(preferred), body, remote_job=False) is None


@pytest.mark.parametrize("body", ["Benefits: medical, dental, HSA/FSA.", "We fund your HSA plan.",
                                  "A Health Savings Account with employer match."])
def test_hsa_benefits_still_read_as_us_payroll(body):
    assert other_country_restriction("Remote", "Remote", _crit("Spain", "Remote Europe"), body) == "united states"


@pytest.mark.parametrize("body", [
    "Benefits: medical, dental, HSA, FSA, and life insurance.",
    "Benefits include medical, dental, HSA, and FSA.",
    "Employee benefits include FSA and HSA.",
    "Our benefits include dental, vision and HSA.",
])
def test_benefits_lists_disambiguate_savings_accounts(body):
    assert other_country_restriction("Remote", "Remote", _crit("Spain", "Remote Europe"), body) == "united states"


@pytest.mark.parametrize("body", [
    "Experience with HSA and FSA regulations.",
    "Benefits include health insurance. Lead audits with HSA and FSA.",
    "Benefits: medical, dental. Experience with HSA required.",
])
def test_regulators_outside_the_benefits_list_do_not_imply_us_payroll(body):
    assert other_country_restriction("Remote", "Remote", _crit("Spain", "Remote Europe"), body) is None


# --- The pronoun "us" for a United States home ----------------------------------------------------------


def test_pronoun_us_does_not_name_a_united_states_home():
    us = _crit("United States")
    assert other_country_restriction("Remote - Canada", "Remote", us, "Great job. Join us to build the future.") == (
        "canada")
    assert body_states_open_eligibility("Candidates based in Toronto can join us.", us) is False
    assert names_home_place("Toronto", "Remote, talk to us", us) is False


def test_upper_case_us_still_names_a_united_states_home():
    assert names_home_place("Remote - US", "", _crit("United States")) is True
    assert names_home_place("Remote - US", "", _crit("US")) is True


# --- Places whose name holds a country's ----------------------------------------------------------------


@pytest.mark.parametrize(("location", "remote_job"), [("Albuquerque, New Mexico", False), ("Remote - New Mexico", True)])
def test_new_mexico_is_a_us_state_not_mexico(location, remote_job):
    assert other_country_restriction(location, "", _crit("United States"), "", remote_job=remote_job) is None
    assert other_country_restriction(location, "", _crit("Mexico"), "", remote_job=remote_job) == "united states"
    assert listed_countries(location) == frozenset({"united states"})


def test_mexico_itself_still_limits():
    assert other_country_restriction("Monterrey, Mexico", "", _crit("United States"), "", remote_job=False) == "mexico"


@pytest.mark.parametrize("location", ["Sydney, New South Wales", "Boston, New England"])
def test_foreign_places_holding_a_constituent_name_are_no_uk_home(location):
    assert names_home_place(location, "", _crit("United Kingdom")) is False


def test_new_south_wales_limits_a_uk_profile_to_australia():
    assert other_country_restriction("Sydney, New South Wales", "", _crit("United Kingdom"), "",
                                     remote_job=False) == "australia"


def test_a_profile_naming_new_south_wales_keeps_it_as_home():
    assert names_home_place("Sydney, New South Wales", "", _crit("New South Wales")) is True


def test_wales_itself_still_names_a_uk_home():
    assert names_home_place("Cardiff, Wales", "", _crit("United Kingdom")) is True


# --- A home city listed next to a foreign country ------------------------------------------------------


@pytest.mark.parametrize(("location", "preferred"), [
    ("Munich; Austria", "Germany"), ("Berlin; Vienna, Austria", "Germany"), ("Dublin; United Kingdom", "Ireland"),
])
def test_a_home_city_listed_with_a_foreign_country_is_not_limited(location, preferred):
    assert other_country_restriction(location, "", _crit(preferred), "", remote_job=False) is None


def test_a_foreign_country_alone_is_still_limited():
    assert other_country_restriction("Vienna, Austria", "", _crit("Germany"), "", remote_job=False) == "austria"


@pytest.mark.parametrize(("body", "expected"), [
    ("Notre team est en full remote.", False),
    ("Amsterdam est notre bureau principal.", False),
    ("Le poste (full time) est totalement a distance.", False),
    ("Available until 5pm EST.", True),
    ("Available until 5 pm EST.", True),
    ("Follow time zone EST.", True),
    ("Follow EST hours.", True),
])
def test_est_requires_timezone_context(body, expected):
    assert has_region_red_flags(body) is expected


def test_french_est_in_the_body_does_not_conflict_with_a_remote_job_in_paris():
    assessment = assess_geography(location="Paris", remote_text="Remote", body_text="Notre team est en full remote.",
                                  target_regions=["France", "Remote Europe"], home_countries=["france"])
    assert assessment.conflict is False


@pytest.mark.parametrize(("home", "region", "location", "remote", "keep"), [
    ("United Kingdom", "Remote Europe", "London", "Remote", True),
    ("United Kingdom", "Remote Europe", "Remote - United Kingdom", "Remote", True),
    ("United Kingdom", "Remote Europe", "Manchester, England", "Hybrid", True),
    ("United Kingdom", "Remote Europe", "London, Ontario", "Remote", False),
    ("United Kingdom", "Remote Europe", "London", "Remote US only", False),
    ("India", "Remote EMEA", "Hyderabad", "Remote", True),
    ("India", "Remote EMEA", "Remote - India", "Remote", True),
    ("India", "Remote EMEA", "Toronto, Canada", "Remote", False),
])
def test_pipeline_geography_uses_the_profiles_home(home, region, location, remote, keep):
    profile = {"criteria": {**_crit(home, region), "role_focus_terms": ["engineer"],
                            "remote_policy": {"required": "any"}}}
    result = characterize_job(_job(location, remote), profile, ["greenhouse.io"], target_regions=(home, region))
    assert result["pre_filter"]["keep"] is keep
    assert result["hard_filter"]["keep"] is keep


def test_workshop_address_does_not_limit_a_remote_role_to_the_us():
    body = "This is a fully remote role.\nThe workshop location is Lewes, DE 19958\nApply now."
    job = _job("Remote", "Remote", body)

    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Remote Europe"]) == (True, None)


@pytest.mark.parametrize("location", ["Lewes, DE 19958", "Rochester, NY - Remote", "Tampa, FL (Remote)"])
def test_structured_us_address_still_conflicts_with_a_remote_europe_scope(location):
    job = _job(location, "Remote")

    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Remote Europe"]) == (False, "non_eu_remote")


@pytest.mark.parametrize("required_location", ["Lewes, DE 19958", "Rochester, NY.", "Tampa, FL!"])
def test_an_explicit_residence_requirement_can_use_a_us_state_code(required_location):
    job = _job("Remote", "Remote", f"This is a remote role. Candidates must be based in {required_location}")

    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Remote Europe"]) == (False, "non_eu_remote")


@pytest.mark.parametrize(("body", "keep"), [
    ("This is a remote role. Candidates must be based in Canada.", False),
    ("Applicants must reside in Canada.", False),
    ("You must be based in Canada.", False),
    ("You need to reside in Canada.", False),
    ("Must be located in Canada.", False),
    ("You must be based in Canada or the UK.", True),
    ("You must support the team based in Canada.", True),
    ("Canada only.", False),
    ("Location: Rochester, NY.", False),
    ("Remote US only.", False),
    ("Fully remote: U.S. only.", False),
    ("Candidates must be based in Canada. Our head office is in the United Kingdom.", False),
    ("Candidates must be based in Canada to collaborate with our UK team.", False),
    ("Candidates must be based in Canada to collaborate with our Germany team.", False),
    ("Candidates must be based in Canada to support our team in Germany.", False),
    ("Candidates must be based in Canada to support our office in Germany.", False),
    ("Candidates must be based in Canada to support the office in Germany.", False),
    ("Applicants must reside in Canada to serve a client in the UK.", False),
    ("Candidates must be based in Canada to oversee our new warehouse in the UK.", False),
    ("To support our office in Germany, candidates must be based in Canada.", False),
    ("You must live in Canada to liaise with our suppliers in the UK.", False),
    ("Candidates must be based in Canada or the UK to support our office in Germany.", True),
    ("You must be located in our warehouse in Canada.", False),
    ("You must be located in our warehouse in the UK.", True),
    ("Candidates must be based in Canada to help customers in the UK.", False),
    ("Candidates must be based in Canada or the UK to support our team in Germany.", True),
    ("Candidates must be based in Canada or the United Kingdom.", True),
    ("Candidates must be based in Canada or the UK.", True),
    ("This role is available from Canada only.", False),
    ("Our head office is in Canada.", True),
    ("The workshop location is Lewes, DE 19958", True),
])
def test_home_city_exception_preserves_explicit_hiring_requirements(body, keep):
    profile = {"criteria": {**_crit("United Kingdom", "Remote Europe"), "role_focus_terms": ["engineer"]}}
    regions = ("United Kingdom", "Remote Europe")
    result = characterize_job(_job("London", "Remote", body), profile, ["greenhouse.io"], target_regions=regions)

    assert result["pre_filter"]["keep"] is keep
    assert result["hard_filter"]["keep"] is keep


@pytest.mark.parametrize(("text", "expected"), [
    ("Agencies: contact us only through the hiring portal.", False),
    ("Please email us only via the application form.", False),
    ("Please call us only to confirm your interview.", False),
    ("Remote US only.", True),
    ("We accept applicants from US only.", True),
    ("This is a role for U.S. only.", True),
])
def test_contact_pronouns_do_not_read_as_us_only(text, expected):
    assert has_region_red_flags(text) is expected



def test_explicit_job_location_line_can_use_a_us_state_code():
    job = _job("Remote", "Remote", "This is a remote role.\nLocation: Rochester, NY")
    assert apply_hard_filters(job, ["greenhouse.io"], target_regions=["Remote Europe"]) == (False, "non_eu_remote")


@pytest.mark.parametrize("location", [
    "Hartford, CT, US",
    "Tucson, AZ, US, 85701",
    "Aurora, CO, 80011-1001",
    "Surat, IN, 395001",
])
def test_structured_postal_location_outside_europe_is_not_lifted_by_worldwide_duties(location):
    job = _job(location, "", "Work with suppliers worldwide. Apply now.")

    assert apply_hard_filters(job, ["greenhouse.io"], remote_required=False,
                              target_regions=["Spain", "Europe"], home_countries=["spain"]) == (False, "non_eu_remote")


@pytest.mark.parametrize(("location", "remote", "body", "homes"), [
    ("Milano, MI, 20121", "", "Work with suppliers worldwide.", ["italy"]),
    ("MULLINGAR, CO. WESTMEATH", "", "Work with suppliers worldwide.", ["ireland"]),
    ("Hartford, CT, US; Dublin", "", "Work with suppliers worldwide.", ["ireland"]),
    ("Hartford, CT, US", "Remote", "This role is fully remote worldwide.", ["spain"]),
    ("Surat, IN, 395001", "", "Applicants can be based anywhere in the world.", ["spain"]),
    ("Surat, IN, 395001", "", "Apply now.", ["india"]),
])
def test_structured_postal_location_preserves_eligibility_evidence(location, remote, body, homes):
    result = assess_geography(location=location, remote_text=remote, body_text=body,
                              target_regions=["Europe", *homes], home_countries=homes)

    assert not result.conflict


@pytest.mark.parametrize("location", [
    "",
    "11, CT, US",
    "Except Hartford, CT, US",
    "Hartford, CT, US, 9999",
    "Hartford, ZQ, US",
    "Hartford, CT, us",
    "Milano, MI, 20121",
    "Hartford, CT, US; Dublin",
])
def test_structured_postal_country_requires_a_complete_single_address(location):
    assert structured_postal_country(location) is None


@pytest.mark.parametrize(("title", "location", "keep"), [
    ("Engineer (Remote)", "Surat, IN, 395001", True),
    ("Engineer", "Dublin or Surat, IN, 395001", True),
    ("Engineer", "Dublin and Surat, IN, 395001", True),
    ("Engineer", "Surat, IN, 395001", False),
])
def test_pipeline_geography_preserves_remote_titles_and_alternative_postal_locations(title, location, keep):
    profile = {"criteria": {**_crit("Ireland", "Europe"), "role_focus_terms": ["engineer"],
                            "remote_policy": {"required": "any"}}}
    job = _job(location, "").model_copy(update={"title": title})
    result = characterize_job(job, profile, ["greenhouse.io"], target_regions=("Ireland", "Europe"))

    assert result["pre_filter"]["keep"] is keep
    assert result["hard_filter"]["keep"] is keep
