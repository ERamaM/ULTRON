"""One job listed twice with two pay ranges is still one job; any other differing line keeps both."""

from __future__ import annotations

from ultron.stages.posting_copies import same_text_copies

TEXT = "\n".join(f"Responsibility {i}: own the forecast, the budget and the month-end close." for i in range(12))


def _row(identity: str, title: str, extra: str) -> dict:
    body = f"Acme - {title}\n{title}\n{TEXT}\n{extra}"
    return {"identity_key": identity, "candidate": {"source_type": "feed:role_himalayas"},
            "job": {"title": title, "company": "Acme", "location": "Lithuania, Spain", "body_text": body}}


def test_pay_figures_do_not_split_one_job():
    rows = [_row("a", "Finance Business Partner", "Spain 38,000 - 50,000 EUR gross/yearly."),
            _row("b", "Finance Business Partner (Revenue & Product)", "Spain 38,000 - 60,000 EUR gross/yearly.")]
    assert same_text_copies(rows) == {1: "a"}
    symbols = [_row("a", "Finance Manager", "Pay: €50k - €60k"), _row("b", "Finance Manager EMEA", "Pay: €55k - €70k")]
    assert same_text_copies(symbols) == {1: "a"}


def test_other_differing_lines_keep_both_listings():
    rows = [_row("a", "Finance Business Partner", "You need 3+ years of experience."),
            _row("b", "Finance Business Partner II", "You need 6+ years of experience.")]
    assert same_text_copies(rows) == {}
    words = [_row("a", "Finance Manager", "Salary: 50,000 EUR, based in Vilnius."),
             _row("b", "Finance Manager EMEA", "Salary: 50,000 EUR, based in Madrid.")]
    assert same_text_copies(words) == {}


def test_only_compensation_amounts_of_a_pay_line_are_masked():
    # Codex review on PR #256: masking every figure of a pay line merged postings that differ in experience or budget.
    years = [_row("a", "Finance Manager", "Salary: EUR 50k - 60k gross, for 3+ years of experience."),
             _row("b", "Finance Manager EMEA", "Salary: EUR 50k - 60k gross, for 6+ years of experience.")]
    assert same_text_copies(years) == {}
    budget = [_row("a", "Finance Manager", "Salary 80,000 EUR yearly; you own a EUR 5 million budget."),
              _row("b", "Finance Manager EMEA", "Salary 80,000 EUR yearly; you own a EUR 50 million budget.")]
    assert same_text_copies(budget) == {}
    no_pay_word = [_row("a", "Finance Manager", "You manage a €400k budget."),
                   _row("b", "Finance Manager EMEA", "You manage a €900k budget.")]
    assert same_text_copies(no_pay_word) == {}
    pay = [_row("a", "Finance Manager", "Salary: 50k EUR, 3+ years."), _row("b", "Finance Manager EMEA", "Salary: 60k EUR, 3+ years.")]
    assert same_text_copies(pay) == {1: "a"}


def test_a_long_digit_run_on_a_pay_line_is_masked_in_linear_time():
    import time

    from ultron.stages.posting_copies import _mask_pay_amounts

    started = time.perf_counter()
    for digits in ("1" * 6000 + "a", ",".join(["111"] * 1500) + "a"):
        line = f"We offer a competitive salary: {digits}"
        assert _mask_pay_amounts(line) == line
    assert time.perf_counter() - started < 2.0
    assert _mask_pay_amounts("Salary 38,000 - 50,000 EUR") == "Salary  payamount "
    assert _mask_pay_amounts("Gehalt 60.000 € brutto") == "Gehalt  payamount  brutto"
