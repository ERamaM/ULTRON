"""Part-time home working ("work from home two days a week") is a hybrid job, not a fully remote one."""

from __future__ import annotations

import pytest

from ultron.core.rules.hard_filters import is_full_remote_only


# Live (campaign E08, unattended): Delivery Hero's Barcelona finance roles offer "the freedom to work from home two
# days a week" and were kept as fully remote for a remote-only profile.
@pytest.mark.parametrize("body", [
    "Benefits: the freedom to work from home two days a week, and work from anywhere for up to three weeks a year.",
    "You will be in the office three days a week in Barcelona; this role is remote-friendly.",
    "Remote-friendly team: two days a week in the office, the rest from home.",
    "Hybrid-flexible: WFH 2 days per week.",
])
def test_part_time_home_working_is_not_full_remote(body):
    assert not is_full_remote_only("", body)


@pytest.mark.parametrize("body", [
    "Fully remote role. Work from anywhere in the EU.",
    "This is a remote position; the team meets in person two days a year.",
    "Fully remote role. Work from home 5 days a week.",  # Codex review: a full week at home is remote
])
def test_fully_remote_postings_still_pass(body):
    assert is_full_remote_only("", body)


# Live (campaign E08): PVcase's remote FP&A roles ("unlimited remote work") were discarded as not remote because
# their perks list "frequent in-office and after-hours activities".
@pytest.mark.parametrize("body", [
    "Enjoy unlimited remote work. Frequent in-office and after-hours activities with team members.",
    "Fully remote. Regular on-site team events in Berlin.",
])
def test_office_socials_are_a_perk_not_the_work_mode(body):
    assert is_full_remote_only("Remote", body)


@pytest.mark.parametrize("body", [
    "Remote work is available. You must perform on-site activities at our Berlin facility.",  # Codex review
    "Remote work is available. You will run on-site events for our customers in Madrid.",
])
def test_on_site_duties_named_activities_or_events_still_count(body):
    assert not is_full_remote_only("", body)


def test_an_on_site_clause_before_events_still_counts():
    assert not is_full_remote_only("", "Remote-friendly culture. The position is in-office and events are optional.")
