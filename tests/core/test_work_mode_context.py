"""Work-mode evidence read in context: remote wording, Office products, technical "hybrid" and negated attendance."""

from __future__ import annotations

import pytest

from ultron.core.models import ExtractedJob
from ultron.core.rules import hard_filters as h


def _job(remote_text: str, body: str) -> ExtractedJob:
    return ExtractedJob(
        apply_url="https://boards.greenhouse.io/acme/jobs/1", domain="boards.greenhouse.io", title="Analyst",
        company="Acme", location="", remote_text=remote_text, body_text=body, apply_available=True,
        is_open_hint=True,
    )


def _hard_filter(remote_text: str, body: str) -> tuple[bool, str | None]:
    return h.apply_hard_filters(_job(remote_text, body), ["boards.greenhouse.io"], geo="other")


@pytest.mark.parametrize("body", [
    "Work remotely from anywhere in Europe.",
    "This position is 100% remotely based in Spain.",
    "The team works remotely; we meet twice a year.",
    "You will be working 100% remotely.",
    "You will be based remotely.",
    "Remotely",
    "Fully remotely",
    "This role will be performed remotely.",
    "Working remotely, you will maintain control systems.",
])
def test_remotely_is_remote_evidence(body):
    assert h.is_full_remote_only("", body)
    assert _hard_filter("", body) == (True, None)


@pytest.mark.parametrize("body", [
    "You will develop remotely operated vehicles and autonomous navigation systems.",
    "You will remotely monitor patient care.",
    "Maintain instruments that are located remotely.",
    "Install upgrades remotely and manage devices.",
    "Write software for remotely controlled equipment.",
])
def test_technical_adverbs_do_not_establish_a_work_mode(body):
    assert not h.has_work_mode_evidence("", body)
    assert not h.is_full_remote_only("", body)
    assert _hard_filter("", body) == (True, None)
    assert h.is_full_remote_only("", body + " You will work remotely.")


@pytest.mark.parametrize("body", [
    "Our office has an onsite gym.",
    "We use hybrid search with embeddings.",
    "Design hybrid cloud infrastructure.",
    "Join us.",
])
def test_no_work_mode_evidence_passes_to_the_agent(body):
    assert _hard_filter("", body) == (True, None)


@pytest.mark.parametrize("body", [
    "Hybrid role: three days per week in our office.",
    "This is an on-site position in our Madrid office.",
    "We are not remote: you will work onsite.",
])
def test_real_work_mode_conflicts_still_reject(body):
    assert _hard_filter("", body) == (False, "hybrid_or_not_explicit_remote")


@pytest.mark.parametrize("body", [
    "Fully remote team. Requirements: proficiency in Office applications (Word, Excel).",
    "Fully remote team. Advanced skills in Office suites.",
    "Fully remote team. Strong skills in Office (Excel, Word).",
    "Fully remote team. Proficient in MS Office.",
    "Fully remote team. Experience in Microsoft Office tools.",
])
def test_office_products_are_no_onsite_duty(body):
    assert h.is_full_remote_only("Remote", body)
    assert _hard_filter("Remote", body) == (True, None)


def test_in_office_work_still_counts_as_onsite():
    assert not h.is_full_remote_only("", "Remote onboarding, then you work in office every day.")


@pytest.mark.parametrize("body", [
    "Remote role. Experience with hybrid cloud environments and Office 365 administration.",
    "Remote role. You will report to the Chief Information Security Officer and secure our hybrid cloud.",
    "Remote role. You will design hybrid search for our office productivity suite.",
])
def test_office_words_do_not_make_technical_hybrid_a_work_mode(body):
    assert h.is_full_remote_only("Remote", body)


def test_hybrid_office_work_mode_still_conflicts():
    assert not h.is_full_remote_only("", "Remote-eligible? No: this is a hybrid role with office days.")
    assert not h.is_full_remote_only("Remote", "We work hybrid, from the office on Tuesdays.")


@pytest.mark.parametrize("body", [
    "This is a fully remote role. Office attendance is not required.",
    "Fully remote position. Office attendance is optional.",
    "Office attendance is not required, but training is provided.",
    "Office attendance not required for this role.",
    "Office attendance is optional every day.",
    "Office attendance is never required, even for training.",
    "Fully remote. There are no office days.",
    "Remote. We do not require office presence.",
    "Remote role. You will never be required to work on-site.",
    "This is a fully remote, part-time role: 3 days per week.",
])
def test_negated_office_attendance_is_no_conflict(body):
    assert h.is_full_remote_only("Remote", body)


