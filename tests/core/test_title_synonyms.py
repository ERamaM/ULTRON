from __future__ import annotations

import pytest

from ultron.core.rules.role_matching import score_role_family
from ultron.core.rules.title_synonyms import expand_role_terms, normalize_role_title
from ultron.core.vocabulary import load_packs

AI = load_packs(["ai-ml"])


def test_ml_engineer_expands_to_long_form():
    expanded = expand_role_terms(["ml engineer"], extra_groups=AI.title_synonym_groups)
    assert "machine learning engineer" in expanded
    assert "ml engineer" in expanded


def test_family_synonyms_require_the_pack():
    assert expand_role_terms(["ml engineer"]) == ["ml engineer"]


def test_spanish_term_expands_to_english():
    expanded = expand_role_terms(["cientifico de datos"])
    assert "data scientist" in expanded


def test_unknown_terms_pass_through_unchanged():
    assert expand_role_terms(["underwater basket weaver"]) == ["underwater basket weaver"]


def test_no_duplicates_and_lowercase():
    expanded = expand_role_terms(["ML Engineer", "machine learning engineer"], extra_groups=AI.title_synonym_groups)
    assert len(expanded) == len(set(expanded))
    assert all(term == term.lower() for term in expanded)


def test_role_focus_synonyms_are_used_by_score_role_family():
    score, signals = score_role_family(
        "Machine Learning Engineer",
        "",
        allowed_terms=["ml engineer"],
        vocabulary=AI,
    )
    assert score >= 4
    assert any(signal.startswith("title:") for signal in signals)


ML_FOCUS = ["machine learning engineer", "ml engineer", "ai engineer"]


@pytest.mark.parametrize(
    "title",
    [
        "Ingeniero Senior de Machine Learning",
        "Ingeniero/a de Machine Learning Senior",
        "Ingeniera Sr. de Machine Learning",
        "Ingeniero/a Senior de Inteligencia Artificial",
        "Ingeniero de Machine Learning",
        "Ingeniero sénior de aprendizaje automático",
        "Ingeniera de aprendizaje automatico",
    ],
)
def test_spanish_titles_with_level_or_gender_forms_match_the_role_family(title):
    score, signals = score_role_family(title, "Desarrollar sistemas.", allowed_terms=ML_FOCUS, vocabulary=AI)
    assert score >= 4, signals
    assert any(signal.startswith("title:") for signal in signals)


@pytest.mark.parametrize(
    "title",
    [
        "Ingeniero Senior de Ventas", "Ingeniero/a Senior de Software", "Ingeniero Junior de Machine Learning",
        "Senior Machine Learning Researcher Manager",
        "Formador sénior de aprendizaje automático",
    ],
)
def test_spanish_level_reordering_does_not_widen_the_family(title):
    _score, signals = score_role_family(title, "Desarrollar sistemas.", allowed_terms=ML_FOCUS, vocabulary=AI)
    assert not any(signal.startswith("title:") for signal in signals)


# Live (campaign E15): "Desarrollador/a Backend Java Junior" failed the role match of a Spanish junior profile.
def test_consonant_gender_endings_are_dropped():
    from ultron.core.rules.title_synonyms import normalize_role_title

    assert normalize_role_title("Desarrollador/a Backend Java Junior") == "desarrollador backend java junior"
    assert normalize_role_title("Programador(a) Cobol") == "programador cobol"
    assert normalize_role_title("Développeur/euse Expérimenté/e - Java") == "developpeur experimente java"
    assert normalize_role_title("Stage - Développeur(se) Java") == "stage developpeur java"
    assert normalize_role_title("I/O Engineer") == "i/o engineer"


# Campaign C15: "Junior Full-Stack Engineer" and "FullStack Developer Junior" failed a "full stack" role match.
@pytest.mark.parametrize(("title", "normalized"), [
    ("Junior Full-Stack Engineer", "junior full stack engineer"),
    ("FullStack Developer", "full stack developer"),
    ("Back-End Developer", "backend developer"),
    ("Front End Engineer", "frontend engineer"),
    ("Full-time Backend Developer", "full-time backend developer"),
    ("Backstage Producer", "backstage producer"),
])
def test_compound_spellings_are_unified(title, normalized):
    assert normalize_role_title(title) == normalized


def test_hyphenated_full_stack_title_matches_the_role_family():

    terms = ["full stack engineer", "back end developer"]
    assert score_role_family("Junior Full-Stack Engineer (Python / React)", "", allowed_terms=terms)[0] >= 4
    assert score_role_family("Backend Developer", "", allowed_terms=terms)[0] >= 4


# Codex review of #180: body evidence uses the same compound spellings as the expanded role terms.
def test_body_compound_spellings_still_count_as_evidence():
    body = "You will work as a back end developer and front end engineer."
    assert score_role_family("Software Developer", body, allowed_terms=["back end developer", "front end engineer"])[0] >= 2
