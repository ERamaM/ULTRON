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
