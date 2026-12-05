""""Global", "international" and "worldwide" in a body open a posting only in a sentence about where people work."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import other_country_restriction

COLOMBIA = {"location_scope": {"preferred": ["Colombia", "Bogota", "Remote LATAM"]}}


# Live (campaign E10): single-country remote rows (Twilio "Remote - US", Welo Global "Mexico") kept their country
# open because the company blurb said "global inclusion", "global B2C customers" or "international paid marketing".
@pytest.mark.parametrize(("location", "body", "expected"), [
    ("Remote - US", "Our strong culture of connection and global inclusion means you belong.", "united states"),
    ("Mexico", "Welo Global is a leader in multilingual services. Own the international paid marketing budget.",
     "mexico"),
    ("Remote - US", "This role is remote worldwide.", None),
    ("Remote - US", "We are hiring international candidates for this role.", None),
    ("Remote - US", "We accept international applications.", None),
    ("Remote - US", "This position is available worldwide.", None),  # Codex review
])
def test_scope_words_need_a_work_place_context(location, body, expected):
    assert other_country_restriction(location, "", COLOMBIA, body, remote_job=True) == expected
