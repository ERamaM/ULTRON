"""An employer's second listing of one job, under a related title with the same text, takes no evaluation slot."""

from __future__ import annotations

from ultron.stages.posting_copies import MIN_COPY_TEXT_CHARS, same_text_copies

TEXT = "\n".join(f"Responsibility {i}: own the forecast, the budget and the month-end close." for i in range(12))


def _row(identity: str, title: str, *, company: str = "Acme", location: str = "Remote job", text: str = TEXT) -> dict:
    body = f"{company} - {title}\nOpen roles\n{title}\n{text}"
    return {"identity_key": identity,
            "job": {"title": title, "company": company, "location": location, "body_text": body}}


def test_a_qualified_title_with_the_same_text_is_a_copy_of_the_first_listing():
    rows = [_row("a", "Finance Business Partner (Revenue & Product)"), _row("b", "Finance Business Partner")]
    assert same_text_copies(rows) == {1: "a"}


def test_location_variants_other_titles_texts_and_companies_are_kept():
    rows = [
        _row("a", "Finance Business Partner", location="Czechia"),
        _row("b", "Finance Business Partner", location="Slovakia"),  # another location: eligibility differs
        _row("c", "Head of Finance"),  # unrelated title, same text
        _row("d", "Finance Business Partner II", text=TEXT + "\nAnother duty."),  # other text
        _row("e", "Finance Business Partner", company="Other Co"),
        _row("f", "Finance Business Partner", company=""),
    ]
    assert same_text_copies(rows) == {}


def test_two_teasers_never_match():
    short = "Apply now."
    assert len(short) < MIN_COPY_TEXT_CHARS
    rows = [_row("a", "Finance Manager", text=short), _row("b", "Finance Manager (Tax)", text=short)]
    assert same_text_copies(rows) == {}


def test_a_third_listing_is_a_copy_of_the_first_not_of_another_copy():
    rows = [_row("a", "Finance Manager"), _row("b", "Finance Manager EMEA"), _row("c", "Finance Manager EMEA North")]
    assert same_text_copies(rows) == {1: "a", 2: "a"}


def test_many_large_distinct_postings_are_compared_quickly():
    """Hostile boards: one digest per bounded body, not a full re-normalization per pair."""
    import time

    from ultron.stages.posting_copies import same_text_copies

    rows = [{"identity_key": f"k{i}", "candidate": {"source_type": "ats_api"},
             "job": {"company": "Acme", "location": "Remote", "title": f"Finance Manager {i}",
                     "body_text": (f"unique body {i} " * 3000)}} for i in range(200)]
    started = time.perf_counter()
    assert same_text_copies(rows) == {}
    assert time.perf_counter() - started < 5
