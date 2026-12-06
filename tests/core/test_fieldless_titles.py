"""Titles that name no field ("Member of Technical Staff") go to review when the body fits (campaign C21)."""

from __future__ import annotations

from ultron.core.decision.unit import characterize_job, load_allowed_domains
from ultron.core.models import ExtractedJob
from ultron.profiles import store

AI_BODY = ("We train and deploy frontier LLM models for enterprises. We are seeking a senior engineer who "
           "understands the practical challenges of making AI systems work at scale: RAG, evaluation, inference. "
           "This role can be based remotely anywhere in Europe.")
SALES_BODY = "Own enterprise accounts, quota and pipeline across the region. This role is fully remote in Europe."


def _outcome(title: str, body: str) -> tuple[str, str | None]:
    job = ExtractedJob(apply_url="https://jobs.ashbyhq.com/examplelab/8878b0d0", domain="jobs.ashbyhq.com",
                       title=title, company="Examplelab", location="Remote - Europe", remote_text="Remote",
                       body_text=body)
    result = characterize_job(job, store.load_profile(store.EXAMPLE_SLUG), load_allowed_domains())
    return result["pipeline_characterization"]["outcome"], result["pipeline_characterization"]["reason"]


def test_a_fieldless_title_over_an_ai_body_goes_to_review():
    outcome, reason = _outcome("Member of Technical Staff, Agentic Environments", AI_BODY)
    assert reason != "non_matching_role_family", (outcome, reason)


def test_a_fieldless_title_without_profile_signals_is_still_another_family():
    assert _outcome("Member of Technical Staff, Go-to-Market", SALES_BODY) == ("discard", "non_matching_role_family")


def test_a_field_title_in_the_gray_zone_is_still_discarded():
    # Only fieldless titles are routed: a named field ("Solutions Architect") keeps its role discard.
    outcome, reason = _outcome("Partner Solutions Architect", AI_BODY)
    assert (outcome, reason) == ("discard", "non_matching_role_family")
