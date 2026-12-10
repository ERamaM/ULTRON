"""A title naming a profile exclusion phrase around a role term is no keep and no rescue (session ab-mat1)."""

from __future__ import annotations

from ultron.core.rules.role_matching import names_excluded_title
from ultron.core.rules.term_matching import names_phrase_spread
from ultron.stages.filter import classify_postings

CRITERIA = {
    "role_focus_terms": ["development engineer", "process engineer"],
    "target_titles": ["Product Development Engineer"],
    "exclusion_terms": ["software engineer", "intern"],
    "remote_policy": {"required": "any"},
    "seniority": {"required": False},
}


def test_phrase_words_in_order_with_a_bounded_gap():
    assert names_phrase_spread("Sr. Staff Software Development Engineer", "software engineer")
    assert names_phrase_spread("Software Engineer", "Software Engineer")
    assert names_phrase_spread("Software Quality Assurance Engineer", "software engineer")
    assert not names_phrase_spread("Software Tools and Test Automation Engineer", "software engineer")
    assert not names_phrase_spread("Engineer, Software", "software engineer")
    assert not names_phrase_spread("Software Engineer", "software")  # single words are left to find_terms
    assert not names_phrase_spread("", "software engineer")
    assert names_phrase_spread("software x software y z engineer", "software engineer")  # a later start counts


def test_excluded_title_reads_multi_word_exclusions_outside_the_profiles_own_roles():
    assert names_excluded_title("Software Development Engineer in Test", CRITERIA)
    assert not names_excluded_title("Product Development Engineer", CRITERIA)
    assert not names_excluded_title("Internal Process Engineer", CRITERIA)  # one-word exclusions are not read here
    own = {**CRITERIA, "target_titles": ["Embedded Software Engineer"]}
    assert not names_excluded_title("Embedded Software Engineer", own)  # a role term holds the exclusion
    assert not names_excluded_title("Software Development Engineer", None)
    assert not names_excluded_title("Software Development Engineer", {"exclusion_terms": "software engineer"})


def _row(identity: str, title: str) -> dict:
    return {"identity_key": identity, "candidate": {"source_type": "ats_api"},
            "job": {"title": title, "company": "Example Co", "apply_url": f"https://boards.greenhouse.io/x/jobs/{identity[-1]}",
                    "domain": "boards.greenhouse.io", "location": "Madrid, Spain", "remote_text": "Madrid, Spain",
                    "body_text": "Hybrid role in Madrid, Spain. Apply now.", "apply_available": True}}


def test_classify_discards_the_wrapped_title_and_queues_the_role():
    rows = [_row("greenhouse:x:1", "Staff Software Development Engineer"),
            _row("greenhouse:x:2", "Senior Product Development Engineer")]
    profile = {"criteria": {**CRITERIA, "location_scope": {"preferred": ["Spain"]}}}
    kept, ambiguous, discarded, _reasons = classify_postings(rows, profile, 50)
    queued = {entry["identity_key"] for entry in (*kept, *ambiguous)}
    assert queued == {"greenhouse:x:2"}
    assert [(row["identity_key"], row["reason"]) for row in discarded] == [("greenhouse:x:1", "non_matching_role_family")]