@pytest.mark.parametrize("body", [
    "Remote-friendly culture, but office attendance is required twice a month.",
    "Remote. You will work 3 days per week in the office.",
    "Remote setup, office presence expected on Mondays.",
    "Office attendance is not required every day, but is expected twice a week.",
    "Office attendance not required daily, but expected on Mondays.",
    "Office attendance isn't mandatory, but is still expected weekly.",
    "Office presence is optional except during onboarding.",
    "We do not require office attendance every day, only on Fridays.",
])
def test_required_office_attendance_still_conflicts(body):
    assert not h.is_full_remote_only("Remote", body)
    assert _hard_filter("Remote", body) == (False, "hybrid_or_not_explicit_remote")


@pytest.mark.parametrize("label", [
    "Remote or Hybrid", "Remote or On-site", "Remote or Onsite (London)", "Hybrid or Remote",
    "Remote, Hybrid, or On-site", "Hybrid, On-site, or Fully Remote",
])
def test_remote_offered_as_an_alternative_in_the_label_is_no_conflict(label):
    assert not h.remote_label_conflict(label, "Join us.")
    assert h.pre_filter_candidate(_job(label, "Join us."), ["boards.greenhouse.io"], ["analyst"]) == (True, None)


@pytest.mark.parametrize("label", [
    "Hybrid", "On-site", "Hybrid (remote 2 days)", "Not remote, on-site",
    "Hybrid (remote on Mondays or Fridays)", "Hybrid (Mondays or remote on Fridays)",
])
def test_labels_without_a_remote_alternative_still_conflict(label):
    assert h.remote_label_conflict(label, "Join us.")


@pytest.mark.parametrize("body", [
    "This role is not remote.",
    "There is no remote option.",
    "This role is not fully remote.",
    "Successful candidates cannot work remotely.",
    "Employees may not work remotely.",
    "Remote work is unavailable.",
    "Remote work is not permitted outside Spain. This role is not remote.",
    "Remote-eligible? No. Build a hybrid cloud platform.",
])
@pytest.mark.parametrize("label", ["", "Remote", "Fully Remote"])
def test_explicit_denial_cannot_be_read_as_unknown_or_remote(label, body):
    assert not h.is_full_remote_only(label, body)
    assert _hard_filter(label, body) == (False, "hybrid_or_not_explicit_remote")
    assert h.pre_filter_candidate(_job(label, body), ["boards.greenhouse.io"], ["analyst"], geo="other") == (
        False, "hybrid_or_not_explicit_remote",
    )


@pytest.mark.parametrize("body", [
    "Fully remote, 3 days per week.",
    "Fully remote. There are no remote work restrictions.",
    "This role is fully remote within Spain. Remote work is not permitted outside Spain.",
    "Fully remote within France. Employees cannot work remotely from outside France.",
    "Work remotely from anywhere in Spain. Schedule: three days per week.",
    "Fully remote. You will work 3 days/week.",
    "This role is fully remote, 3 days per week developing our hybrid cloud platform.",
    "Fully remote. No remote access is provided to customer databases.",
    "Not remote-first as a company, but this position is fully remote.",
    "No remote work experience required. This position is fully remote.",
    "No fully remote work requirement; you can work remotely or choose an office.",
])
def test_plain_schedules_and_technical_negation_do_not_conflict(body):
    assert h.is_full_remote_only("", body)
    assert _hard_filter("", body) == (True, None)


@pytest.mark.parametrize("body", [
    "Remote. You will work 3 days per week at the office.",
    "Remote. You will work three days per week from the London office.",
    "Remote. You will work 3 days per week in-person.",
    "You will work remotely 3 days per week.",
    "Remote work is available 3 days per week.",
    "Remote work is offered for up to 3 days per week.",
    "You can work from home 3 days per week.",
])
def test_partial_remote_and_office_schedules_still_conflict(body):
    assert not h.is_full_remote_only("Remote", body)
    assert _hard_filter("Remote", body) == (False, "hybrid_or_not_explicit_remote")


@pytest.mark.parametrize("label", ["Not remote", "Remote: No", "No fully remote option"])
def test_explicit_remote_label_denial_is_a_conflict(label):
    assert h.remote_label_conflict(label)
    assert _hard_filter(label, "Join our hybrid cloud team.") == (False, "hybrid_or_not_explicit_remote")
