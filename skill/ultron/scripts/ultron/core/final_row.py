"""Final-row assembly, ported literally from MARK III ``pipeline/evaluation.py``.

``resolve_geo_defaults`` and ``_assemble_final_row`` keep eligibility distinct from work mode
for profiles that accept on-site and hybrid jobs.
``prepare_geography``, ``target_regions`` and ``fallback_fit_signals`` hold the caller-side
computation that MARK III performs in ``pipeline/verification_gates.py::apply_pending_evaluation_gates``
and ``pipeline/engine.py::_profile_matching_policy`` (same expressions, no run object).
"""

from __future__ import annotations

import re
from typing import Any

from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.models import (
    COMPANY_NOT_FOUND,
    LOCATION_NOT_SHOWN,
    TITLE_NOT_FOUND,
    CandidateUrl,
    ExtractedJob,
    FinalRow,
    GeoScope,
)
from ultron.core.ranker.match_score import compute_match_score
from ultron.core.ranker.profile_terms import collect_profile_term_hits
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.eligibility_evidence import drop_company_presence, is_company_presence
from ultron.core.rules.geo_eu import home_locality_signal_terms
from ultron.core.rules.geography import (
    GeoAssessment,
    assess_geography,
    body_states_open_eligibility,
    build_geo_body_excerpt,
    listed_countries,
    location_scope,
    open_region_includes,
    other_country_restriction,
    profile_home_countries,
    scoped_eligibility_terms,
    scoped_posting_eligibility,
)
from ultron.core.rules.hard_filters import (
    classify_remote_policy,
    is_full_remote_only,
    location_excluded,
)
from ultron.core.rules.structured_places import home_locality_evidence


def resolve_geo_defaults(
    remote_policy: str | None, eligibility: str | None, *, geo: GeoScope = "eu", remote_required: bool = True
) -> tuple[str, str]:
    """Fill geo fields from each other without inventing EMEA eligibility.

    Outside a European scope nothing is inferred: a missing field is ``"unknown"``.
    When ``remote_required`` is False, eligibility never implies a remote policy.
    """
    if geo != "eu":
        return remote_policy or "unknown", eligibility or "unknown"
    if remote_policy is None and eligibility is not None and remote_required:
        if eligibility == "confirmed":
            remote_policy = "remote_spain"
        elif eligibility == "high":
            remote_policy = "remote_eu"
        elif eligibility == "unknown":
            remote_policy = "unknown"
        else:
            remote_policy = "remote_emea"
    if eligibility is None and remote_policy is not None:
        if remote_policy == "remote_spain":
            eligibility = "confirmed"
        elif remote_policy in {"remote_eu", "remote_europe"}:
            eligibility = "high"
        elif remote_policy == "unknown":
            eligibility = "unknown"
        else:
            eligibility = "medium"
    if remote_policy is None and eligibility is None:
        remote_policy, eligibility = "unknown", "unknown"
    elif remote_policy is None:
        remote_policy = "unknown"
    elif eligibility is None:
        eligibility = "unknown"
    return remote_policy, eligibility


def vacancy_date_label(job: ExtractedJob) -> str:
    """Summarize source date evidence without treating updates as publications."""
    if job.posting_date and job.posting_date_verified:
        return f"Published {job.posting_date}"
    if job.updated_at:
        return f"Updated {job.updated_at}"
    if job.posting_date:
        return f"Unverified date {job.posting_date}"
    return "Publication date unknown"


# Eligibility levels from the strongest down; "unknown" is no judgement and never caps another level.
_ELIGIBILITY_ORDER = ("confirmed", "high", "medium")


def _cap_aggregator_eligibility(extracted: ExtractedJob, evaluation: Any, eligibility: str | None) -> str | None:
    """``eligibility`` capped for a posting whose only place evidence is a job aggregator's.

    An aggregator's location field (a country list on a Himalayas listing) is neither the employer's page nor
    structured applicant locations, yet the rules read it as confirmed eligibility. With an agent verdict the
    level is lowered to the agent's: the finance runs of 2026-12-10 ranked Deblock's and CapsLock's thin Himalayas
    rows first as "confirmed" with match score 100 after the agent had judged them "high". Without one it is at
    most ``high``, the level of indirect evidence: in A/B session fs1, unjudged Himalayas rows were "confirmed" at
    100 from the country list alone and held most of the top 10.
    """
    if (
        eligibility not in _ELIGIBILITY_ORDER
        or extracted.applicant_locations
        or not is_aggregator_host(extracted.domain)
    ):
        return eligibility
    agent = getattr(evaluation, "eligibility", None)
    if getattr(evaluation, "evaluation_source", None) != "agent":
        cap = "high"
    elif agent in _ELIGIBILITY_ORDER:
        cap = agent
    else:
        return eligibility
    return cap if _ELIGIBILITY_ORDER.index(cap) > _ELIGIBILITY_ORDER.index(eligibility) else eligibility


