from __future__ import annotations

import pytest

from ultron.cover_letter.builder import render_cover_letter_markdown
from ultron.cover_letter.draft import CoverLetterDocument, parse_markdown_cover_letter


@pytest.mark.parametrize(("opening", "paragraphs", "closing"), [
    ("I am applying for this position.", ["I built dependable services."], "Thank you for your time."),
    ("I am applying for this position.", ["I built dependable services."], ""),
    ("", ["I built dependable services."], "Thank you for your time."),
    ("", ["I built dependable services.", "I worked with design."], ""),
    ("", [], "Thank you for your time."),
])
@pytest.mark.parametrize("signoff", ["", "With appreciation"])
def test_exported_markdown_preserves_optional_sections(opening, paragraphs, closing, signoff):
    document = CoverLetterDocument(
        candidate_name="Example Applicant", salutation="Dear Hiring Team", opening=opening,
        paragraphs=paragraphs, highlights=["Kept services reliable"], closing=closing, signoff=signoff,
    )

    markdown = render_cover_letter_markdown(document)

    assert parse_markdown_cover_letter(markdown) == document
    assert markdown.count("I built dependable services.") == int("I built dependable services." in paragraphs)


def test_plain_markdown_recovers_signature_name():
    document = parse_markdown_cover_letter(
        "Dear Team,\n\nI built reliable services.\n\nBest regards,\nExample Applicant\n"
    )

    assert document.candidate_name == "Example Applicant"
    assert document.signoff == "Best regards,"
    assert document.opening == "I built reliable services."
    assert document.closing == ""


def test_frontmatter_name_takes_precedence_over_the_signature():
    document = parse_markdown_cover_letter(
        "---\ncandidate_name: Preferred Name\n---\n\nI built reliable services.\n\nRegards,\nOther Name\n"
    )

    assert document.candidate_name == "Preferred Name"
    assert document.opening == "I built reliable services."


def test_exported_markdown_keeps_prose_that_resembles_a_salutation_or_signoff():
    document = CoverLetterDocument(paragraphs=["Dear colleagues,", "Regards to the previous discussion."])

    assert parse_markdown_cover_letter(render_cover_letter_markdown(document)) == document


def test_edits_to_visible_salutation_and_signoff_replace_exported_values():
    document = CoverLetterDocument(
        candidate_name="Example Applicant", salutation="Dear Hiring Team,", opening="I am applying.",
        closing="Thank you for your time.", signoff="Best regards,",
    )
    markdown = render_cover_letter_markdown(document)
    frontmatter, divider, visible_body = markdown.partition("\n---\n")
    edited = visible_body.replace("Dear Hiring Team,", "Good morning Alex").replace("Best regards,", "Thank you")

    parsed = parse_markdown_cover_letter(frontmatter + divider + edited)

    assert parsed.salutation == "Good morning Alex"
    assert parsed.signoff == "Thank you"
    assert parsed.candidate_name == document.candidate_name
    assert parsed.opening == document.opening
    assert parsed.closing == document.closing
    assert parsed.paragraphs == []


def test_removing_the_visible_salutation_does_not_consume_the_opening():
    document = CoverLetterDocument(salutation="Hello Alex,", opening="I am applying.")
    markdown = render_cover_letter_markdown(document)
    edited = markdown.replace("<!-- ultron:salutation -->\nHello Alex,\n\n", "")

    parsed = parse_markdown_cover_letter(edited)

    assert parsed.salutation == ""
    assert parsed.opening == document.opening
