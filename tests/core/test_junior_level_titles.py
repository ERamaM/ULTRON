"""A junior profile reviews unleveled titles and discards titles that name an excluded level."""

from __future__ import annotations

import pytest

from ultron.core.rules.seniority_levels import junior_level_unsure, max_experience_years, targets_junior_level

PREFERRED = ("junior", "jr", "graduate", "entry level")
EXCLUDED = ("senior", "sr", "staff", "principal", "lead", "intern")


def test_targets_junior_level():
    assert targets_junior_level(PREFERRED)
    assert not targets_junior_level(("senior", "staff"))
    # Codex review of #175: a mixed-level profile keeps the experience-based ambiguity.
    assert not targets_junior_level(("junior", "senior"))


@pytest.mark.parametrize(("text", "years"), [
    ("3-5 years of experience", 3),
    ("1+ years of experience; 4+ years of experience preferred", 4),
    ("founded 3 years ago", None),
    ("1.5 years of experience with Python", 1.5),
    ("experiencia de entre 2,5 y 4,75 años", 2.5),
    ("0.5 years of experience", 0.5),
])
def test_max_experience_years(text, years):
    assert max_experience_years(text) == years


# Live (campaign E15): untitled Madrid roles were discarded as "not senior" for a junior profile.
@pytest.mark.parametrize(("title", "body", "expected"), [
    ("Python Developer (Madrid)", "You will build APIs with Django.", True),
    ("Java Developer - Sector textil (Remoto)", "1+ years of experience with Java.", True),
    ("Java Developer", "4+ years of professional experience.", False),
    ("Java Developer", "2+ years of experience with Spring.", False),
    ("Senior Java Developer", "", False),
    ("Développeur Java confirmé H/F", "", False),
    ("Intermediate Backend Engineer", "", False),
    ("Software Engineer II", "", False),
])
def test_junior_level_unsure(title, body, expected):
    assert junior_level_unsure(title, body, PREFERRED, EXCLUDED) is expected


def _evaluate(title, body, *, preferred, excluded):
    from ultron.core.decision.unit import characterize_job, load_allowed_domains
    from ultron.core.models import ExtractedJob

    profile = {"criteria": {
        "role_focus_terms": ["java developer", "python developer", "software engineer"],
        "seniority": {"required": True, "preferred_terms": list(preferred), "excluded_terms": list(excluded)},
        "remote_policy": {"required": "any"}, "location_scope": {"preferred": ["Madrid", "Spain"]},
    }}
    job = ExtractedJob(url="https://example.com/j/1", apply_url="https://example.com/j/1", domain="example.com",
                       title=title, company="Acme", location="Madrid, Spain", body_text=body, remote_text="Hybrid")
    result = characterize_job(job, profile, load_allowed_domains(), allow_outside_ats_allowlist=True,
                              target_regions=("Madrid", "Spain"))
    return result["heuristic_evaluator"]["verdict"]


def test_heuristic_reviews_an_unleveled_title_for_a_junior_profile():
    assert _evaluate("Python Developer", "Build APIs in Madrid.", preferred=PREFERRED, excluded=EXCLUDED) == "unsure"


# Live (campaign E15): "Senior" titles asking 5+ years reached a junior profile's queue as unsure.
def test_heuristic_discards_an_excluded_level_title_for_a_junior_profile():
    body = "6+ years of experience. You own the architecture and mentor others."
    assert _evaluate("Senior Python Developer", body, preferred=PREFERRED, excluded=EXCLUDED) == "discard"


# Campaign C16: unleveled postings whose wording asks for an experienced engineer were shown to a junior profile.
@pytest.mark.parametrize(("title", "body", "expected"), [
    ("Python Developer", "Buscamos un perfil con experiencia sólida en el ecosistema Python.", True),
    ("Payments Backend Engineer", "As a Senior Backend Engineer in the Payments team you will own payouts.", True),
    ("Software Engineer - Pipelines", "Lead architecture and cross-team initiatives, mentor engineers.", True),
    ("Software Engineer", "Proven experience modernising large legacy codebases.", True),
    # Open to juniors despite the wording.
    ("Software Engineer (Ad Tech)", ("Not a senior engineer yet? Apply anyway! Engineers at all levels, from junior "
     "upwards. Proven experience with Unity is a plus."), False),
    ("Backend Developer", "You will receive mentorship and grow with the team.", False),
    # Codex review of #188: a senior colleague is not a requirement; mentoring juniors is.
    ("Python Developer", "You will report to a senior engineer and receive mentorship while building APIs.", False),
    ("Backend Engineer", "Proven experience building APIs. You will mentor junior engineers.", True),
    ("Python Developer", "A proven ability to communicate clearly and work in a team.", False),
    ("Python Developer", "Solid experience with Django is a nice-to-have, not a requirement.", False),
    ("Backend Engineer", ("Proven experience building APIs is required. You will mentor engineers and communicate "
     "with stakeholders at all levels."), True),
])
def test_asks_experienced_level(title, body, expected):
    from ultron.core.rules.seniority_levels import asks_experienced_level

    assert asks_experienced_level(title, body) is expected
    assert junior_level_unsure(title, body, PREFERRED, EXCLUDED) is not expected


