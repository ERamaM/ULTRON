"""A structured hybrid work-mode label yields to posting text that lets the hire work remotely (issue #217)."""

from __future__ import annotations

import pytest

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.discovery.prefilter import is_clearly_ineligible_at_discovery, posting_rank_score
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.models import ExtractedJob
from ultron.core.rules import hard_filters as h
from ultron.core.rules.hard_filters_signals import states_remote_option
from ultron.core.vocabulary import active_pack
from ultron.profiles import store

ROLE_TEXT = ("Working Location: This role can be based remotely or from one of our office locations listed on the "
             "job description - there is no minimum in-office qualification requirement.")
BLURB = "We are remote-friendly, with offices in London, Paris and New York."
LOCATION = "London; Europe; New York; Paris; Toronto"


def _posting(description: str, *, remote_hint: str = "Hybrid", location: str = LOCATION) -> AtsPosting:
    return AtsPosting(title="Member of Technical Staff, Agent Code", apply_url="https://jobs.ashbyhq.com/x/1",
                      location=location, remote_hint=remote_hint, description=description)


def _ineligible(posting) -> bool:
    return is_clearly_ineligible_at_discovery(posting, geo="eu", remote_required=True)


@pytest.mark.parametrize("text", [
    ROLE_TEXT,
    "You may work fully remotely from anywhere in Europe.",
    "This position could be performed remotely.",
    "There is no minimum office attendance.",
])
def test_role_level_remote_statements_count(text):
    assert states_remote_option(text)


@pytest.mark.parametrize("text", [
    BLURB,
    "You can work remotely two days a week.",
    "You may work remotely up to 40% of the time.",
    "This role cannot be based remotely.",
    "You can not work remotely.",
    "Employees can work remotely occasionally.",
    "You will build collaboration tools so our customers can work remotely.",  # product text, not the hire
    "Our platform means data can be located remotely.",
])
def test_company_blurbs_and_part_time_remote_do_not_count(text):
    assert not states_remote_option(text)


def test_body_remote_option_needs_no_on_site_or_hybrid_duty():
    assert h.body_offers_remote_option(ROLE_TEXT)
    assert not h.body_offers_remote_option(f"{ROLE_TEXT} You will be in the office 3 days per week.")
    assert not h.body_offers_remote_option(f"{ROLE_TEXT} This is a hybrid role with two office days.")


def test_hybrid_label_with_role_level_remote_text_reaches_fetch():
    assert not _ineligible(_posting(f"{BLURB} {ROLE_TEXT}"))


@pytest.mark.parametrize("description", [BLURB, "", "Hybrid role: three days a week in our London office."])
def test_hybrid_label_without_role_level_remote_text_is_still_dropped(description):
    assert _ineligible(_posting(description))


def test_postings_without_a_description_attribute_keep_the_label_rule():
    from types import SimpleNamespace

    posting = SimpleNamespace(title="ML Engineer", location="Berlin", remote_hint="Hybrid")
    assert _ineligible(posting)


def test_on_site_location_outside_europe_needs_remote_text():
    us_posting = _posting("", remote_hint="", location="New York")
    assert _ineligible(us_posting)
    assert not _ineligible(_posting(ROLE_TEXT, remote_hint="", location="New York"))


def test_rank_score_does_not_penalize_an_overridden_label():
    profile = store.load_profile(store.EXAMPLE_SLUG)
    pack = active_pack(profile)
    vocabulary = build_title_vocabulary(profile["criteria"], vocabulary=pack)

    def score(description: str) -> int:
        return posting_rank_score(_posting(description), title_vocabulary=vocabulary, vocabulary=pack, geo="eu")

    assert score(ROLE_TEXT) == score(BLURB) + 8


def test_hard_filters_keep_a_hybrid_label_with_role_level_remote_text():
    def job(body: str) -> ExtractedJob:
        return ExtractedJob(apply_url="https://jobs.ashbyhq.com/examplecorp/1", domain="jobs.ashbyhq.com",
                            title="Senior ML Engineer", company="Examplecorp", location="Remote - Europe",
                            remote_text="Hybrid", body_text=body)

    assert h.is_full_remote_only("Hybrid", ROLE_TEXT)
    assert not h.is_full_remote_only("Hybrid", BLURB)
    assert h.apply_hard_filters(job(ROLE_TEXT), ["jobs.ashbyhq.com"]) == (True, None)
    assert h.apply_hard_filters(job(BLURB), ["jobs.ashbyhq.com"]) == (False, "hybrid_or_not_explicit_remote")


def test_a_remote_option_without_the_word_remote_is_a_remote_hint():
    assert h.is_full_remote_only("", "This role can be based remotely anywhere in the EU.")
    assert not h.is_full_remote_only("", "This role is based in our Madrid office.")


@pytest.mark.parametrize("text", [
    "Two days a week, you can work remotely.",
    "You can work remotely on Fridays.",
    "You may work remotely for 40% of your time.",
])
def test_part_week_qualifiers_anywhere_in_the_sentence_do_not_count(text):
    assert not states_remote_option(text)
    assert not h.is_full_remote_only("Hybrid", text)


def test_remote_label_conflict_is_shared_by_the_classification_signals():
    from ultron.core.rules.classification_signals import build_classification_signals

    def conflict(body: str):
        job = ExtractedJob(apply_url="https://jobs.ashbyhq.com/examplecorp/1", domain="jobs.ashbyhq.com",
                           title="Senior ML Engineer", company="Examplecorp", location="London",
                           remote_text="Hybrid", body_text=body)
        return build_classification_signals(job).remote_conflict

    assert h.remote_label_conflict("Hybrid", BLURB)
    assert not h.remote_label_conflict("Hybrid", ROLE_TEXT)
    assert not h.remote_label_conflict("Hybrid, fully remote possible", BLURB)
    assert conflict(BLURB) is True
    assert conflict(ROLE_TEXT) is False


def test_pipeline_keeps_a_hybrid_label_whose_text_offers_remote_work():
    from ultron.core.decision.unit import characterize_job, load_allowed_domains

    body = ("Senior role. You will train and evaluate LLM agents for code generation and ship them to production. "
            "Open to candidates across Europe. ")

    def reason(text: str) -> str | None:
        job = ExtractedJob(apply_url="https://jobs.ashbyhq.com/examplecorp/1", domain="jobs.ashbyhq.com",
                           title="Senior Machine Learning Engineer", company="Examplecorp",
                           location="London; Europe; Paris", remote_text="Hybrid", body_text=body + text)
        result = characterize_job(job, store.load_profile(store.EXAMPLE_SLUG), load_allowed_domains())
        return result["pipeline_characterization"]["reason"]

    assert reason(BLURB) == "hybrid_or_not_explicit_remote"
    assert reason(ROLE_TEXT) != "hybrid_or_not_explicit_remote"


@pytest.mark.parametrize("text", [
    "This role can be based remotely from day one.",
    "You can work remotely every day.",
])
def test_day_mentions_that_are_not_part_week_restrictions_still_count(text):
    assert states_remote_option(text)


@pytest.mark.parametrize("text", [
    "This is not a role that can be performed remotely.",
    "We are no longer hiring people who can work remotely.",
    "Unfortunately this position isn't one that can be done remotely.",
    "Unfortunately this position isn’t one that can be done remotely.",
])
def test_negated_remote_statements_do_not_override_the_label(text):
    assert not states_remote_option(text)
    assert not h.is_full_remote_only("Hybrid", text)