def _without_presence_evidence(evaluation: Any) -> Any:
    """``evaluation`` without the eligibility its heuristic read from a company-presence sentence.

    The heuristic rates eligibility from the first sentence naming a place of the profile, which may be the company
    blurb ("we have a presence in ... France"): that rating and quote are dropped, so the row's eligibility comes
    from its location statements. The agent's own rating is kept: it read the whole posting.
    """
    if getattr(evaluation, "evaluation_source", None) == "agent" or not is_company_presence(
            getattr(evaluation, "eligibility_evidence", "") or ""):
        return evaluation
    return evaluation.model_copy(update={"eligibility": None, "eligibility_evidence": ""})


def _assemble_final_row(
    extracted: ExtractedJob,
    evaluation: Any,
    *,
    heur_remote_policy: str | None,
    heur_eligibility: str | None,
    geo_red_flags: bool,
    geo_risk_note: str,
    candidate: CandidateUrl,
    fallback_fit_signals: list[str] | None = None,
    profile_criteria: dict[str, Any] | None = None,
    geo: GeoScope = "eu",
    salary: str = "",
) -> FinalRow:
    """Build a kept FinalRow: fill geo defaults, assemble eligibility evidence, map source fields."""
    remote_required = is_remote_required(profile_criteria)
    evaluation = _without_presence_evidence(evaluation)
    remote_policy = heur_remote_policy
    eligibility = heur_eligibility
    home_locality = ""
    if eligibility is None and geo == "eu" and not remote_required and not (geo_red_flags or geo_risk_note):
        home_countries = profile_home_countries(profile_criteria)
        home_locality = home_locality_evidence(
            extracted.location, extracted.remote_text, home_countries,
            localities=home_locality_signal_terms(home_countries),
            include_city_table=not is_full_remote_only(
                f"{extracted.location}\n{extracted.remote_text}", extracted.body_text, extracted.title,
            ),
        )
        if home_locality:
            eligibility = "confirmed"
    if eligibility is None and evaluation.eligibility is not None and not geo_red_flags:  # noqa: SIM102 - literal port
        # LLM can only fill gaps when geo heuristics do not indicate a conflict.
        if (
            remote_policy is not None
            or evaluation.eligibility == "medium"
            or not remote_required
            or getattr(evaluation, "evaluation_source", None) == "agent"
        ):
            eligibility = evaluation.eligibility

    eligibility = _cap_aggregator_eligibility(extracted, evaluation, eligibility)
    remote_policy, eligibility = resolve_geo_defaults(
        remote_policy, eligibility, geo=geo, remote_required=remote_required
    )
    eligibility_evidence_parts = [
        part
        for part in (
            home_locality or evaluation.eligibility_evidence or extracted.remote_text or extracted.location,
            geo_risk_note,
            _applicant_location_evidence(extracted, profile_criteria),
        )
        if part
    ]
    eligibility_evidence = " | ".join(dict.fromkeys(eligibility_evidence_parts))

    score = (
        compute_match_score(
            evaluation,
            profile_criteria,
            source=extracted,
            term_hits=collect_profile_term_hits(extracted, profile_criteria),
            eligibility=eligibility,
        )
        if profile_criteria is not None
        else None
    )
    return FinalRow(
        title=extracted.title or TITLE_NOT_FOUND,
        company=extracted.company or COMPANY_NOT_FOUND,
        apply_url=candidate.application_url or extracted.apply_url,  # a link its source asks to keep unchanged
        posting_url=extracted.apply_url if candidate.application_url else "",
        location=extracted.location or LOCATION_NOT_SHOWN,
        remote_policy=remote_policy,
        eligibility=eligibility,
        eligibility_evidence=eligibility_evidence,
        fit_signals=(evaluation.fit_signals or fallback_fit_signals or [])[:3],
        freshness=vacancy_date_label(extracted),
        salary=salary,
        published_at=extracted.posting_date if extracted.posting_date_verified else None,
        updated_at=extracted.updated_at,
        unverified_date=extracted.posting_date if not extracted.posting_date_verified else None,
        evaluation_verdict=evaluation.verdict,
        priority=evaluation.priority,
        source_type=candidate.source_type or "unknown",
        source_key=candidate.source_key or candidate.query_id,
        source_label=candidate.source_label or candidate.query or "Unknown source",
        listing_url=candidate.listing_url,
        unverified_employer=candidate.unverified_employer,
        provider_job_key=candidate.provider_job_key,
        match_score=score.value if score else None,
        match_band=score.band if score else None,
        score_version=score.version if score else "",
        match_dimensions=(
            {name: dimension.model_dump(mode="json") for name, dimension in score.dimensions.items()} if score else {}
        ),
        matched_requirements=score.matched_requirements if score else [],
        missing_requirements=score.missing_requirements if score else [],
        uncertain_requirements=score.uncertain_requirements if score else [],
    )


