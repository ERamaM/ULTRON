from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.rules.role_matching import filter_negatives_against_focus
from ultron.core.vocabulary import EMPTY_PACK


def test_default_conflicts_require_a_complete_phrase_or_word():
    negatives = ["team lead", "lead", "end", "control de calidad", "manager"]
    assert filter_negatives_against_focus(negatives, ["Staff Back-end Lead", "Ingeniero de Producto"]) == {
        "team lead", "end", "control de calidad", "manager",
    }


def test_explicit_exclusions_survive_partial_matches_and_only_yield_to_an_exact_target():
    terms = ["t\u00e9cnico de control de calidad", "front-end", "lead", "MANAGER", "Ingeniero de producto"]
    criteria = {
        "target_titles": ["Ingeniero de Producto", "Software Team Lead"],
        "role_focus_terms": ["back-end", "manager"],
        "exclusion_terms": terms,
        "seniority": {"excluded_terms": ["software", "lead"], "preferred_terms": ["lead"]},
    }
    vocabulary = build_title_vocabulary(criteria, vocabulary=EMPTY_PACK)
    assert {term.lower() for term in terms[:-1]} <= set(vocabulary.excluded_terms)
    assert "software" in vocabulary.excluded_terms
    assert "ingeniero de producto" not in vocabulary.excluded_terms
    assert "team lead" not in vocabulary.excluded_terms
