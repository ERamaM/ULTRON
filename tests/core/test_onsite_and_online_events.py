"""An event held both on-site and online is a perk, not the work mode."""

from __future__ import annotations

import pytest

from ultron.core.rules.hard_filters import is_full_remote_only


# Live (campaign E12): FYUL's "Fully Remote" Senior Product Designer was discarded as hybrid for
# "Access to mentorship, internal meetups, and hackathons, both on-site and online".
@pytest.mark.parametrize("body", [
    "Access to mentorship, internal meetups, and hackathons, both on-site and online",
    "Workshops on-site or remotely, as you prefer",
])
def test_events_on_site_and_online_are_not_the_work_mode(body):
    assert is_full_remote_only("Remote", body)


@pytest.mark.parametrize("body", [
    "You will work on-site and online with clients",  # the work itself, no event noun
    "Events are on-site. The role is on-site.",  # the work mode in another sentence
])
def test_on_site_work_is_still_on_site(body):
    assert not is_full_remote_only("Remote", body)


# Codex review (PR #170): a required event stays a requirement.
@pytest.mark.parametrize("body", ["You must attend training on-site and online.",
                                  "You will deliver workshops on-site or remotely."])
def test_a_required_event_on_site_is_still_on_site(body):
    assert not is_full_remote_only("Remote", body)
