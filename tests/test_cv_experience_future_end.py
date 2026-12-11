"""Regression tests: role end dates after the reference date never add future months."""

from __future__ import annotations

from datetime import date

import pytest

from ultron.cv import experience as cv_experience

AS_OF = date(2026, 12, 10)


@pytest.mark.parametrize("dates", ["Jan 2026 - Dec 2027", "01/2026 - 06/2027", "2026 - 2027"])
def test_future_end_is_capped_at_reference_month(dates: str) -> None:
    text = f"Experience\nEngineer at Acme\n{dates}\n- Built APIs\n"
    res = cv_experience.analyze_experience(text, as_of=AS_OF)
    assert res["total_months"] == 12


def test_future_end_caps_month_bounds() -> None:
    text = "Experience\nEngineer at Acme\nJan 2026 - Dec 2027\n- Built APIs\n"
    entries = cv_experience.parse_date_ranges_from_lines(text.splitlines(), as_of=AS_OF)
    assert cv_experience.experience_month_bounds(entries, as_of=AS_OF) == (12, 12)
