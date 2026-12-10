"""A bare "closed"/"expired" closes a posting only when the position is what closed, not a duty near the word."""

from __future__ import annotations

import pytest

from ultron.core.rules.hard_filters import is_open_status_ok


@pytest.mark.parametrize("body", [
    "In this role you will remove expired products from the shelves.",
    "This position monitors expired certificates and renews them.",
    "The job: review closed tickets and write post-mortems.",
    "Responsibilities of the role: track deals closed by the sales team.",
    "In this role you will design closed loop control systems.",
])
def test_duties_naming_closed_or_expired_things_stay_open(body):
    assert is_open_status_ok(body, True, True) is True


@pytest.mark.parametrize("body", [
    "This position is now closed.",
    "This position is permanently closed.",
    "This posting has recently expired.",
    "Applications for this role are now closed.",
    "This job has expired.",
    "The posting expired last week.",
    "Applications closed.",
    "Job status: closed.",
    "Sorry, this is a closed position.",
    "This vacancy has been closed.",
])
def test_closed_positions_still_reject(body):
    assert is_open_status_ok(body, True, True) is False
