"""An aggregator's location field never lifts eligibility above the agent's verdict."""

from __future__ import annotations

import pytest

from ultron.core.final_row import _assemble_final_row
from ultron.core.models import CandidateUrl, ExtractedJob, JobEvaluation

CRITERIA = {
    "role_focus_terms": ["finance manager"],
    "remote_policy": {"required": "full_remote"},
    "location_scope": {"preferred": ["Spain", "Remote EU"]},
}


def _row(domain: str, *, source: str = "agent", agent: str = "high", applicant_locations: str = ""):
    url = f"https://{domain}/jobs/finance-manager"
    job = ExtractedJob(title="Finance Manager", company="Acme", location="Spain", remote_text="Spain",
                       body_text="Own the monthly close and the budget. Remote or office, your choice.",
                       apply_url=url, domain=domain, applicant_locations=applicant_locations)
    evaluation = JobEvaluation(verdict="keep", keep=True, is_senior=True, is_allowed_family=True,
                               is_full_remote=True, eligibility=agent, eligibility_evidence="Spain listed",
                               open_status_ok=True, evaluation_source=source)
    candidate = CandidateUrl(query_id="q", query="", source_url=url, normalized_url=url, domain=domain)
    return _assemble_final_row(job, evaluation, heur_remote_policy="remote_spain", heur_eligibility="confirmed",
                               geo_red_flags=False, geo_risk_note="", candidate=candidate,
                               profile_criteria=CRITERIA, geo="eu")


def test_agent_level_caps_an_aggregator_row():
    assert _row("himalayas.app").eligibility == "high"
    assert _row("himalayas.app", agent="medium").eligibility == "medium"


def test_an_unjudged_aggregator_row_is_never_confirmed():
    # A/B session fs1: unjudged Himalayas rows were "confirmed" at score 100 from the aggregator's country list alone
    # and filled most of the top 10, one a recruitment agency's "Data Engineer (Sweden)".
    row = _row("himalayas.app", source="heuristic_fallback")
    assert row.eligibility == "high"
    assert row.match_score < _row("boards.greenhouse.io", source="heuristic_fallback").match_score


@pytest.mark.parametrize("kwargs", [
    {"agent": "unknown"},  # the agent did not judge eligibility
    {"applicant_locations": "Spain"},  # structured applicant locations
])
def test_rules_keep_confirmed_without_a_lower_agent_verdict_or_with_structured_places(kwargs):
    assert _row("himalayas.app", **kwargs).eligibility == "confirmed"


def test_an_employer_page_keeps_the_rules_eligibility():
    assert _row("boards.greenhouse.io").eligibility == "confirmed"
    assert _row("boards.greenhouse.io", source="heuristic_fallback").eligibility == "confirmed"
