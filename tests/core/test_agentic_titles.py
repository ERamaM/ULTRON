"""AI-lab titles built on "agentic" or "Member of Technical Staff" reach evaluation for an AI/ML profile."""

from __future__ import annotations

import pytest

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.decision.unit import characterize_job, load_allowed_domains
from ultron.core.discovery.prefilter import passes_coarse_prefilter
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.models import ExtractedJob
from ultron.core.vocabulary import active_pack
from ultron.profiles import store

BODY = ("Location: Remote - Europe. Senior role. You will build LLM agents, tool use and evaluation harnesses for "
        "agentic systems and ship them to production.")

# Both were listed by boards a live sweep queried, and dropped by the title prefilter before any fetch.
PREFILTER_TITLES = [
    "Senior Agentic Platform Engineer",
    "Member of Technical Staff, Agentic Environments",
    "Staff Agentic Engineer",
    "Member of Technical Staff, Agent Code",  # issue #217
    "Staff Software Engineer, Agent Infrastructure",
]
ROLE_FAMILY_TITLES = ["Senior Agentic Platform Engineer", "Staff Agentic Engineer", "Senior AI Agent Engineer",
                      "Member of Technical Staff, Agent Code"]


def _passes(title: str) -> bool:
    profile = store.load_profile(store.EXAMPLE_SLUG)
    pack = active_pack(profile)
    vocabulary = build_title_vocabulary(profile["criteria"], vocabulary=pack)
    posting = AtsPosting(title=title, apply_url="https://boards.greenhouse.io/x/jobs/1", location="Remote - Europe")
    return passes_coarse_prefilter(posting, title_vocabulary=vocabulary, vocabulary=pack)


def _reason(title: str) -> str:
    job = ExtractedJob(apply_url="https://boards.greenhouse.io/examplecorp/jobs/4948471101",
                       domain="boards.greenhouse.io", title=title, company="Examplecorp",
                       location="Remote - Europe", remote_text="Remote - Europe", body_text=BODY)
    result = characterize_job(job, store.load_profile(store.EXAMPLE_SLUG), load_allowed_domains())
    return result["pipeline_characterization"]["reason"]


@pytest.mark.parametrize("title", PREFILTER_TITLES)
def test_agentic_and_technical_staff_titles_pass_the_title_prefilter(title):
    assert _passes(title)


@pytest.mark.parametrize("title", ROLE_FAMILY_TITLES)
def test_agentic_engineer_titles_stay_in_the_role_family(title):
    assert _reason(title) != "non_matching_role_family"


@pytest.mark.parametrize("title", [
    "Agentic Commerce Product Manager",  # manager stays excluded
    "Member of Technical Staff, Accounting Operations",  # no AI signal
    "Senior Platform Engineer",  # no AI signal
    "Member of Technical Staff - Inference",  # no AI signal in the title
    "Customer Support Agent",  # an agent title without an engineering role
    "Product Manager, Agent Harness",  # manager stays excluded
])
def test_titles_without_an_ai_signal_or_with_an_excluded_term_still_fail(title):
    assert not _passes(title)
