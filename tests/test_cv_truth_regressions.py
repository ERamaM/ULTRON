"""Regression tests for metric extraction on unusual CV and cover-letter text."""

from __future__ import annotations

import time

from ultron.cv.truth import _extract_metrics


def test_turkish_dotted_capital_i_number_words_do_not_crash() -> None:
    metrics, years = _extract_metrics("Led F\u0130VE engineers for F\u0130VE years")
    assert metrics.get("unit:engineer:5") == "F\u0130VE engineers"
    assert years == [("F\u0130VE years", 5.0)]


def test_huge_digit_run_does_not_overflow() -> None:
    huge = "9" * 400
    metrics, _ = _extract_metrics(f"Improved {huge}% and {huge}+ users")
    assert not any(key.startswith("pct:") for key in metrics)


def test_currency_regex_is_linear_on_long_whitespace_runs() -> None:
    text = "5" + " " * 50_000 + "done"
    started = time.perf_counter()
    _extract_metrics(text)
    assert time.perf_counter() - started < 5.0


def test_currency_code_after_amount_is_still_found() -> None:
    metrics, _ = _extract_metrics("Saved 120k EUR and 3 000 000 USD")
    assert "curr:EUR:120000" in metrics
