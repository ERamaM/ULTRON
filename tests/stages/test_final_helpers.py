from __future__ import annotations

from ultron.stages.candidates import WEB_ADAPTIVE_PASS, WEB_PLANNED_PASS
from ultron.stages.final_helpers import web_query_hits


def test_web_query_hits_counts_postings_per_query_and_flags_adaptive_ones():
    hits = web_query_hits([
        {"query": "plan q", "query_id": "web:001", "search_pass": WEB_PLANNED_PASS},
        {"query": " plan q ", "query_id": "web:002", "search_pass": WEB_PLANNED_PASS},
        {"query": "Acme jobs", "query_id": "web:003", "search_pass": WEB_ADAPTIVE_PASS},
        {"query": "legacy", "query_id": "web:004"},
    ])
    assert hits == {
        "plan q": {"query_id": "web:001", "query": "plan q", "hits": 2, "adaptive": False},
        "Acme jobs": {"query_id": "web:003", "query": "Acme jobs", "hits": 1, "adaptive": True},
        "legacy": {"query_id": "web:004", "query": "legacy", "hits": 1, "adaptive": False},
    }


def test_web_query_hits_skips_rows_without_a_query_or_candidate():
    assert web_query_hits([None, {"query": ""}, {"source_type": "ats_api"}, "broken"]) == {}
