"""Titles naming a level below senior fail a senior-only profile (session ab-bk1)."""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from ultron.core.decision.heuristics import HeuristicConfig, HeuristicEvaluator
from ultron.core.models import ExtractedJob
from ultron.core.rules.seniority_levels import names_below_senior_level
from ultron.stages.filter import names_excluded_level

PROFILE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "fixtures" / "profiles" / "backend-latam.yaml").read_text(encoding="utf-8")
)
SENIOR = ("senior", "sr.", "staff", "principal")
BODY = "Fully remote role across Latin America. Build backend APIs in PostgreSQL. Applications open."


def _evaluate(title: str) -> str:
    evaluator = HeuristicEvaluator(HeuristicConfig(
        role_focus_terms=("backend engineer", "backend developer"), search_profile_snapshot=copy.deepcopy(PROFILE)))
    job = ExtractedJob(apply_url="https://boards.greenhouse.io/acme/jobs/1", domain="boards.greenhouse.io",
                       title=title, company="Acme", location="Remote - LATAM", remote_text="Remote - LATAM",
                       body_text=BODY)
    evaluation = evaluator.evaluate(job)
    return evaluation.discard_reason or evaluation.verdict


@pytest.mark.parametrize("title", [
    "Semi Senior Backend Engineer",
    "Intermediate Backend Engineer",
    "Associate Backend Engineer",
    "Mid-level Backend Engineer",
    "Backend Engineer Pleno",
])
def test_below_senior_titles_are_discarded_for_a_senior_profile(title):
    assert names_below_senior_level(title, SENIOR)
    assert _evaluate(title) == "seniority_not_senior"
    assert names_excluded_level(title, PROFILE["criteria"])


@pytest.mark.parametrize("title", [
    "Senior Backend Engineer",
    "Associate Director, Backend Engineering",
    "Senior Associate, Backend Platform",
    "Middleware Backend Engineer",
    "Desenvolvedor Backend Pleno/Sênior",
    "Backend Developer Semi Senior / Senior",
    "Senior Compiler Engineer, Intermediate Representation",
])
def test_senior_and_management_associate_titles_are_not_below_senior(title):
    assert not names_below_senior_level(title, SENIOR)


def test_profiles_that_also_target_mid_levels_keep_them():
    assert not names_below_senior_level("Intermediate Backend Engineer", ("mid", "senior"))
    assert not names_below_senior_level("Intermediate Backend Engineer", ())
    criteria = copy.deepcopy(PROFILE["criteria"])
    criteria["seniority"]["required"] = False
    assert not names_excluded_level("Intermediate Backend Engineer", criteria)


def test_a_below_senior_level_the_profile_prefers_is_not_vetoed():
    # Codex review of #265: "pleno, senior" asks for pleno roles too.
    assert not names_below_senior_level("Backend Engineer Pleno", ("pleno", "senior"))
    assert not names_below_senior_level("Associate Backend Engineer", ("associate", "senior"))
    assert names_below_senior_level("Intermediate Backend Engineer", ("pleno", "senior"))
