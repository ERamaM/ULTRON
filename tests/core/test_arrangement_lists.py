"""A sentence listing every work arrangement, fully remote included, is not the job's work mode."""

from __future__ import annotations

import re

import pytest

from ultron.core.rules.hard_filters import is_full_remote_only, lists_every_arrangement


# Live (campaign E14): "Remote - US" data roles at Samsara, SentiLink and Upstart were discarded as hybrid.
@pytest.mark.parametrize("body", [
    "Our goal is that everyone contributes, whether they are working on-site, in a hybrid model, or fully remotely.",
    "We offer generous benefits and support a range of working arrangements, from fully remote to in-office.",
    "Onsite perks, including catered lunches when working from one of our offices.",
])
def test_arrangement_lists_and_onsite_perks_are_not_the_work_mode(body):
    assert is_full_remote_only("Remote - US", body)


@pytest.mark.parametrize(("text", "term", "expected"), [
    ("you may work on-site, hybrid or fully remote", "on-site", True),
    ("this role is on-site, not fully remote", "on-site", False),  # negated
    ("this role is on-site. other teams are fully remote", "on-site", False),  # another sentence
    # Codex review of #171: a contrast keeps the job's own on-site requirement.
    ("you must work on-site every monday, although other teams are fully remote", "on-site", False),
    ("we work on-site and fully remote teams join quarterly", "on-site", False),  # no alternative
])
def test_lists_every_arrangement(text, term, expected):
    match = re.search(re.escape(term), text)
    assert match is not None and lists_every_arrangement(text, match) is expected


def test_on_site_days_stay_on_site():
    assert not is_full_remote_only("Remote", "You will work on-site three days a week.")


def test_a_contrasted_on_site_day_stays_on_site():
    assert not is_full_remote_only("Remote", "You must work on-site every Monday, although other teams are fully remote.")
