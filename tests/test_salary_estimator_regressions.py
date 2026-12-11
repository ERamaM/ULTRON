"""Regression tests for salary estimate defaults, currency order and report amounts."""

from __future__ import annotations

from datetime import UTC, datetime

from ultron.salary.estimator import (
    SalaryEstimate,
    build_salary_research_queries,
    infer_target_currencies,
    render_salary_report_markdown,
)


def _profile(preferred: list[str]) -> dict:
    return {"criteria": {"target_titles": ["Data Engineer"], "location_scope": {"preferred": preferred}}}


def test_currencies_follow_preferred_market_order() -> None:
    assert infer_target_currencies(_profile(["Spain", "United Kingdom"])) == ["EUR", "GBP"]
    assert infer_target_currencies(_profile(["United Kingdom", "Spain"])) == ["GBP", "EUR"]


def test_primary_query_uses_currency_of_first_market() -> None:
    profile = _profile(["Spain", "United Kingdom"])
    currencies = infer_target_currencies(profile)
    queries = build_salary_research_queries(None, profile, currencies, as_of=datetime(2026, 12, 10, tzinfo=UTC).date())
    assert queries[0].endswith("Spain 2026 EUR")


def test_omitted_updated_at_defaults_to_today() -> None:
    estimate = SalaryEstimate(currency="USD", period="hourly", low=44.5, median=50.25, high=55.75)
    assert estimate.updated_at == datetime.now(UTC).date().isoformat()


def test_report_keeps_hourly_decimals() -> None:
    estimate = SalaryEstimate(currency="USD", period="hourly", low=44.5, median=50.25, high=55.75)
    report = render_salary_report_markdown(estimate)
    assert "USD 44.5 \u2013 55.75 (median USD 50.25)" in report


def test_report_keeps_whole_annual_amounts() -> None:
    estimate = SalaryEstimate(currency="EUR", low=50_000, median=60_000, high=70_000, updated_at="2026-01-01")
    assert "EUR 50,000 \u2013 70,000 (median EUR 60,000)" in render_salary_report_markdown(estimate)
