"""The comparison of a CV with one posting."""

from datetime import date

import pytest

from ultron.core.rules.role_matching import shared_role_nouns
from ultron.cv import extract, job_fit

TODAY = date(2026, 12, 1)
CV = """# Sample Person

## Experience
Data Analyst, Acme
Jan 2025 - Present
- Dashboards in Tableau with SQL

Analyst, Old Company
Jan 2015 - Dec 2016
- Reports in Excel and Looker

## Skills
SQL, Tableau, Excel, Looker, A/B testing
"""
PROFILE = {"criteria": {"specialties": ["Tableau", "cohort analysis"]}}
FILL = "The team is friendly and the office is bright. " * 6


@pytest.fixture
def facts():
    return job_fit.cv_facts(CV, PROFILE, today=TODAY)


def test_the_facts_join_the_profile_and_the_cv(facts):
    assert {"Tableau", "cohort analysis", "SQL", "A/B testing"} <= set(facts.skills)
    assert "testing" not in {skill.casefold() for skill in facts.skills}
    assert {"SQL", "Tableau"} <= facts.recent and "Looker" not in facts.recent
    assert 3.5 <= facts.years <= 4.5


def test_shared_and_missing_skills_and_years_are_named(facts):
    fit = job_fit.job_fit(facts, FILL + "SQL is required. Python is required. At least 8 years of experience.")
    assert fit.has == ("SQL",) and fit.lacks == ("Python",) and fit.years_short == 4
    better = job_fit.job_fit(facts, FILL + "SQL and Tableau are required.")
    assert better.score > fit.score and better.years_short == 0


def test_one_of_several_alternatives_is_enough(facts):
    fit = job_fit.job_fit(facts, FILL + "Tableau or Snowflake required.")
    assert fit.has == ("Tableau",) and fit.lacks == ()


def test_everyday_words_are_not_skills(facts):
    fit = job_fit.job_fit(facts, FILL + "You excel at your work, react fast, go far and rest well.")
    assert fit.has == () and fit.lacks == ()


def test_a_recent_skill_counts_more_than_an_old_one(facts):
    assert job_fit.job_fit(facts, FILL + "Uses Tableau.").score > job_fit.job_fit(facts, FILL + "Uses Looker.").score


def test_a_short_text_is_not_compared(facts):
    assert job_fit.job_fit(facts, "SQL") is None


def test_the_cv_of_the_profile_is_read_or_its_problem_named(tmp_path, monkeypatch):
    path = tmp_path / "cv.md"
    path.write_text(CV, encoding="utf-8")
    facts, status = job_fit.profile_cv({**PROFILE, "source_cv": str(path)})
    assert status == "used" and "SQL" in facts.skills
    assert job_fit.profile_cv(PROFILE) == (None, "none")
    assert job_fit.profile_cv({"source_cv": str(tmp_path / "gone.md")}) == (None, "not_found")

    def fail(error):
        def read(_path):
            raise error
        return read

    monkeypatch.setattr(extract, "extract_cv", fail(extract.CvExtractionError("x", code="timeout")))
    assert job_fit.profile_cv({"source_cv": str(path)}) == (None, "timeout")
    monkeypatch.setattr(extract, "extract_cv", fail(PermissionError()))
    assert job_fit.profile_cv({"source_cv": str(path)}) == (None, "unreadable")


def test_only_a_noun_of_several_role_terms_is_shared():
    assert shared_role_nouns(["Data Analyst", "Product Analyst", "Reporting Specialist"]) == ("analyst",)


def test_the_spelling_of_a_skill_does_not_change_the_fit():
    text = FILL + "SQL and Python are required."
    fits = [job_fit.job_fit(job_fit.CvFacts((name,), frozenset({name}), 0.0), text) for name in ("SQL", "sql")]
    assert fits[0].score == fits[1].score and [len(fit.has) for fit in fits] == [1, 1]


def test_a_skill_also_required_on_its_own_is_still_missing(facts):
    fit = job_fit.job_fit(facts, FILL + "Tableau or Python preferred. Python required for automation.")
    assert fit.lacks == ("Python",)


@pytest.mark.parametrize("text", ["## Education\nMSc\n\n## Skills\nSQL", "## Experience\nAnalyst at Acme\n\n## Skills\nSQL", ""])
def test_a_cv_without_dated_jobs_is_still_compared(text):
    facts = job_fit.cv_facts(text, PROFILE, today=TODAY)
    assert facts.years == 0 and facts.recent == set(facts.skills)
    assert job_fit.job_fit(facts, FILL + "Tableau. 5 years of experience.").years_short == 0
