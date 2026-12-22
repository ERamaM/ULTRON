from __future__ import annotations

from ultron.core.models import FinalRow
from ultron.core.ranker.final_rows import rank_final_rows


def _row(**kw):
    base = {
        "title": "Senior ML Engineer",
        "company": "Acme",
        "apply_url": "https://boards.greenhouse.io/acme/jobs/1",
        "location": "Remote - EU",
        "remote_policy": "remote_eu",
        "eligibility": "high",
        "eligibility_evidence": "",
        "fit_signals": ["LLM"],
        "freshness": "recent",
    }
    base.update(kw)
    return FinalRow(**base)


def test_keep_ranks_before_unsure():
    rows = [
        _row(evaluation_verdict="unsure", apply_url="https://x.com/1"),
        _row(evaluation_verdict="keep", apply_url="https://x.com/2"),
    ]
    ranked = rank_final_rows(rows)
    assert ranked[0].evaluation_verdict == "keep"


def test_eligibility_orders_within_same_verdict():
    rows = [
        _row(eligibility="unknown", remote_policy="unknown", apply_url="https://x.com/1"),
        _row(eligibility="confirmed", remote_policy="remote_spain", apply_url="https://x.com/2"),
        _row(eligibility="medium", remote_policy="remote_emea", apply_url="https://x.com/3"),
    ]
    ranked = rank_final_rows(rows)
    assert [r.eligibility for r in ranked] == ["confirmed", "medium", "unknown"]


def test_sort_is_stable_within_tier():
    rows = [
        _row(company="First", apply_url="https://x.com/1"),
        _row(company="Second", apply_url="https://x.com/2"),
    ]
    ranked = rank_final_rows(rows)
    assert [r.company for r in ranked] == ["First", "Second"]


def test_score_ranking_is_reproducible_with_documented_tie_break():
    rows = [
        _row(company="Zulu", match_score=90, match_band="strong", apply_url="https://x.com/2"),
        _row(company="Alpha", match_score=90, match_band="strong", apply_url="https://x.com/1"),
        _row(company="Best", match_score=96, match_band="strong", apply_url="https://x.com/3"),
    ]
    expected = ["Best", "Alpha", "Zulu"]
    assert [row.company for row in rank_final_rows(rows, use_match_score=True)] == expected
    assert [row.company for row in rank_final_rows(list(reversed(rows)), use_match_score=True)] == expected


def test_shadow_mode_keeps_legacy_verdict_before_score():
    rows = [
        _row(evaluation_verdict="unsure", match_score=99, match_band="strong", apply_url="https://x.com/1"),
        _row(evaluation_verdict="keep", match_score=60, match_band="borderline", apply_url="https://x.com/2"),
    ]
    assert rank_final_rows(rows)[0].evaluation_verdict == "keep"
    assert rank_final_rows(rows, use_match_score=True)[0].evaluation_verdict == "unsure"


def test_within_a_band_a_keep_ranks_before_a_higher_scored_unsure():
    # Live runs: unsure rows saturated at 100 ranked above every keep of the same band scoring below 100.
    rows = [
        _row(evaluation_verdict="unsure", match_score=100, match_band="strong", apply_url="https://x.com/1"),
        _row(evaluation_verdict="keep", match_score=88, match_band="strong", apply_url="https://x.com/2"),
        _row(evaluation_verdict="keep", match_score=95, match_band="strong", apply_url="https://x.com/3"),
    ]
    ranked = rank_final_rows(rows, use_match_score=True)
    assert [(row.evaluation_verdict, row.match_score) for row in ranked] == [("keep", 95), ("keep", 88), ("unsure", 100)]


def test_shadow_score_precedes_company_and_unscored_rows():
    rows = [
        _row(company="Aardvark", match_score=None),
        _row(company="Alpha", match_score=60),
        _row(company="Zulu", match_score=90),
        _row(company="Zero", match_score=0),
    ]
    assert [row.company for row in rank_final_rows(rows)] == ["Zulu", "Alpha", "Zero", "Aardvark"]


def test_an_agent_keep_ranks_before_any_row_the_agent_did_not_confirm():
    # A/B session fs1: unjudged heuristic keeps at 100 filled the top while agent keeps of a lower band were capped.
    heuristic = _row(company="Heuristic", match_score=100, match_band="strong", apply_url="https://x.com/1")
    unsure = _row(company="Unsure", match_score=100, match_band="strong", evaluation_verdict="unsure",
                  apply_url="https://x.com/2")
    agent = _row(company="Agent", match_score=70, match_band="borderline", apply_url="https://x.com/3")
    ineligible = _row(company="Ineligible", match_score=20, match_band="ineligible", apply_url="https://x.com/4")
    ranked = rank_final_rows([heuristic, unsure, agent, ineligible], use_match_score=True,
                             agent_keeps={id(agent), id(ineligible)})
    assert [row.company for row in ranked] == ["Agent", "Heuristic", "Unsure", "Ineligible"]


def test_without_agent_keeps_the_score_order_is_unchanged():
    rows = [
        _row(company="Low", match_score=70, match_band="borderline", apply_url="https://x.com/1"),
        _row(company="High", match_score=100, match_band="strong", apply_url="https://x.com/2"),
    ]
    assert [row.company for row in rank_final_rows(rows, use_match_score=True)] == ["High", "Low"]


def test_an_aggregator_row_ranks_after_an_equal_employer_row():
    aggregator = _row(company="Aaa", match_score=100, match_band="strong",
                      apply_url="https://himalayas.app/companies/aaa/jobs/engineer")
    employer = _row(company="Zzz", match_score=100, match_band="strong", apply_url="https://boards.greenhouse.io/zzz/jobs/1")
    better = _row(company="Bbb", match_score=100, match_band="strong", fit_signals=["LLM", "RAG", "evals"],
                  apply_url="https://himalayas.app/companies/bbb/jobs/engineer")
    ranked = rank_final_rows([aggregator, better, employer], use_match_score=True)
    assert [row.company for row in ranked] == ["Zzz", "Bbb", "Aaa"]


def test_the_agents_priority_orders_its_keeps_before_their_scores():
    last = _row(company="Last", match_score=100, match_band="strong", priority=3)
    unset = _row(company="Unset", match_score=100, match_band="strong")
    first = _row(company="First", match_score=80, match_band="good", priority=1)
    unjudged = _row(company="Unjudged", match_score=100, match_band="strong")
    rows = [unjudged, last, unset, first]
    ranked = rank_final_rows(rows, use_match_score=True, agent_keeps={id(last), id(unset), id(first)})
    assert [row.company for row in ranked] == ["First", "Unset", "Last", "Unjudged"]


def test_a_priority_on_an_unconfirmed_row_changes_nothing():
    better = _row(company="Better", match_score=100, match_band="strong")
    claimed = _row(company="Claimed", match_score=80, match_band="good", priority=1)
    ranked = rank_final_rows([claimed, better], use_match_score=True)
    assert [row.company for row in ranked] == ["Better", "Claimed"]
