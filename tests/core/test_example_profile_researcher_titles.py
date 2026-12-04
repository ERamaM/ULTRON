"""The bundled AI/ML example profile keeps "AI researcher" titles in its role family."""

from __future__ import annotations

import pytest

from ultron.core.decision.unit import characterize_job, load_allowed_domains
from ultron.core.models import ExtractedJob
from ultron.profiles import store

BODY = ("Location: Remote - Europe. We are hiring a senior researcher to build retrieval and reranking for agentic "
        "search: RAG pipelines, hybrid retrieval, LLM evaluation. You will ship models to production.")


def _job(title: str) -> ExtractedJob:
    return ExtractedJob(apply_url="https://boards.greenhouse.io/examplecorp/jobs/4948471101",
                        domain="boards.greenhouse.io", title=title, company="Examplecorp",
                        location="Remote - Europe", remote_text="Remote - Europe", body_text=BODY)


def _reason(title: str) -> tuple[str, str]:
    profile = store.load_profile(store.EXAMPLE_SLUG)
    result = characterize_job(_job(title), profile, load_allowed_domains())
    return result["pipeline_characterization"]["outcome"], result["pipeline_characterization"]["reason"]


@pytest.mark.parametrize("title", [
    "Staff Applied AI Researcher (Agentic Search)",  # discarded as non_matching_role_family in a live sweep
    "Senior ML Researcher",
    "Principal Machine Learning Researcher",
])
def test_researcher_titles_are_not_discarded_as_another_role_family(title):
    outcome, reason = _reason(title)
    assert reason != "non_matching_role_family", (outcome, reason)


def test_unrelated_researcher_titles_still_leave_the_role_family():
    outcome, reason = _reason("Senior UX Researcher")
    assert outcome == "discard" and reason == "non_matching_role_family"
