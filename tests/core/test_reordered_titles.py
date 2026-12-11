"""Reordered role titles ("Software Engineer, Backend") pass the coarse title prefilter."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.discovery.prefilter import passes_coarse_prefilter
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.rules.term_matching import terms_with_all_words
from ultron.core.vocabulary import active_pack

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / "backend-latam.yaml").read_text(encoding="utf-8")
)
PROFILE["criteria"]["role_focus_terms"] = ["backend engineer", "backend developer"]


def _passes(title: str) -> bool:
    pack = active_pack(PROFILE)
    vocabulary = build_title_vocabulary(PROFILE["criteria"], vocabulary=pack)
    posting = AtsPosting(title=title, apply_url="https://boards.greenhouse.io/x/jobs/1", location="Remote - LATAM")
    return passes_coarse_prefilter(posting, title_vocabulary=vocabulary, vocabulary=pack)


# A live LATAM sweep queried these boards; the exact-phrase match dropped the postings before any fetch.
@pytest.mark.parametrize("title", ["Software Engineer, Backend", "Software Engineer (Backend)",
                                   "Backend Software Engineer"])
def test_reordered_backend_titles_pass_the_prefilter(title):
    assert _passes(title)


@pytest.mark.parametrize("title", ["Frontend Engineer", "Backend Team Assistant"])
def test_titles_missing_a_role_word_still_fail(title):
    assert not _passes(title)


def test_terms_with_all_words_needs_every_word_of_a_multi_word_term():
    assert terms_with_all_words("Software Engineer, Backend", ["backend engineer", "data engineer"]) == [
        "backend engineer"]
    assert terms_with_all_words("Engineering Lead, Backend", ["backend engineer"]) == []
    assert terms_with_all_words("Backend", ["backend"]) == []  # single words are left to find_terms



@pytest.mark.parametrize(("term", "title", "matches"), [
    ("c++ developer", "Developer, C++", True),
    ("c++ developer", "C# Developer", False),
    ("c++ developer", "C Developer", False),
    ("c++ developer", "Objective-C Developer", False),
    ("c# developer", "Developer (C#)", True),
    ("c# developer", "C++ Developer", False),
])
def test_language_words_keep_their_symbols(term, title, matches):
    # Codex review: reducing words to \w+ turned "C++", "C#" and "Objective-C" into "c".
    from ultron.core.rules.term_matching import terms_with_all_words

    assert bool(terms_with_all_words(title, [term])) is matches


# Session ab-bk1 (backend LatAm): the evaluator's exact-phrase title match missed reordered backend titles, so
# "Senior Backend Software Engineer" was discarded as another role family when its body named few signal terms.
_BACKEND_TERMS = ["backend engineer", "back-end engineer", "backend developer", "platform engineer"]
_BACKEND_SIGNALS = ["golang", "node.js", "kafka"]


@pytest.mark.parametrize("title", [
    "Senior Backend Software Engineer",
    "Senior Backend Software Engineer (APIs)",
    "Senior Software Engineer, Backend",
    "Staff Software Engineer, Back-end (LatAm)",
    "Software Engineer II, Backend",
    "Senior Software Engineer (Backend) - Payments",
    "Sr Backend Node Developer",
])
def test_reordered_backend_titles_pass_the_role_family_score(title):
    from ultron.core.rules.role_matching import is_allowed_family

    assert is_allowed_family(title, "", allowed_terms=_BACKEND_TERMS, strong_signal_terms=_BACKEND_SIGNALS)


@pytest.mark.parametrize("title", [
    "Senior Software Engineer, iOS Platform",
    "Senior Frontend Software Engineer",
    "Senior Software Engineer",
    "Backend Team Assistant",
    "Senior Backend Customer Support Engineer",
])
def test_titles_without_a_reordered_role_term_still_fail_the_role_family_score(title):
    from ultron.core.rules.role_matching import is_allowed_family

    assert not is_allowed_family(title, "", allowed_terms=_BACKEND_TERMS, strong_signal_terms=_BACKEND_SIGNALS)


def test_filler_words_fill_one_gap_only():
    from ultron.core.rules.term_matching import names_inverted_phrase, names_phrase_with_fillers

    assert names_phrase_with_fillers("backend software engineer", "backend engineer", ["software"])
    assert not names_phrase_with_fillers("backend software node engineer", "backend engineer", ["software", "node"])
    assert not names_phrase_with_fillers("software backend", "backend engineer", ["software"])
    assert not names_phrase_with_fillers("backend", "backend", ["software"])
    assert names_inverted_phrase("engineer ii, backend", "backend engineer", ["ii"])
    assert not names_inverted_phrase("engineer, ios platform", "platform engineer")
    assert not names_inverted_phrase("backend engineer", "backend engineer")
    assert not names_inverted_phrase("engineer, backend", "engineer")
    assert not names_inverted_phrase("staff software engineer, ai systems", "ai engineer")


@pytest.mark.parametrize(("title", "term", "matched"), [
    ("Teacher of Science", "science teacher", True),
    ("Teacher of Physics (cover)", "physics teacher", True),
    ("Lead of Interaction Design", "interaction design lead", True),
    ("Assistant to the Teacher of Science", "science teacher", False),
    ("Teacher of History", "physics teacher", False),
    ("Teacher of Science Education", "science teacher", False),
    ("Engineer of C#", "c++ engineer", False),
])
def test_prepositional_inversion_requires_the_complete_role_and_field(title, term, matched):
    from ultron.core.rules.role_matching import reordered_title_hits

    assert reordered_title_hits(title, [term]) == ([term] if matched else [])


def test_inverted_subject_title_reaches_the_configured_role_family():
    from ultron.core.rules.role_matching import is_allowed_family

    terms = ["science teacher", "mathematics teacher", "physics teacher"]
    assert is_allowed_family("Teacher of Physics", "Teach lessons and assess pupils.", allowed_terms=terms)
    assert not is_allowed_family("Teacher of History", "Teach lessons and assess pupils.", allowed_terms=terms)
