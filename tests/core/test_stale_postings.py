"""A posting published long ago is flagged and drops one match band, ranking after the fresh rows of its old band,
without a discard."""

from __future__ import annotations

from datetime import date

import pytest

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


def test_a_stale_row_is_flagged_and_drops_below_the_fresh_rows_of_its_band():
    # A/B session ab-fs2: postings one to seven years old (2019-12-11, 2024-09, 2025-02) ranked strong with
    # match_score 100 and only a "may be filled" note.
    stale = _row("Revenue Accounting Manager", "2024-06-27T17:16:12-04:00", score=97)
    fresh = _row("Finance Manager", "2026-11-30", score=97)
    undated = _row("Controller", None, score=97)
    lower = _row("Accounting Manager", "2026-12-01", score=90)
    ranked = rank_final_rows([stale, lower, fresh, undated], use_match_score=True, today=TODAY)
    assert [row.title for row in ranked] == ["Finance Manager", "Controller", "Accounting Manager",
                                             "Revenue Accounting Manager"]
    assert stale.match_band == "good" and fresh.match_band == "strong"
    good = _row("Analyst", "2026-11-01", score=70)
    good.match_band = "good"
    assert rank_final_rows([stale, good], use_match_score=True, today=TODAY)[0] is good  # after fresh good rows
    rank_final_rows([stale], use_match_score=True, today=TODAY)
    assert stale.match_band == "good"  # demoted once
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



def test_recent_employer_update_preserves_publication_date_and_match_band():
    updated = _row("Renewed role", "2024-06-27")
    updated.updated_at = "2026-12-05"
    fresh = _row("New role", "2026-11-30")
    ranked = rank_final_rows([fresh, updated], use_match_score=True, today=TODAY)
    assert ranked == [fresh, updated]
    assert updated.match_band == "strong"
    assert updated.freshness == "Published 2024-06-27"
    assert posted_days_ago(updated, TODAY) == 896


@pytest.mark.parametrize("updated_at,url", [
    ("2026-12-11", "https://example.com/careers/1"),
    ("2026-02-30", "https://example.com/careers/1"),
    ("2022-01-01", "https://example.com/careers/1"),
    ("2026-12-01", "https://himalayas.app/companies/acme/jobs/engineer"),
])
def test_future_invalid_older_or_aggregator_updates_do_not_hide_staleness(updated_at, url):
    row = _row("Old role", "2024-06-27")
    row.updated_at = updated_at
    row.apply_url = url
    row.first_seen = "2026-12-10"
    rank_final_rows([row], use_match_score=True, today=TODAY)
    assert row.match_band == "good"
    assert row.freshness.endswith("(896 days ago, may be filled)")


def test_old_update_is_used_when_no_verified_publication_is_available():
    row = _row("Old role", None)
    row.updated_at = "2024-06-27"
    row.freshness = "Updated 2024-06-27"
    rank_final_rows([row], use_match_score=True, today=TODAY)
    assert row.match_band == "good"
    assert row.freshness == "Updated 2024-06-27 (896 days ago, may be filled)"
