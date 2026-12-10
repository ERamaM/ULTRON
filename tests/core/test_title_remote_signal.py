"""A title that sets "Remote" apart is a remote signal (session ab-bk1: Clara's "(Remote, LATAM)" roles)."""

from __future__ import annotations

import pytest

from ultron.core.rules.hard_filters import is_full_remote_only
from ultron.core.rules.hard_filters_signals import title_states_remote

CITY_LIST = "Bogota D.C. / DC / Colombia; Mexico City / CDMX / Mexico; Sao Paulo / SP / Brazil"
BODY = "Lead backend initiatives, design microservices and own their performance. Applications open."


@pytest.mark.parametrize("title", [
    "Senior Backend Engineer — Risk (Remote, LATAM)",
    "Senior Engineer - Remote",
    "Remote - Senior Engineer",
    "Engineer (100% Remote)",
    "Engineer, Remote",
])
def test_titles_that_set_remote_apart_state_remote_work(title):
    assert title_states_remote(title)
    assert is_full_remote_only(CITY_LIST, BODY, title)
    assert not is_full_remote_only(CITY_LIST, BODY)


@pytest.mark.parametrize("title", [
    "Remote Sensing Engineer",
    "Remote Patient Monitoring Nurse",
    "Senior Engineer (Hybrid/Remote)",
    "Remote-friendly Engineer",
    "Senior Backend Engineer",
])
def test_titles_naming_a_field_or_hybrid_work_are_no_remote_signal(title):
    assert not title_states_remote(title)
    assert not is_full_remote_only(CITY_LIST, BODY, title)


def test_a_hybrid_body_or_remote_field_still_overrides_a_remote_title():
    title = "Senior Backend Engineer (Remote, LATAM)"
    assert not is_full_remote_only(CITY_LIST, BODY + " This is a hybrid role with three office days a week.", title)
    assert not is_full_remote_only("Hybrid", BODY, title)