# Campaigns C15-C17: no unsure row without an early-career signal fitted a junior profile.
@pytest.mark.parametrize(("title", "body", "expected"), [
    ("Graduate Software Engineer", "Build services.", True),
    ("Product Engineer, New Grad", "", True),
    ("Software Engineer", "We hire engineers at all levels.", True),
    ("Desarrollador Python", "Buscamos perfiles sin experiencia.", True),
    ("Backend Developer", "1 year of experience with Java.", True),
    ("Backend Developer", "1.5 years of experience with Java.", True),
    ("Backend Developer", "Our products have a warranty of 1.0 years.", False),
    ("Backend Engineer", "0-2 years of experience, internships count.", True),
    ("Software Engineer 2027", "Open to new grads finishing a CS degree.", True),
    ("Software Engineer", "Build and ship features end to end with the team.", False),
    ("Full Stack Engineer", "3+ years of experience with React.", False),
    ("Backend Engineer", "A graduate degree in computer science is a plus.", False),
    # Codex review of #192: zero-based ranges in any spelling; a short skill requirement is not the overall one.
    ("Backend Engineer", "0–2 years of experience.", True),
    ("Backend Engineer", "0 - 2 years of experience.", True),
    ("Desarrollador Backend", "Entre 0 a 2 años de experiencia.", True),
    ("Backend Engineer", "0 years of experience required.", True),
    ("Backend Engineer", "0+ years of professional experience.", True),
    ("Backend Engineer", ("University graduates in Computer Science required. Proven experience building APIs. "
     "5 years of professional experience."), False),
    ("Platform Engineer", ("Proven experience leading engineering teams. 5 years of professional experience, "
     "including 1 year of experience with Kubernetes."), False),
    ("Platform Engineer", "5 years of professional experience, including 1 year of experience with Kubernetes.",
     False),
])
def test_shows_early_career_signal(title, body, expected):
    from ultron.core.rules.seniority_levels import shows_early_career_signal

    assert shows_early_career_signal(title, body) is expected


# Campaign C25: unsure rows whose bodies opened the role to every level were dropped for "no early-career signal".
@pytest.mark.parametrize(("title", "body"), [
    ("Linux Devices Software Engineer", "We are hiring at all seniority levels for low-level systems teams."),
    ("Linux Software Engineer - Ubuntu (multiple roles and seniority levels)", ""),
    ("Full-Stack Engineer", "We do not require any formal experience, certifications, or degrees."),
    ("Full-Stack Engineer", "We don't require any formal experience, certifications or degrees."),
])
def test_wording_open_to_every_level_is_an_early_career_signal(title, body):
    from ultron.core.rules.seniority_levels import shows_early_career_signal

    assert shows_early_career_signal(title, body)


# Codex review of #210: ranges joined by "and"/"y" that start at zero stay an early-career signal.
@pytest.mark.parametrize("body", ["between 0 and 1 years of experience", "entre 0 y 1 años de experiencia",
                                  "0-2 years of experience"])
def test_zero_based_ranges_with_any_separator_are_an_early_career_signal(body):
    from ultron.core.rules.seniority_levels import shows_early_career_signal

    assert shows_early_career_signal("Software Engineer", body)


def test_mentoring_across_all_seniority_levels_is_no_invitation():
    # Codex review of #211: the phrase describes the people mentored, not the applicants.
    from ultron.core.rules.seniority_levels import shows_early_career_signal

    body = "Proven experience building production APIs is required. You will mentor engineers across all seniority levels."
    assert not shows_early_career_signal("Backend Engineer", body)


def test_a_waiver_for_one_skill_is_no_invitation():
    # Codex review of #211: a waiver for one technology does not override a general experience requirement.
    from ultron.core.rules.seniority_levels import shows_early_career_signal

    body = "Proven experience building production APIs is required. We do not require any formal experience with Kubernetes."
    assert not shows_early_career_signal("Backend Engineer", body)


# A/B session ab-sc2: French "STAGES - Supply Chain" internships and a "Supply Chain Co-op (Spring 2027)" took rescue
# slots of a profile that excludes interns and students.
@pytest.mark.parametrize("title", [
    "STAGES - Supply Chain & Achats F/H | Janvier 2027",
    "Future Opportunities Supply Chain Co-op (Spring 2027)",
    "Supply Chain Co-op",
])
def test_plural_stage_and_co_op_titles_are_student_levels(title):
    from ultron.core.rules.seniority_levels import names_excluded_student_level

    assert names_excluded_student_level(title, ("intern", "student"))
    assert not names_excluded_student_level(title, ("junior",))


@pytest.mark.parametrize("title", ["Co-op Store Manager", "Stage Manager", "Stages Coordinator, Live Events"])
def test_a_leading_co_op_employer_or_a_stage_occupation_is_no_student_level(title):
    from ultron.core.rules.seniority_levels import names_excluded_student_level

    assert not names_excluded_student_level(title, ("intern", "student"))


@pytest.mark.parametrize("body", [
    "This is not an entry-level position. You need 5+ years of experience.",
    "This is not an entry level position. Proven experience building APIs is required.",
    "Entry-level applicants will not be considered. Proven experience building APIs is required.",
    "We do not consider recent graduates. Proven production experience is required.",
    "This is not an entry-level position; one year of experience with Kubernetes.",
])
def test_negated_early_career_phrases_do_not_override_experience(body):
    from ultron.core.rules.seniority_levels import asks_experienced_level, shows_early_career_signal

    assert asks_experienced_level("Backend Engineer", body)
    assert not shows_early_career_signal("Backend Engineer", body)


@pytest.mark.parametrize("body", [
    "We are not hiring managers. Entry-level candidates are welcome.",
    "No experience required. Work with a staff engineer.",
    "You need 5+ years for advanced work. We also hire engineers at all levels.",
    "This team hires not only entry-level applicants, but also more experienced candidates.",
])
def test_real_early_career_welcomes_are_still_positive(body):
    from ultron.core.rules.seniority_levels import asks_experienced_level, shows_early_career_signal

    assert not asks_experienced_level("Backend Engineer", body)
    assert shows_early_career_signal("Backend Engineer", body)