_REMOTE_LOCATION_LINE = re.compile(r"^[ \t]*location:[ \t]*(remote[^\r\n]*)", re.IGNORECASE | re.MULTILINE)


def _applicant_location_evidence(extracted: ExtractedJob, criteria: dict[str, Any] | None) -> str:
    locations = extracted.applicant_locations
    if not locations:
        return ""
    display_locations = locations if len(locations) <= 1000 else f"{locations[:997]}..."
    limited = other_country_restriction(locations, "", criteria, body_lifts=False)
    location_line = _REMOTE_LOCATION_LINE.search(extracted.body_text)
    role_scope = f"This role can be based {location_line[1]}.\n" if location_line else ""
    if (
        limited
        and not any(open_region_includes(criteria, country) for country in listed_countries(locations))
        and body_states_open_eligibility(role_scope + extracted.body_text, criteria)
    ):
        return (
            f"Location evidence conflicts: structured applicant locations list {display_locations}, "
            "but the description indicates broader eligibility"
        )
    return f"Structured applicant locations: {display_locations}"


assemble_final_row = _assemble_final_row


def target_regions(criteria: dict[str, Any]) -> list[str]:
    """MARK III ``_profile_matching_policy``: preferred regions of ``location_scope``."""
    location_scope = criteria.get("location_scope")
    return list(location_scope.get("preferred") or []) if isinstance(location_scope, dict) else []


def fallback_fit_signals(criteria: dict[str, Any]) -> list[str]:
    """MARK III caller expression: ``criteria.fallback_fit_signals`` or the role focus terms, first three."""
    return list(criteria.get("fallback_fit_signals") or criteria.get("role_focus_terms") or [])[:3]


def prepare_geography(
    extracted: ExtractedJob, criteria: dict[str, Any], *, recall_active: bool = False, geo: GeoScope = "eu"
) -> tuple[GeoAssessment, str, str | None]:
    """Post-evaluation geography gate (MARK III ``apply_pending_evaluation_gates``).

    Returns ``(geography, geo_risk_note, discard_reason)``. European scope: a geo conflict
    discards the role (``non_eu_remote``) unless recall mode softens it into a
    ``geo_risk_non_eu`` note. Other scopes: no European rules; only the profile's
    ``location_scope.excluded_terms`` discard (``location_excluded``).
    """
    # A sentence about where the company is present ("we have a presence in ... Spain") says nothing of this job.
    extracted = extracted.model_copy(update={"body_text": drop_company_presence(extracted.body_text)})
    if geo != "eu":
        return _scoped_geography(extracted, criteria, geo)
    geography = assess_geography(
        location=extracted.location,
        remote_text=extracted.remote_text,
        body_text=extracted.body_text,
        target_regions=target_regions(criteria),
        home_countries=profile_home_countries(criteria),
        title=extracted.title,
    )
    geo_risk_note = ""
    if geography.conflict:
        if recall_active:
            geo_risk_note = "geo_risk_non_eu"
        else:
            return geography, geo_risk_note, "non_eu_remote"
    return geography, geo_risk_note, None


def _scoped_geography(
    extracted: ExtractedJob, criteria: dict[str, Any], geo: GeoScope
) -> tuple[GeoAssessment, str, str | None]:
    scope = location_scope({"criteria": criteria})
    geo_text = f"{extracted.location}\n{extracted.remote_text}\n{build_geo_body_excerpt(extracted.body_text)}"
    geography = GeoAssessment(
        european_scope=False,
        red_flags=False,
        remote_policy=classify_remote_policy(
            geo_text, geo, remote_text=extracted.remote_text, body_text=extracted.body_text, title=extracted.title,
            home_countries=profile_home_countries(criteria),
        ),
        eligibility=scoped_posting_eligibility(
            extracted.location, extracted.remote_text, extracted.body_text, scoped_eligibility_terms({"criteria": criteria})
        ),
        conflict=False,
    )
    full_text = f"{extracted.location}\n{extracted.remote_text}\n{extracted.body_text}"
    return geography, "", "location_excluded" if location_excluded(full_text, scope["excluded_terms"]) else None
