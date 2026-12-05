"""Rows tied on score are ordered by profile signals, then by the newest posting, before the company name."""

from __future__ import annotations

from ultron.core.models import FinalRow
from ultron.core.ranker.final_rows import rank_final_rows


def _row(company, *, signals=(), published=None):
    return FinalRow(title="Data Engineer", company=company, apply_url=f"https://example.com/{company}",
                    location="Remote", remote_policy="remote_other", eligibility="confirmed", eligibility_evidence="",
                    fit_signals=list(signals), freshness="", published_at=published, match_score=100,
                    match_band="strong")


# Campaign E14: 76 of 98 rows scored 100, so the shortlist read in alphabetical order.
def test_tied_rows_prefer_more_signals_then_newer_postings():
    rows = [_row("Aaa", published="2026-10-01"), _row("Bbb", published="2026-12-01"),
            _row("Ccc", signals=("spark", "dbt"), published="2026-09-01"), _row("Ddd")]
    for use_match_score in (False, True):
        ranked = rank_final_rows(rows, use_match_score=use_match_score)
        assert [row.company for row in ranked] == ["Ccc", "Bbb", "Aaa", "Ddd"]
