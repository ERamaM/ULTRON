import pytest

from ultron.core.rules.language_requirements import has_required_language_conflict
from ultron.profiles.store import validate_profile


@pytest.mark.parametrize(("body", "conflict"), [
    ("German C1 required.", True),
    ("You must be fluent in English and German (written and spoken).", True),
    ("Fluency in English or German is required.", False),
    ("You must speak French or German.", True),
    ("French, German and English are mandatory.", True),
    ("French and German or English required.", False),
    ("German C1 is not required.", False),
    ("French is a plus but not mandatory.", False),
    ("Nice to have:\nFluent German.", False),
    ("You are fluent in German.", False),
    ("Preferred:\nProficiency in French.", False),
    ("Requirements:\n\u2022 Fluent German required.", True),
    ("No German C1 required.", False),
    ("German customers use English.", False),
    ("You are fluent in English. German is a plus.", False),
    ("Fluent English (mandatory, international working environment).", False),
    ("Required languages: Spanish.", False),
])
def test_language_requirement(body, conflict):
    assert has_required_language_conflict(body, ["en", "es"]) is conflict


@pytest.mark.parametrize("languages", [None, [], "en", ["EN"], ["German"], [1], {"en": True}])
def test_unconfirmed_or_invalid_profile_languages(languages):
    assert not has_required_language_conflict("German C1 required.", languages)
    data = {"slug": "example", "name": "Example", "criteria": {"target_titles": ["Engineer"]}}
    assert not validate_profile(data)
    data["criteria"]["spoken_languages"] = languages
    assert any("criteria.spoken_languages" in error for error in validate_profile(data))


def test_profile_languages_are_known_and_editable():
    from ultron.profiles.edit import EDITABLE
    from ultron.profiles.store import KNOWN_FIELDS

    assert "criteria.spoken_languages" in KNOWN_FIELDS
    assert EDITABLE["criteria.spoken_languages"] == "list"


def test_language_requirement_does_not_read_beyond_the_extractor_limit():
    prefix = "A." * 15_000
    assert not has_required_language_conflict(prefix + "German C1 required.", ["en"])
    assert has_required_language_conflict("German C1 required." + prefix, ["en"])


def test_language_requirement_ignores_a_clause_truncated_at_the_limit():
    clause = "German C1 required"
    prefix = "A" * (30_000 - len(clause) - 1) + "."
    assert not has_required_language_conflict(prefix + clause + " for the Berlin team only.", ["en"])


@pytest.mark.parametrize(("body", "described", "conflict"), [
    ("You are fluent in English and German (written and spoken).", True, True),
    ("You are fluent in English and German (written and spoken).", False, False),
    ("You're fluent in German.", True, True),
    ("You are fluent in English and Spanish.", True, False),
    ("You are fluent in English. German is a plus.", True, False),
    ("German C1 required.", True, True),
    ("You are proficient in French or Spanish.", True, False),
    ("- Fluent in French, English", True, True),  # a bare requirements bullet (A/B session ab-fin6: Deblock)
    ("- Fluent in French, English", False, False),
    ("Fluent in English and Spanish.", True, False),
    ("Fluent in German is a plus.", True, False),
])
def test_requires_other_language_counts_described_hires_only_on_request(body, described, conflict):
    from ultron.core.rules.language_requirements import requires_other_language

    assert requires_other_language(body, {"en", "es"}, described=described) is conflict


def test_other_required_languages_names_each_missing_language_once():
    from ultron.core.rules.language_requirements import language_note, other_required_languages

    body = "Fluent in French, English. You are fluent in German and French."
    assert other_required_languages(body, {"en"}, described=True) == ["french", "german"]
    assert other_required_languages(body, {"en", "fr", "de"}, described=True) == []
    assert language_note(["french"]) == "requires French; profile languages unknown"


@pytest.mark.parametrize(("body", "conflict"), [
    ("Nice to have:\n- Fluent in French", False),
    ("Preferred:\nProficiency in German.", False),
    ("**Bonus:**\n- You are fluent in German.", False),
    ("## Nice to have\n- Fluent in French", False),
    # A required section, or a new heading after the optional one, still counts the bullet.
    ("Requirements:\n- Fluent in French", True),
    ("Requirements:\nProficiency in German.", True),
    ("Nice to have:\n- Kubernetes\nRequirements:\n- Fluent in French", True),
    # An explicit mandatory clause counts in any section.
    ("Preferred:\n- German C1 required.", True),
])
def test_described_bullet_under_an_optional_heading_is_not_required(body, conflict):
    from ultron.core.rules.language_requirements import requires_other_language

    assert requires_other_language(body, {"en"}, described=True) is conflict
