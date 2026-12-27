"""Hints about the language of a posting's text and the languages it asks for."""

import pytest

from ultron.core.rules.posting_language import language_passage, written_language

DUTCH = "Je werkt met het team aan een dashboard voor onze klanten en je bent niet bang van data. Wij zijn een bedrijf. "
GERMAN = "Wir suchen für das Team eine Person, die mit Daten arbeitet und die Kunden berät. Deine Aufgaben und der Weg. "
ENGLISH = "You will work with the team and our clients to build the reports for the business. We are your next home. "


@pytest.mark.parametrize(("text", "code"), [(DUTCH, "nl"), (GERMAN, "de"), (ENGLISH, "en")])
def test_the_language_a_posting_is_written_in(text, code):
    assert written_language(text * 4) == code


def test_a_short_or_unclear_text_has_no_language():
    assert written_language(DUTCH) == "" and written_language("Data Python SQL " * 40) == ""


@pytest.mark.parametrize("text", [
    "Excellent command of Dutch and English.", "Je beheerst Nederlands in woord en geschrift.",
    "Sehr gute Deutschkenntnisse in Wort und Schrift.",
])
def test_the_passage_that_asks_for_another_language_is_quoted(text):
    assert language_passage(ENGLISH + text, {"en"}).endswith(text)


def test_a_market_or_a_known_language_is_no_passage():
    assert language_passage("We grow in the German market and beyond.", {"en"}) == ""
    assert language_passage("Fluent in Spanish and English.", {"en", "es"}) == ""


def test_role_term_caches_return_independent_results():
    from ultron.core.rules.role_matching import role_family_nouns
    from ultron.core.rules.title_synonyms import expand_role_terms

    expand_role_terms(["Data Analyst"]).append("changed")
    role_family_nouns(["Data Analyst"]).add("changed")
    assert "changed" not in expand_role_terms(["Data Analyst"]) and "changed" not in role_family_nouns(["Data Analyst"])


def test_a_cookie_notice_in_another_language_does_not_hide_the_postings_own():
    notice = "We use cookies to offer you the best experience and you can change your choice for the site at any time. " * 5
    posting = "Wij zoeken een analist die met het team werkt en je krijgt bij ons een goede plek voor je werk. " * 8
    assert written_language(notice + posting) == "nl"


def test_spanish_is_not_taken_for_dutch():
    text = "Buscamos una persona de ingeniería en la planta de Valencia para el área de procesos en la que se trabaja. " * 6
    assert written_language(text) == "es"


def test_skills_in_a_language_and_unnamed_languages_are_quoted():
    assert "Dutch" in language_passage("Strong communication skills in Dutch and English", {"en"})
    assert "other European Languages" in language_passage(
        "Excellent English and other European Languages", {"en"})


def test_a_language_menu_is_not_a_requirement():
    assert language_passage("Cambiar idioma Español Francés Inglés Deutsch", {"es", "en"}) == ""


def test_a_list_of_required_languages_is_not_a_menu():
    assert "Dutch" in language_passage("Languages: English, Dutch and German required.", {"en"})
