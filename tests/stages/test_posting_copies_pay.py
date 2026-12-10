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
