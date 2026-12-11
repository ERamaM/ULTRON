"""Regression tests for disclosed-salary currency and ordering."""

from __future__ import annotations

import pytest

from ultron.salary.disclosure import extract_salaries_from_text
from ultron.salary.display import format_salary_disclosure


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Salary: $90,000 - $110,000 CAD per year", "CAD 90,000\u2013110,000 / year"),
        ("The base salary range is $120,000\u2013$140,000 AUD annually", "AUD 120,000\u2013140,000 / year"),
        ("Sueldo: $25,000 MXN mensuales brutos", "MXN 25,000 / month"),
        ("Salary: CAD $100,000 - $120,000 per year", "CAD 100,000\u2013120,000 / year"),
        ("Salary: $100,000 - $120,000 per year", "USD 100,000\u2013120,000 / year"),
    ],
)
def test_bare_dollar_uses_adjacent_iso_code(text: str, expected: str) -> None:
    assert format_salary_disclosure(text) == expected


def test_mxn_dollar_amount_is_not_read_as_usd() -> None:
    hits = extract_salaries_from_text("Sueldo: $25,000 MXN mensuales brutos")
    assert all(hit["currency"] != "USD" for hit in hits)


def test_hits_follow_text_order_not_regex_order() -> None:
    text = (
        "Salary for Spain: 60.000 - 70.000 EUR gross per year. "
        "For US hires the range is $120,000 - $140,000 per year."
    )
    assert format_salary_disclosure(text) == "EUR 60,000\u201370,000 / year"
    assert [hit["currency"] for hit in extract_salaries_from_text(text)] == ["EUR", "USD"]


def test_leading_symbol_benefit_does_not_beat_earlier_salary() -> None:
    text = "Salario: 45.000 - 55.000 \u20ac brutos anuales. Plus meal card \u20ac1,100 per month."
    assert format_salary_disclosure(text) == "EUR 45,000\u201355,000 / year"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("TJM : 1 200 \u20ac / jour", "EUR 1,200 / day"),
        ("Day rate: 1\u00a0250 \u20ac per day", "EUR 1,250 / day"),
        ("Salary: 80 000 - 95 000 EUR per year", "EUR 80,000\u201395,000 / year"),
    ],
)
def test_space_grouped_thousands_are_not_truncated(text: str, expected: str) -> None:
    assert format_salary_disclosure(text) == expected


def test_trailing_group_after_digit_and_space_is_not_parsed_alone() -> None:
    assert format_salary_disclosure("Tagessatz 12345 100 \u20ac pro Tag") == ""
