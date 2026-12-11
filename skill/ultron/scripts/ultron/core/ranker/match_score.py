"""Deterministic, explainable profile-match scoring (score-v5)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from ultron.core.models import ExtractedJob
from ultron.core.ranker.contradictions import (
    evidence_covers_source,
    explicitly_contradicts,
)
from ultron.core.ranker.profile_terms import ProfileTermHits, exclusion_lists_configured
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.hard_filters_data import DISALLOWED_REMOTE_TERMS, ONSITE_TERMS
from ultron.core.rules.seniority_levels import names_level_below_profile
from ultron.core.rules.term_matching import find_terms

DimensionState = Literal["matched", "missing", "unknown", "not_required", "penalized"]
MatchBand = Literal["strong", "good", "borderline", "ineligible"]
SCORE_VERSION = "score-v5"


class MatchDimension(BaseModel):
    """Single scored dimension contributing to an overall ``MatchScore``.

    ``strength`` is the share of ``weight`` a matched dimension earns: 1 on direct evidence, less on indirect.
    """
    state: DimensionState
    evidence: str = ""
    weight: int = 0
    strength: float = 1.0


class MatchScore(BaseModel):
    """Profile match score (0–100) with band, dimension breakdown, and explanations."""
    value: int = Field(ge=0, le=100)
    band: MatchBand
    version: str = SCORE_VERSION
    dimensions: dict[str, MatchDimension]
    matched_requirements: list[str] = Field(default_factory=list)
    missing_requirements: list[str] = Field(default_factory=list)
    uncertain_requirements: list[str] = Field(default_factory=list)
    hard_incompatibilities: list[str] = Field(default_factory=list)


_WEIGHTS = {"role": 35, "seniority": 15, "remote": 15, "eligibility": 25, "open_status": 10, "exclusions": 20}
_SENIOR_PREFERENCES = {"senior", "sr", "sr.", "staff", "principal", "lead", "distinguished"}
# A matched dimension earns this share of its weight on indirect evidence: a level read from the body (required
# years) rather than named in the title, and a row eligibility of ``high`` rather than ``confirmed``. Campaigns
# C24, C26 and C27 showed 41 of 52, 31 of 46 and 16 of 16 rows at 100, so the score did not order the shortlist.
# Replayed on the labelled runs C25 to C27, the graded score ranks more judge-valid rows above uncertain ones
# with the same rows; a role term in the title was tried too and ranked worse.
_INDIRECT_STRENGTH = {"seniority": 0.7, "eligibility": 0.85}
# The band one step lower: a title naming an early-career level below the profile's preferred one
# (``_below_profile_band``) and a stale posting (``core.ranker.final_rows``) drop to it.
LOWER_BAND: dict[str, MatchBand] = {"strong": "good", "good": "borderline"}


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def _dimension(
    *,
    name: str,
    value: bool | None,
    evidence: str,
    required: bool,
    weight: int,
    contradiction_allowed: bool,
    role_terms: tuple[str, ...] = (),
    source: ExtractedJob | None = None,
) -> MatchDimension:
    if not required:
        return MatchDimension(state="not_required", evidence=evidence, weight=0)
    if value is True:
        return MatchDimension(state="matched", evidence=evidence, weight=weight)
    if (
        value is False
        and contradiction_allowed
        and evidence_covers_source(name, evidence, source)
        and explicitly_contradicts(name, evidence, role_terms=role_terms)
    ):
        return MatchDimension(state="missing", evidence=evidence, weight=weight)
    return MatchDimension(state="unknown", evidence=evidence, weight=weight)


def compute_match_score(
    evaluation: Any,
    criteria: dict[str, Any] | None,
    *,
    source: ExtractedJob | None,
    term_hits: ProfileTermHits | None = None,
    eligibility: str | None = None,
) -> MatchScore:
    """Score an evaluation without inventing evidence or compensating hard failures.

    ``eligibility`` is the row's resolved result and determines the eligibility dimension's state and grade.
    When it is absent, use the evaluator's rating.
    """

    criteria = dict(criteria or {})
    seniority = criteria.get("seniority") if isinstance(criteria.get("seniority"), dict) else {}
    location_scope = criteria.get("location_scope") if isinstance(criteria.get("location_scope"), dict) else {}
    seniority_required = bool(seniority.get("required", False))
    preferred = seniority.get("preferred_terms")
    senior_contradiction_allowed = (
        isinstance(preferred, (list, tuple))
        and bool(preferred)
        and all(isinstance(term, str) and term.strip().lower() in _SENIOR_PREFERENCES for term in preferred)
    )
    remote_required = is_remote_required(criteria)
    eligibility_required = bool(location_scope.get("preferred"))
    role_sources = (criteria.get("role_focus_terms"), criteria.get("target_titles"))
    role_terms = (
        tuple(term for source in role_sources if source for term in source)
        if all(source is None or isinstance(source, (list, tuple)) for source in role_sources)
        else ()
    )

    resolved_eligibility = eligibility if eligibility is not None else _field(evaluation, "eligibility")
    closed_confirmed = _field(evaluation, "discard_category") == "closed_or_invalid"
    contradiction_allowed = _field(evaluation, "verdict") != "unsure"
    dimensions = {
        "role": _dimension(
            name="role",
            value=_field(evaluation, "is_allowed_family"),
            evidence=str(_field(evaluation, "role_evidence", "") or ""),
            required=True,
            weight=_WEIGHTS["role"],
            contradiction_allowed=contradiction_allowed,
            role_terms=role_terms,
            source=source,
        ),
        "seniority": _dimension(
            name="seniority",
            value=_field(evaluation, "is_senior"),
            evidence=str(_field(evaluation, "seniority_evidence", "") or ""),
            required=seniority_required,
            weight=_WEIGHTS["seniority"],
            contradiction_allowed=contradiction_allowed and senior_contradiction_allowed,
            source=source,
        ),
        "remote": _dimension(
            name="remote",
            value=_field(evaluation, "is_full_remote"),
            evidence=str(_field(evaluation, "remote_evidence", "") or ""),
            required=remote_required,
            weight=_WEIGHTS["remote"],
            contradiction_allowed=contradiction_allowed,
            source=source,
        ),
        "eligibility": _dimension(
            name="eligibility",
            value=True if resolved_eligibility in {"confirmed", "high"} else None,
            evidence=str(_field(evaluation, "eligibility_evidence", "") or ""),
            required=eligibility_required,
            weight=_WEIGHTS["eligibility"],
            contradiction_allowed=contradiction_allowed,
            source=source,
        ),
        "open_status": _dimension(
            name="open_status",
            value=(False if closed_confirmed else True if _field(evaluation, "open_status_ok") is True else None),
            evidence=str(_field(evaluation, "open_status_evidence", "") or ""),
            required=True,
            weight=_WEIGHTS["open_status"],
            contradiction_allowed=contradiction_allowed,
            source=source,
        ),
    }

    exclusions_required = exclusion_lists_configured(criteria)
    dimensions["exclusions"] = MatchDimension(
        state=(
            "not_required"
            if not exclusions_required
            else "unknown"
            if term_hits is None
            else "penalized"
            if term_hits.penalties
            else "matched"
        ),
        evidence="; ".join(term_hits.penalties) if term_hits else "",
        weight=_WEIGHTS["exclusions"] if exclusions_required else 0,
    )
    if term_hits is not None:
        onsite = source is None or bool(
            find_terms(
                "\n".join((source.remote_text, source.location, source.body_text)),
                ONSITE_TERMS | DISALLOWED_REMOTE_TERMS,
            )
        )
        if (
            dimensions["remote"].state == "unknown"
            and term_hits.remote_positive
            and not term_hits.remote_negative
            and not onsite
        ):
            dimensions["remote"].state = "matched"
            dimensions["remote"].evidence = "Remote keywords: " + ", ".join(term_hits.remote_positive)
        if term_hits.location_eligibility:
            dimensions["eligibility"].evidence += " | Location keywords: " + ", ".join(term_hits.location_eligibility)

    _grade_evidence(dimensions, resolved_eligibility, source, preferred)
    matched = [name for name, item in dimensions.items() if item.state == "matched"]
    missing = [name for name, item in dimensions.items() if item.state in {"missing", "penalized"}]
    uncertain = [name for name, item in dimensions.items() if item.state == "unknown"]
    hard_codes = [f"{name}_incompatible" for name, item in dimensions.items() if item.state == "missing"]
    total_weight = sum(item.weight for item in dimensions.values())
    # The band reads only the states, so graded evidence orders rows within a band and never moves one across.
    states_value = _value(dimensions, total_weight, graded=False)
    value = _value(dimensions, total_weight, graded=True)
    if hard_codes:
        value = 0
        band: MatchBand = "ineligible"
    elif states_value >= 85:
        band = "strong"
    elif states_value >= 70:
        band = "good"
    else:
        band = "borderline"
    band = _below_profile_band(band, dimensions["seniority"], source, preferred)
    return MatchScore(
        value=value,
        band=band,
        dimensions=dimensions,
        matched_requirements=matched,
        missing_requirements=missing,
        uncertain_requirements=uncertain,
        hard_incompatibilities=hard_codes,
    )


def _value(dimensions: dict[str, MatchDimension], total_weight: int, *, graded: bool) -> int:
    """The 0-100 value: a matched dimension earns its weight (times its strength when ``graded``), unknown half."""
    if not total_weight:
        return 50
    earned = sum(
        item.weight * (item.strength if graded else 1.0) if item.state == "matched"
        else item.weight * 0.5 if item.state == "unknown" else 0
        for item in dimensions.values()
    )
    return round(100 * earned / total_weight)


def _below_profile_band(band: MatchBand, seniority: MatchDimension, source: ExtractedJob | None,
                        preferred: Any) -> MatchBand:
    """``band`` one step lower when the title names an early-career level below the profile's preferred levels
    (``names_level_below_profile``), noted in the seniority evidence.

    The level counts even when the profile does not require it (``seniority.required: false``): A/B session fs2
    ranked "Software Engineer, New Grad - Frontend" strong in the top 25 of a mid-level profile. The score is kept,
    so the row still ranks by it within its new band.
    """
    terms = [term for term in preferred if isinstance(term, str)] if isinstance(preferred, (list, tuple)) else []
    if band not in LOWER_BAND or source is None or not names_level_below_profile(source.title, terms):
        return band
    note = "Title names an early-career level below the profile's preferred level"
    seniority.evidence = f"{seniority.evidence} | {note}" if seniority.evidence else note
    return LOWER_BAND[band]


def _grade_evidence(
    dimensions: dict[str, MatchDimension], eligibility: Any, source: ExtractedJob | None, preferred: Any,
) -> None:
    """Lower the strength of a matched seniority or eligibility resting on indirect evidence (``_INDIRECT_STRENGTH``).

    Without a title or preferred level terms the seniority is not graded: there is nothing to compare.
    """
    title = source.title if source is not None else ""
    terms = [term for term in preferred if isinstance(term, str)] if isinstance(preferred, (list, tuple)) else []
    if dimensions["seniority"].state == "matched" and title and terms and not find_terms(title, terms):
        dimensions["seniority"].strength = _INDIRECT_STRENGTH["seniority"]
    if dimensions["eligibility"].state == "matched" and eligibility != "confirmed":
        dimensions["eligibility"].strength = _INDIRECT_STRENGTH["eligibility"]


__all__ = ["LOWER_BAND", "SCORE_VERSION", "MatchDimension", "MatchScore", "compute_match_score"]
