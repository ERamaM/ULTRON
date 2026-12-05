"""US payroll in the body of a "Remote" posting limits it to the United States for a profile at home elsewhere."""

from __future__ import annotations

import pytest

from ultron.core.rules.geography import other_country_restriction

SPAIN = {"location_scope": {"preferred": ["Spain", "Remote Spain", "Remote Europe"]}}


# Live (campaign E13): Doppel, Spring Health and Northbeam "Remote" customer-success roles with dollar pay or US
# benefits were shown to a Spain profile as unsure rows.
@pytest.mark.parametrize("body", [
    "We are not currently able to sponsor visas. The base salary range for this role is $100,000-$110,000.",
    "Base Salary Range $160,000 - $200,000 USD. Actual compensation may vary.",
    "HSA and FSA plans are also available, with Spring contributing up to $1K for HSAs.",
    "Benefits include a 401(k) match and unlimited PTO.",
])
def test_us_payroll_limits_a_remote_posting_to_the_united_states(body):
    assert other_country_restriction("Remote", "Remote", SPAIN, body) == "united states"


@pytest.mark.parametrize(("body", "criteria"), [
    ("Salary $90,000 - $120,000 CAD.", SPAIN),  # another dollar
    ("The base salary range is $100,000-$110,000.", {"location_scope": {"preferred": ["Canada"]}}),  # a dollar home
    ("We are hiring across the EU. Salary $100,000 - $120,000.", SPAIN),  # the body names a region
    ("We raised $25M and serve $1B in payments.", SPAIN),  # not a salary range
])
def test_other_dollars_dollar_homes_regions_and_amounts_are_not_us_payroll(body, criteria):
    assert other_country_restriction("Remote", "Remote", criteria, body) is None


# Codex review of #171: a currency mark before the range ("CAD $100,000 - $120,000") is not US payroll.
def test_a_currency_mark_before_the_range_is_not_us_payroll():
    from ultron.core.rules.geography import _has_us_payroll_signal

    assert not _has_us_payroll_signal("Salary: CAD $100,000 - $120,000.")
    assert not _has_us_payroll_signal("Salary: AUD $100,000 - $120,000.")
    assert not _has_us_payroll_signal("Salary: C$100,000 - $120,000.")
    assert _has_us_payroll_signal("Salary: $100,000 - $120,000.")


# Codex review of #171: a dollar range that is not pay ("annual contract values of ...") is no payroll evidence.
def test_a_dollar_range_without_pay_words_is_not_us_payroll():
    from ultron.core.rules.geography import _has_us_payroll_signal

    assert not _has_us_payroll_signal("Manage accounts with annual contract values of $100,000 - $200,000.")
    assert _has_us_payroll_signal("The base pay range is $100,000 - $120,000.")
    assert _has_us_payroll_signal("Range: $150,000 - $190,000 OTE")
