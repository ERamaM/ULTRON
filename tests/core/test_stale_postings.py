"""A posting published long ago is flagged and ranks after the fresh rows of its band, without a discard."""

from __future__ import annotations

from datetime import date

from ultron.core.models import FinalRow
from ultron.core.ranker.final_rows import STALE_POSTING_DAYS, posted_days_ago, rank_final_rows

TODAY = date(2026, 12, 10)


def _row(title: str, published: str | None, score: int = 97) -> FinalRow:
    return FinalRow(title=title, company="Acme", apply_url=f"https://example.com/{title}", location="Remote EU",
                    remote_policy="remote_eu", eligibility="high", eligibility_evidence="", fit_signals=[],
                    freshness=f"Published {published}" if published else "Publication date unknown",
                    published_at=published, match_score=score, match_band="strong")


def test_posted_days_ago_reads_only_the_verified_publication_date():
    assert posted_days_ago(_row("a", "2024-06-27T17:16:12-04:00"), TODAY) == 896
    assert posted_days_ago(_row("b", None), TODAY) is None
    assert posted_days_ago(_row("c", "2026-02-30"), TODAY) is None


def test_a_stale_row_is_flagged_and_ranks_after_fresh_rows_of_the_same_score():
    stale = _row("Revenue Accounting Manager", "2024-06-27T17:16:12-04:00", score=97)
    fresh = _row("Finance Manager", "2026-11-30", score=97)
    undated = _row("Controller", None, score=97)
    lower = _row("Accounting Manager", "2026-12-01", score=90)
    ranked = rank_final_rows([stale, lower, fresh, undated], use_match_score=True, today=TODAY)
    assert [row.title for row in ranked] == ["Finance Manager", "Controller", "Revenue Accounting Manager",
                                             "Accounting Manager"]
    assert stale.freshness == "Published 2024-06-27T17:16:12-04:00 (896 days ago, may be filled)"
    assert fresh.freshness == "Published 2026-11-30"
    rank_final_rows([stale], use_match_score=True, today=TODAY)
    assert stale.freshness.count("may be filled") == 1  # flagged once


def test_the_threshold_day_is_still_fresh_and_legacy_ordering_is_unchanged():
    edge = _row("Edge", (date.fromordinal(TODAY.toordinal() - STALE_POSTING_DAYS)).isoformat())
    rank_final_rows([edge], use_match_score=True, today=TODAY)
    assert "may be filled" not in edge.freshness
    old = _row("Old", "2020-01-01")
    rank_final_rows([old], today=TODAY)
    assert "may be filled" not in old.freshness
