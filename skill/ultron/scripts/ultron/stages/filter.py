"""``filter``: deterministic keep/discard decision plus the ambiguity queue."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from ultron.core.decision.ambiguity import AmbiguityScorer, RoleTitleSignal
from ultron.core.decision.semantic_recall import RecallMatch, SemanticRecall
from ultron.core.decision.unit import characterize_job, load_allowed_domains, profile_role_terms
from ultron.core.discovery.employer_links import EMPLOYER_INDEX
from ultron.core.discovery.localized_queries import explicit_local_titles
from ultron.core.discovery.title_vocabulary import build_title_vocabulary
from ultron.core.extractors.notice import EMPLOYER_DOCUMENT
from ultron.core.extractors.text import evidence_sentences
from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.models import COMPANY_NOT_FOUND, TITLE_NOT_FOUND, DiscardRecord, ExtractedJob
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.eligibility_evidence import applicant_residence_limits
from ultron.core.rules.geography import (
    COUNTRY_TERMS,
    body_states_open_eligibility,
    geo_scope,
    home_match_rank,
    listed_countries,
    location_scope,
    names_home_place,
    names_only_regions_outside_scope,
    names_open_country_list,
    open_region_includes,
    other_country_restriction,
    profile_home_places,
)
from ultron.core.rules.hard_filters import is_full_remote_only, location_excluded
from ultron.core.rules.hard_filters_data import STUDENT_LEVEL_TRIGGER_TERMS, WORK_FROM_HOME_TERMS
from ultron.core.rules.hard_filters_signals import has_remote_work_hint
from ultron.core.rules.region_countries import names_only_emea_regions_outside_scope, names_only_places_outside_scope
from ultron.core.rules.role_matching import names_excluded_title, role_family_nouns, role_negatives_for
from ultron.core.rules.seniority_levels import names_below_senior_level, names_excluded_student_level
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.rules.title_heads import other_family_head
from ultron.core.vocabulary import active_pack
from ultron.stages.candidates import MAX_EXTENSION_LINKS
from ultron.stages.feed_listing import employer_copies, is_feed_listing
from ultron.stages.posting_copies import location_copies, same_job_id_copies, same_job_url_copies, same_text_copies
from ultron.storage import runs

# Evaluator-stage discards whose ambiguity score reaches the preset threshold go to the agent instead of
# being final, at most this many per run (highest scores first). Hard evidence is never rescued.
MAX_RESCUED_DISCARDS = 20
# Explicit local titles can fill a final, review-only batch without reducing the extension allowance.
MAX_LOCAL_REVIEWS = 12
# Of those, at most this many may come from rows that name none of the profile's home places (``location_order``
# 1 or 2). Three live finance runs filled 20 slots with such rows, almost all off-family; an overall cap of 8, under
# the orderings tried on the labelled runs, lost judge-valid rescues of C24 and C26 that name a home place (slots
# 13-19). Fitted to those seven runs.
MAX_RESCUED_AWAY_FROM_HOME = 8
# Rescue slots one employer takes before other employers' candidates are seen (see ``_take_rescues``).
RESCUES_PER_EMPLOYER = 3
# A token runs to the next space or list punctuation (",;|/()"), so "c++" and "c#" stay apart from "c".
_TOKEN_RE = re.compile(r"[^\s,;|/()]+")
# A rescue group reads at most this much of the title and location: page fields are not capped at extraction,
# and one crafted page must not stall the filter (Codex security review of #185).
_GROUP_FIELD_CHARS = 300
_COUNTRY_WORDS = frozenset(term for term in COUNTRY_TERMS if " " not in term)
HARD_EVIDENCE_REASONS = frozenset({"expired_or_closed", "location_excluded", "outside_ats_allowlist"})
# Role-family discards whose title still reads as the profile's family (``core.decision.semantic_recall``) go to the
# agent after every other rescue: at most this many per run and per employer, one per role, best score first.
SEMANTIC_RESCUE_REASON = "non_matching_role_family"
MAX_SEMANTIC_RESCUES = 15
SEMANTIC_RESCUES_PER_EMPLOYER = 2
# Candidates characterized once more with their title as a role term, at most (one more heuristic pass each).
MAX_SEMANTIC_CHECKS = 60
# A job feed's copy of a posting the employer's own board lists in the same run (``stages.feed_listing``).
EMPLOYER_COPY_REASON = "duplicate_of_employer_posting"
# A posting the same employer lists again under a related title with the same text (``stages.posting_copies``).
SAME_TEXT_COPY_REASON = "duplicate_posting_text"
# A row the agent would review that finalize drops as outside the profile's place scope, whatever the agent says.
SCOPE_DISCARD_REASON = "location_ineligible"
# A posting whose URL ends in the job id of another posting on the same host (``stages.posting_copies``).
SAME_JOB_URL_REASON = "duplicate_job_url"


def allows_outside_allowlist(row: dict) -> bool:
    """MARK III's ATS-fingerprint override, at the ULTRON boundary.

    A posting whose URL came from a vendor API for a verified board (``source_type == "ats_api"``) or
    whose fetched page carries an ATS fingerprint (``ats_fingerprint``, set by ``fetch``) is not
    discarded as ``outside_ats_allowlist`` when its apply URL is on the company's own domain. The
    fingerprint never counts on an aggregator page (it is a substring match, and aggregator pages
    link to ATS boards). Approved official API listings are also admitted by their specific source and domain.
    """
    candidate = row.get("candidate") or {}
    if candidate.get("source_type") == "ats_api":
        return True
    domain = str((row.get("job") or {}).get("domain") or "")
    if is_feed_listing(candidate, domain):
        return True  # built from a job feed's API answer, never from the aggregator page (``stages.feed_listing``)
    if candidate.get("query_bucket") == "extension":
        # A vendor link in an employer page's footer cannot authorize automatic publication.
        return False
    return row.get("ats_fingerprint") is True and not is_aggregator_host(domain)


def _rescuable(
    result: dict, job: ExtractedJob, excluded_locations: tuple[str, ...] = (),
    role_signal: RoleTitleSignal | None = None, role_terms: tuple[str, ...] = (), *,
    criteria: dict | None = None, level_roles: tuple[str, ...] = (),
) -> bool:
    """An evaluator-stage heuristic discard that passed every authoritative gate and has no hard evidence.

    A posting finalize would drop as limited to another country (``outside_profile_scope``), or whose title names a
    level the profile excludes (``names_excluded_level``), is never rescued: the evaluator stops at its first discard
    reason, so a seniority discard was never checked for either.

    Nor is a title naming one of the profile's exclusion phrases (``names_excluded_title``).
    A posting that names one of the profile's excluded locations is never rescued, even when another reason
    (seniority, say) was the one the evaluator reported: the evaluator stops at its first discard reason.
    Nor is a work-mode discard whose page text never mentions remote work (``states_no_remote_work``).
    A role-family discard is rescued only when its title carries the profile's role family (``RoleTitleSignal``):
    the live finance runs sent "Business Operations Manager" and "Business Audit Manager" to the agent. Nor is
    one whose title another family's role heads (``core.rules.title_heads``): a finance run sent "NetSuite
    Administrator" for its "NetSuite" signal word.
    """
    evaluation = result["_evaluation"]
    if (outside_profile_scope(job, criteria) or names_excluded_level(job.title, criteria, level_roles)
            or names_excluded_title(job.title, criteria)):
        return False
    if evaluation.discard_category == "remote_policy" and states_no_remote_work(job):
        return False
    if evaluation.discard_category == "role_family" and (
        (role_signal is not None and not role_signal.matches(job.title)) or other_family_head(job.title, role_terms)
    ):
        return False
    return (
        result["pipeline_characterization"]["stage"] == "heuristic_evaluator"
        and evaluation.discard_category != "closed_or_invalid"
        and evaluation.discard_reason not in HARD_EVIDENCE_REASONS
        and _passes_hard_gates(result, job, excluded_locations)
    )


def _passes_hard_gates(result: dict, job: ExtractedJob, excluded_locations: tuple[str, ...]) -> bool:
    """Whether the hard filters keep the posting, it is open and it names none of the profile's excluded locations."""
    return bool(
        result["hard_filter"]["keep"]
        and result["_evaluation"].open_status_ok
        and not (
            excluded_locations
            and location_excluded(f"{job.location}\n{job.remote_text}\n{job.body_text}", excluded_locations)
        )
    )


def limited_to_other_country(job: ExtractedJob, criteria: dict | None) -> bool:
    """Whether the posting is limited to a country that is none of the profile's homes (``other_country_restriction``)."""
    remote_job = is_full_remote_only(job.remote_text, job.body_text, job.title)
    return other_country_restriction(job.location, job.remote_text, criteria, job.body_text,
                                     remote_job=remote_job) is not None


def states_no_remote_work(job: ExtractedJob) -> bool:
    """Whether the posting names a place, its text was read and none of its fields, title included, mentions remote work.

    A work-mode discard of a remote-only profile that names a place and no remote word anywhere is an office role:
    session ab-fin7 sent four of them (Workday and Personio postings naming only a city) to the agent, which dropped
    them all. Without a place or a page text nothing says where the work is done, so the agent may still look; a
    word for working from home in another language ("Homeoffice", "télétravail") also leaves the row rescuable.
    """
    if not job.location.strip() or not job.body_text.strip():
        return False
    text = normalize_text(f"{job.title}\n{job.location}\n{job.remote_text}\n{job.body_text}")
    return not (has_remote_work_hint(text) or find_terms(text, WORK_FROM_HOME_TERMS))


def outside_profile_scope(job: ExtractedJob, criteria: dict | None, *, explicit_limit: bool = False) -> bool:
    """Whether the posting is outside the profile's place scope for an agent keep: limited to a country outside the
    profile's homes and open regions, read from its location fields as finalize reads them (``stages.finalize``), or
    open only across regions that hold no preferred place (``names_only_regions_outside_scope``).

    A rescue that can never reach the shortlist only spends an agent slot: E16 and the 2026-12-10 finance runs sent
    on-site roles in Selangor and other countries to the agent as seniority rescues, and session ab-fin7 sent
    "Home Based - Americas" and "Global - Remote North America" roles of a European profile, and session ab-bk1
    "Home based - EMEA" roles of a Latin American one (``names_only_emea_regions_outside_scope``). Session ab-bk2 sent
    remote roles in Madrid, Warsaw, Gurugram or Kyiv (applicant country Ukraine) of that profile: a posting whose
    places, applicant locations included, all lie on other continents is outside too (``names_only_places_outside_scope``),
    unless its fields list many countries, which finalize reads as open (``names_open_country_list``).
    An explicit applicant restriction is binding even if it enumerates many countries.
    """
    remote_job = is_full_remote_only(job.remote_text, job.body_text, job.title)
    open_list = not explicit_limit and names_open_country_list(job.location, job.remote_text)
    if (names_only_regions_outside_scope(job.location, job.remote_text, criteria)
            or names_only_emea_regions_outside_scope(job.location, job.remote_text, criteria)
            or (names_only_places_outside_scope(job.location, job.remote_text, job.applicant_locations, criteria)
                and not open_list)):
        return not (remote_job and body_states_open_eligibility(job.body_text, criteria))
    limited = other_country_restriction(job.location, job.remote_text, criteria, job.body_text,
                                        remote_job=remote_job, body_lifts=False)
    if not limited or open_list:
        return False
    if remote_job and body_states_open_eligibility(job.body_text, criteria):
        return False
    return not any(open_region_includes(criteria, country)
                   for country in {limited, *listed_countries(job.location, job.remote_text)})


def names_excluded_level(title: str, criteria: dict | None, role_terms: tuple[str, ...] = ()) -> bool:
    """Whether ``title`` names a level the profile's ``seniority.excluded_terms`` exclude, a student or internship
    level in any language included ("Praktikant:in - CFO Office" for a profile that excludes "intern"), or a level
    below senior for a profile that requires only senior levels (``names_below_senior_level``).

    Student and internship terms are read only through ``names_excluded_student_level``, so a profile that targets
    such a role ("Internship Advisor") never reads its own title as an excluded level.
    """
    seniority = (criteria or {}).get("seniority")
    excluded = tuple(str(term) for term in (seniority or {}).get("excluded_terms") or () if str(term).strip()) \
        if isinstance(seniority, dict) else ()
    other_levels = [term for term in excluded if normalize_text(term) not in STUDENT_LEVEL_TRIGGER_TERMS]
    below_senior = isinstance(seniority, dict) and seniority.get("required") is not False and names_below_senior_level(
        title, tuple(str(term) for term in seniority.get("preferred_terms") or ()))
    return bool(find_terms(title, other_levels) or below_senior
                or names_excluded_student_level(title, excluded, role_terms))


def location_order(job: ExtractedJob, criteria: dict | None) -> int:
    """Rescue order by place: 0 names a home place, 1 unknown, 2 limited to another country.

    The heuristic evaluator stops at its first discard reason, so a seniority or role-family discard was never
    checked for location: E16 and C15 sent their rescue slots to roles in Romania, Ecuador and Brazil.
    """
    if names_home_place(job.location, job.remote_text, criteria):
        return 0
    return 2 if limited_to_other_country(job, criteria) else 1


def _tokens(text: str) -> list[str]:
    """Words split at spaces and list punctuation, keeping symbols inside a word ("c++", "c#", ".net")."""
    return [token for token in _TOKEN_RE.findall(normalize_text(text)) if any(ch.isalnum() for ch in token)]


def rescue_group(job: ExtractedJob) -> tuple[str, str] | None:
    """``(company, title)`` shared by the per-city copies of one role: the title without its own location's words.

    "Backend QA Engineer, Madrid" in Madrid and "Backend QA Engineer, Berlin" in Berlin share one group, so the
    copies of one role take one rescue slot (issue #177: C15 spent seven of its 20 slots on two roles). Without a
    known employer and title there is no group (``None``): equal titles of unknown employers, or untitled rows of
    one employer, are not copies of one role.
    """
    company = normalize_text(job.company)
    if not company or company == COMPANY_NOT_FOUND:
        return None
    # Only place words go: those of the posting's own location and country names ("Engineer - Switzerland");
    # "Engineer - UK Payroll" keeps "payroll", so it stays apart from "Engineer - UK Payments".
    places = {token for token in _tokens(job.location[:_GROUP_FIELD_CHARS]) if len(token) > 2}
    words = [token for token in _tokens(job.title[:_GROUP_FIELD_CHARS])
             if token not in places and token not in _COUNTRY_WORDS]
    title = normalize_title_for_dedup(" ".join(words))
    if not title or title == TITLE_NOT_FOUND:
        return None
    return company, title


type _RescueCandidate = tuple[int, float, int, dict, dict]


def _take_rescues(
    candidates: list[_RescueCandidate], *, deferred: Iterable[_RescueCandidate] = (),
) -> tuple[list[dict], list[dict]]:
    """``(rescued entries, discards)``: one candidate per ``rescue_group``, best first, at most the caps.

    An employer takes at most ``RESCUES_PER_EMPLOYER`` slots while other employers' candidates wait: campaign C27
    gave 11 of 20 slots to one employer's office roles. Spare slots go to that tier's waiting candidates in order
    before the deferred tier starts. Both tiers share the caps and rescue groups.
    Rows naming none of the profile's home places take at most ``MAX_RESCUED_AWAY_FROM_HOME``,
    except web finds on employer sites (``outside_ats_allowlist``): they passed every check but the allowlist, while
    that share bounds the evaluator's mostly off-family discards (session ab-mat1 lost an employer's own "Process
    Engineer" page, whose place the page did not show, to five such rows).
    """
    rescued: list[tuple[int, dict]] = []  # (position in ``candidates``, entry)
    away = [0]  # rescued rows that name no home place
    groups: set[tuple[str, str]] = set()
    per_employer: Counter[str] = Counter()
    left: list[tuple[int, dict]] = []

    def take(position: int, candidate: _RescueCandidate, group: tuple[str, str] | None) -> None:
        place, _score, order, entry, discard = candidate
        counted = bool(place) and (entry.get("rescued_discard") or {}).get("reason") != "outside_ats_allowlist"
        if group in groups or len(rescued) >= MAX_RESCUED_DISCARDS or (counted and away[0] >= MAX_RESCUED_AWAY_FROM_HOME):
            left.append((order, discard))
            return
        away[0] += counted
        rescued.append((position, entry))
        if group is not None:
            groups.add(group)
            per_employer[group[0]] += 1

    for tier in (enumerate(candidates), enumerate(deferred, start=len(candidates))):
        waiting: list[tuple[int, _RescueCandidate, tuple[str, str]]] = []
        for position, candidate in tier:
            group = rescue_group(ExtractedJob(**candidate[3]["job"]))
            if group is not None and group not in groups and per_employer[group[0]] >= RESCUES_PER_EMPLOYER:
                waiting.append((position, candidate, group))
            else:
                take(position, candidate, group)
        for position, candidate, group in waiting:
            take(position, candidate, group)
    rescued.sort(key=lambda item: item[0])
    left.sort(key=lambda item: item[0])
    return [entry for _position, entry in rescued], [discard for _order, discard in left]


def _requested_group(entry: dict) -> tuple | None:
    job = ExtractedJob(**entry["job"])
    if group := rescue_group(job):
        # A local employer may be hiring for the same role in more than one eligible place.
        return (*group, normalize_text(job.location[:_GROUP_FIELD_CHARS]))
    return None


def _queue_requested_reviews(requested: list[_RescueCandidate], rescued: list[dict], left: list[dict]) -> None:
    """Append corroborated employer postings from the explicit batch, keeping ordinary rescues first.

    Each additional posting passed all gates except the ATS allowlist. It still needs an agent verdict
    and cannot consume an ordinary rescue slot or duplicate a role already selected for review.
    """
    if not requested:
        return
    groups = {_requested_group(entry) for entry in rescued}
    for _, _, _, entry, discard in requested[:MAX_EXTENSION_LINKS]:
        group = _requested_group(entry)
        if group is None or group in groups:
            left.append(discard)
        else:
            groups.add(group)
            entry["requested_review"] = True
            rescued.append(entry)
    left.extend(item[4] for item in requested[MAX_EXTENSION_LINKS:])


def _web_find_rescue(row: dict, job: ExtractedJob, reason: str, *, characterize) -> dict | None:
    """A web or employer-site posting outside the ATS allowlist that passes every other check, for the agent.

    Employers in some sectors (public hospitals, say) publish on their own sites or local boards, so a web find
    there is sent to the agent as a rescued discard instead of being dropped. Its heuristic verdict stays
    ``discard``: without an agent verdict it is still discarded. Aggregator pages are never rescued.
    """
    candidate = row.get("candidate") or {}
    if reason != "outside_ats_allowlist" or candidate.get("source_type") not in {"web_search", EMPLOYER_INDEX}:
        return None
    if is_aggregator_host(job.domain):
        return None
    second = characterize()
    if second["pipeline_characterization"]["outcome"] == "discard":
        return None
    evaluation = second["_evaluation"].model_copy(update={
        "keep": False, "verdict": "discard", "discard_reason": reason, "discard_category": "other",
    })
    return {"identity_key": row["identity_key"], "job": job.model_dump(mode="json"),
            "heuristic": evaluation.model_dump(mode="json")}


@dataclass(frozen=True, slots=True)
class _RoleDiscard:
    """A role-family discard the semantic recall may send to the agent."""

    job: ExtractedJob
    result: dict
    discard: dict
    ambiguity: Callable[[], int]
    # The posting characterized again with its own title added to the profile's role terms.
    recheck: Callable[[], dict]


def with_title_as_role_term(profile: dict, title: str) -> dict:
    """A copy of ``profile`` whose ``role_focus_terms`` also hold ``title``: every other check stays the same."""
    criteria = dict(profile.get("criteria") or {})
    criteria["role_focus_terms"] = [*(criteria.get("role_focus_terms") or ()), title]
    return {**profile, "criteria": criteria}


def in_review_scope(job: ExtractedJob, criteria: dict | None) -> bool:
    """Check applicant restrictions separately from office locations and ground a physical role at home."""
    if outside_profile_scope(job, criteria):
        return False
    limits = applicant_residence_limits(evidence_sentences(job.body_text))
    if job.applicant_locations:
        limits.append(job.applicant_locations)
    for limit in limits:
        restriction = job.model_copy(update={
            "location": limit, "remote_text": "", "body_text": "", "applicant_locations": "",
        })
        if outside_profile_scope(restriction, criteria, explicit_limit=True):
            return False
    if not profile_home_places(criteria) or is_full_remote_only(job.remote_text, job.body_text, job.title):
        return True
    if names_home_place(job.location, job.remote_text, criteria):
        return True
    return any(open_region_includes(criteria, country) for country in listed_countries(job.location, job.remote_text))


def _local_review(row: dict, job: ExtractedJob, titles: tuple[str, ...], exclusions: tuple[str, ...]) -> bool:
    """Bind the on-page confirmation to this title and the replayed profile's own search vocabulary."""
    evidence = row.get("local_title_evidence")
    if not titles or evidence not in ("employer", "ats"):
        return False
    candidate = row.get("candidate") or {}
    return bool(
        candidate.get("source_type") == "web_search"
        and candidate.get("query_bucket") != "extension"
        and find_terms(job.title, titles)
        and not find_terms(job.title, exclusions)
    )


def _alternative_role(
    row: dict, job: ExtractedJob, reason: str, *, profile: dict, role_terms: tuple[str, ...],
    level_roles: tuple[str, ...], excluded_locations: tuple[str, ...], characterize: Callable[[dict], dict],
) -> dict | None:
    """Let an explicit, corroborated title fill only the missing role signal for manual review."""
    if (reason == "outside_ats_allowlist" and row.get("confirmed_extension") is not True
            and row.get("local_title_evidence") != "employer"):
        return None
    if reason not in {SEMANTIC_RESCUE_REASON, "outside_ats_allowlist"}:
        return None
    criteria = profile.get("criteria")
    if (not in_review_scope(job, criteria) or names_excluded_title(job.title, criteria)
            or names_excluded_level(job.title, criteria, level_roles) or other_family_head(job.title, role_terms)
            or location_excluded(job.applicant_locations, excluded_locations)):
        return None
    original = characterize(profile)
    if (original["pipeline_characterization"]["reason"] != SEMANTIC_RESCUE_REASON
            or not _passes_hard_gates(original, job, excluded_locations)):
        return None
    # The first reason may have hidden a later failure. Never relax the original profile for another row.
    second = characterize(with_title_as_role_term(profile, job.title))
    if second["pipeline_characterization"]["outcome"] == "discard":
        return None
    return {"identity_key": row["identity_key"], "job": job.model_dump(mode="json"), "role_review": True,
            "heuristic": original["_evaluation"].model_dump(mode="json")}


def _passes_with_title_as_role(result: dict) -> bool:
    """Whether a posting checked with its title as a role term is kept, or discarded only on a soft evaluator reason.

    The heuristic evaluator stops at its first discard reason, so the role-family discard hid every later check:
    with the role match taken away, a hybrid, closed or excluded posting is still never rescued.
    """
    decision = result["pipeline_characterization"]
    if decision["outcome"] != "discard":
        return True
    evaluation = result["_evaluation"]
    return (decision["stage"] == "heuristic_evaluator"
            and evaluation.discard_category not in {"role_family", "closed_or_invalid"}
            and evaluation.discard_reason not in HARD_EVIDENCE_REASONS)


def _semantic_entry(candidate: _RoleDiscard, match: RecallMatch) -> dict:
    heuristic = candidate.result["_evaluation"].model_copy(update={
        "keep": False, "verdict": "discard", "discard_reason": candidate.discard["reason"],
        "discard_category": "role_family",
    })
    return {
        "identity_key": candidate.discard["identity_key"],
        "job": candidate.job.model_dump(mode="json"),
        "heuristic": heuristic.model_dump(mode="json"),
        "ambiguity": candidate.ambiguity(),
        "semantic_rescue": {
            "reason": candidate.discard["reason"], "stage": candidate.discard["stage"], "score": match.score,
            "title_words": list(match.title_words), "body_terms": list(match.body_terms), "why": match.reason(),
        },
    }


def semantic_rescues(
    candidates: list[_RoleDiscard], recall: SemanticRecall, criteria: dict | None,
    taken_groups: Iterable[tuple[str, str]] = (),
) -> list[dict]:
    """Ambiguous-queue entries for the role-family discards whose title reads as the profile's family, best first.

    Only rows that pass the hard gates, are not limited to another country and are inside the profile's place scope
    (``outside_profile_scope``, as for the other rescues) are scored. Each role takes one slot
    (none when an earlier rescue already holds its ``rescue_group``), an employer at most
    ``SEMANTIC_RESCUES_PER_EMPLOYER`` and the run at most ``MAX_SEMANTIC_RESCUES``; a candidate is taken only when,
    with its title as a role term, it would pass every other check (``_passes_with_title_as_role``). A bare role
    with description evidence needs a confirmed home in the location fields and ranks after title-led matches.
    """
    scored: list[tuple[bool, float, _RoleDiscard, RecallMatch]] = []
    for candidate in candidates:
        match = recall.match(candidate.job.title, candidate.job.body_text, company=candidate.job.company)
        if match is None:
            continue
        place = location_order(candidate.job, criteria)
        if place == 2 or (match.bare_role and place != 0) or outside_profile_scope(candidate.job, criteria):
            continue
        scored.append((match.bare_role, -match.score, candidate, match))
    scored.sort(key=lambda item: (item[0], item[1]))
    groups = set(taken_groups)
    per_employer: Counter[str] = Counter()
    entries: list[dict] = []
    checks = 0
    for _bare_role, _score, candidate, match in scored:
        if len(entries) >= MAX_SEMANTIC_RESCUES or checks >= MAX_SEMANTIC_CHECKS:
            break
        group = rescue_group(candidate.job)
        if group is not None and (group in groups or per_employer[group[0]] >= SEMANTIC_RESCUES_PER_EMPLOYER):
            continue
        checks += 1
        if not _passes_with_title_as_role(candidate.recheck()):
            continue
        if group is not None:
            groups.add(group)
            per_employer[group[0]] += 1
        entries.append(_semantic_entry(candidate, match))
    return entries


def _document_reviews(
    documents: list[dict], profile: dict, allowed: list[str], level_roles: tuple[str, ...], threshold: float,
    discarded: list[dict], reasons: Counter,
) -> list[dict]:
    """Consider notices independently so they cannot replace a page, consume rescue slots or change recall scores."""
    reviews = []
    criteria = profile.get("criteria")
    seen: set[str] = set()
    for row in documents:
        identity = row["identity_key"]
        job = ExtractedJob(**row["job"])
        result = characterize_job(job, profile, allowed, allow_outside_ats_allowlist=True)
        decision = result["pipeline_characterization"]
        reason = "document_requires_review"
        if job.body_text in seen:
            reason = "duplicate_role"
        elif decision["outcome"] == "discard":
            reason = decision["reason"] or "unknown"
        elif not in_review_scope(job, criteria):
            reason = SCOPE_DISCARD_REASON
        elif names_excluded_title(job.title, criteria) or names_excluded_level(job.title, criteria, level_roles):
            reason = "excluded_title"
        else:
            seen.add(job.body_text)
            heuristic = result["_evaluation"].model_copy(update={
                "keep": False, "verdict": "discard", "discard_reason": reason, "discard_category": "other",
            })
            reviews.append({
                "job": row["job"], "identity_key": identity, "heuristic": heuristic.model_dump(mode="json"),
                "ambiguity": threshold, "document_review": True, "requested_review": True,
                "rescued_discard": {"reason": reason, "stage": "document"},
            })
        record = DiscardRecord(
            apply_url=job.apply_url, reason=reason, title=job.title, company=job.company,
            location=job.location, remote_text=job.remote_text,
        ).model_dump(mode="json")
        discarded.append({**record, "identity_key": identity, "stage": "document"})
        reasons[reason] += 1
    return reviews


def filter_run(run_id: str) -> dict:
    """Apply deterministic filters and ambiguity scoring to fetched postings."""
    runs.require_stage(run_id, "filter")
    run = runs.load_run(run_id)
    profile = run.get("profile_snapshot") or {}
    threshold = run["settings"]["llm_ambiguity_threshold"]
    out_dir = runs.run_dir(run_id)
    kept, ambiguous, discarded, reasons = classify_postings(
        runs.read_jsonl(out_dir / "postings.jsonl"), profile, threshold
    )
    runs.write_jsonl(out_dir / "discarded.jsonl", discarded)
    runs.write_jsonl(out_dir / "kept.jsonl", kept)
    runs.write_jsonl(out_dir / "ambiguous.jsonl", ambiguous)
    runs.mark_stage(run_id, "filter")
    return {
        "kept": len(kept),
        "ambiguous": len(ambiguous),
        "discarded": len(discarded),
        "rescued_discards": sum(1 for entry in ambiguous if "rescued_discard" in entry),
        "semantic_rescues": sum(1 for entry in ambiguous if "semantic_rescue" in entry),
        "discard_reasons": dict(reasons.most_common()),
    }


def classify_postings(
    rows: Iterable[dict], profile: dict, threshold: float
) -> tuple[list[dict], list[dict], list[dict], Counter[str]]:
    """Split fetched posting rows into ``(kept, ambiguous, discarded, discard reasons)`` for ``profile``.

    Pure: it reads and writes nothing, so ``profile explain --run`` can replay a run with a draft profile.
    Rescued discards (``rescued_discard`` or ``semantic_rescue`` set) are part of ``ambiguous``, exactly as
    ``filter_run`` writes them. A job feed's copy of a posting the employer's board lists, a web find whose URL
    carries the job id of the employer's board posting, a posting whose URL ends in the job id of another posting on
    the same host, and a posting the employer lists again with the same text, are discarded first
    (``EMPLOYER_COPY_REASON``, ``SAME_JOB_URL_REASON``, ``SAME_TEXT_COPY_REASON``), so each pair takes one evaluation
    slot.
    """
    rows = list(rows)
    notices = [row for row in rows if (row.get("candidate") or {}).get("source_type") == EMPLOYER_DOCUMENT]
    if notices:
        rows = [row for row in rows if (row.get("candidate") or {}).get("source_type") != EMPLOYER_DOCUMENT]
    copies = {index: (EMPLOYER_COPY_REASON, key) for index, key in employer_copies(rows).items()}
    for index, key in same_job_id_copies(rows, skip=copies.keys()).items():
        copies[index] = (EMPLOYER_COPY_REASON, key)
    for index, key in same_job_url_copies(rows, skip=copies.keys()).items():
        copies[index] = (SAME_JOB_URL_REASON, key)
    # A feed row already dropped for the employer's posting is no original: the posting it copies stays evaluated.
    for index, key in same_text_copies(rows, skip=copies.keys()).items():
        copies[index] = (SAME_TEXT_COPY_REASON, key)
    allowed = load_allowed_domains()
    pack = active_pack(profile)
    geo = geo_scope(profile)
    target_regions = location_scope(profile)["preferred"]
    # Location exclusions only apply to non-European scopes, as in the heuristic evaluator.
    excluded_locations = tuple(location_scope(profile)["excluded_terms"]) if geo in {"other", "global"} else ()
    role_negatives = role_negatives_for(profile)
    role_signal = RoleTitleSignal.from_criteria(profile.get("criteria"))
    # Read for the other family's role that heads a title, when the terms name a family noun (as in the evaluator).
    level_roles = (*profile_role_terms(profile, pack), *pack.role_terms)
    role_terms = level_roles if role_family_nouns(level_roles) else ()
    scorer = AmbiguityScorer(vocabulary=pack)

    kept: list[dict] = []
    ambiguous: list[dict] = []
    discarded: list[dict] = []
    rescue_candidates: list[_RescueCandidate] = []
    weak_role_rescues: list[_RescueCandidate] = []
    requested: list[_RescueCandidate] = []
    alternatives: list[dict] = []
    localized: list[dict] = []
    local_titles = explicit_local_titles(profile)
    local_exclusions = build_title_vocabulary(profile.get("criteria"), vocabulary=pack).excluded_terms if local_titles else ()
    role_discards: list[_RoleDiscard] = []
    titles: list[str] = []
    reasons: Counter[str] = Counter()

    def role_discard(job: ExtractedJob, row: dict, result: dict, discard: dict) -> _RoleDiscard:
        return _RoleDiscard(
            job, result, discard,
            ambiguity=lambda: scorer.score(job, result["_evaluation"], classification_signals=result["_signals"]),
            recheck=lambda: characterize_job(
                job, with_title_as_role_term(profile, job.title), allowed, vocabulary=pack, geo=geo,
                role_negatives=role_negatives, allow_outside_ats_allowlist=allows_outside_allowlist(row),
                target_regions=target_regions,
            ),
        )

    for order, row in enumerate(rows):
        job = ExtractedJob(**row["job"])
        identity = row["identity_key"]
        if order in copies:
            reason, original = copies[order]
            discarded.append(_copy_discard(job, identity, reason, original))
            reasons[reason] += 1
            continue
        titles.append(job.title)
        result = characterize_job(
            job, profile, allowed, vocabulary=pack, geo=geo, role_negatives=role_negatives,
            allow_outside_ats_allowlist=allows_outside_allowlist(row),
            target_regions=target_regions,
        )
        decision = result["pipeline_characterization"]
        evaluation = result["_evaluation"]
        if decision["outcome"] == "discard":
            reason = decision["reason"] or "unknown"
            record = DiscardRecord(
                apply_url=job.apply_url, reason=reason, title=job.title, company=job.company,
                location=job.location, remote_text=job.remote_text,
            ).model_dump(mode="json")
            discard = {**record, "stage": decision["stage"], "identity_key": identity}
            if (reason == SEMANTIC_RESCUE_REASON and _passes_hard_gates(result, job, excluded_locations)
                    and not other_family_head(job.title, role_terms)
                    and not names_excluded_level(job.title, profile.get("criteria"), level_roles)
                    and not names_excluded_title(job.title, profile.get("criteria"))):
                role_discards.append(role_discard(job, row, result, discard))
            def check(other: dict = profile, job=job) -> dict:
                return characterize_job(
                    job, other, allowed, vocabulary=pack, geo=geo, role_negatives=role_negatives,
                    allow_outside_ats_allowlist=True, target_regions=target_regions,
                )

            web_entry = _web_find_rescue(row, job, reason, characterize=check)
            local = _local_review(row, job, local_titles, local_exclusions)
            if web_entry is None and (row.get("role_review") is True or local):
                alternative = _alternative_role(
                    row, job, reason, profile=profile, role_terms=role_terms, level_roles=level_roles,
                    excluded_locations=location_scope(profile)["excluded_terms"], characterize=check,
                )
                if alternative:
                    alternative["ambiguity"] = threshold
                    alternative["requested_review"] = True
                    alternative["rescued_discard"] = {"reason": reason, "stage": decision["stage"]}
                    (localized if local else alternatives).append(alternative)
            if web_entry is not None and outside_profile_scope(job, profile.get("criteria")):
                web_entry = None
            if web_entry is not None:
                web_entry["ambiguity"] = max(threshold, scorer.score(job, evaluation, classification_signals=result["_signals"]))
                web_entry["rescued_discard"] = {"reason": reason, "stage": decision["stage"]}
                queue = requested if row.get("confirmed_extension") is True else rescue_candidates
                queue.append((location_order(job, profile.get("criteria")), web_entry["ambiguity"],
                              order, web_entry, discard))
                continue
            if _rescuable(result, job, excluded_locations, role_signal, role_terms,
                          criteria=profile.get("criteria"), level_roles=level_roles):
                score = scorer.score(job, evaluation, classification_signals=result["_signals"])
                if score >= threshold:
                    entry = {
                        "identity_key": identity,
                        "job": job.model_dump(mode="json"),
                        "heuristic": evaluation.model_dump(mode="json"),
                        "ambiguity": score,
                        "rescued_discard": {"reason": reason, "stage": decision["stage"]},
                    }
                    queue = rescue_candidates
                    if evaluation.discard_category == "role_family" and result["_signals"].role_score <= 0:
                        queue = weak_role_rescues
                    queue.append((location_order(job, profile.get("criteria")), score, order, entry, discard))
                    continue
            discarded.append(discard)
            reasons[reason] += 1
            continue
        score = scorer.score(job, evaluation, classification_signals=result["_signals"])
        entry = {
            "identity_key": identity,
            "job": job.model_dump(mode="json"),
            "heuristic": evaluation.model_dump(mode="json"),
            "ambiguity": score,
        }
        # Outside Europe the rules cannot judge eligibility: an unclear one goes to the agent.
        unclear_geo = geo == "other" and evaluation.eligibility is None
        if evaluation.verdict == "unsure" or score >= threshold or unclear_geo:
            # A row finalize drops after any agent verdict (``outside_profile_scope``) takes no agent slot: session
            # ab-bk1 queued ~230 "Remote - USA", "Remote Canada" and "Home based - EMEA" rows of a LATAM profile.
            # European scopes skip only rows the heuristics left unsure (session sl1: 66 such rows in Paris,
            # Amsterdam, Dublin or Stockholm of a profile in Germany); a European heuristic keep keeps its review, as
            # without an agent finalize shows it as unsure.
            if (geo == "other" or (geo == "eu" and evaluation.verdict == "unsure")) and outside_profile_scope(
                    job, profile.get("criteria")):
                discarded.append(_scope_discard(job, identity))
                reasons[SCOPE_DISCARD_REASON] += 1
                continue
            ambiguous.append(entry)
        else:
            kept.append(entry)

    # A role-family discard without positive role evidence can use spare capacity. Within each tier,
    # prioritize home places, then higher ambiguity, and keep source order for ties (issue #177).
    for queue in (rescue_candidates, weak_role_rescues):
        queue.sort(key=lambda item: (item[0], -item[1], item[2]))
    rescued, left = _take_rescues(rescue_candidates, deferred=weak_role_rescues)
    _queue_requested_reviews(requested, rescued, left)
    ambiguous.extend(rescued)
    for discard in left:
        discarded.append(discard)
        reasons[discard["reason"]] += 1
    # Then role-family discards whose title still reads as the profile's family, after every other rescue.
    taken = (group for entry in rescued if (group := rescue_group(ExtractedJob(**entry["job"]))) is not None)
    recall = SemanticRecall(profile.get("criteria"), titles)
    discarded = _move_semantic_rescues(role_discards, recall, profile.get("criteria"), taken,
                                       ambiguous=ambiguous, discarded=discarded, reasons=reasons)
    if alternatives:
        discarded = _move_alternatives(alternatives, kept, ambiguous, discarded, reasons)
    if localized:
        discarded = _move_alternatives(localized, kept, ambiguous, discarded, reasons, limit=MAX_LOCAL_REVIEWS)
    if is_remote_required(profile.get("criteria") or {}):
        ambiguous = _merge_location_copies(ambiguous, profile.get("criteria"), discarded=discarded, reasons=reasons)
    if notices:
        proposals = _document_reviews(notices, profile, allowed, level_roles, threshold, discarded, reasons)
        # Different notices for the same title and place can have different terms or deadlines.
        # Let finalize deduplicate approved jobs. Only identical text is redundant before reading.
        discarded = _move_to_queue(proposals, ambiguous, discarded, reasons)
    return kept, ambiguous, discarded, reasons


# A queued posting's other cities, at most this many recorded on its representative (``location_copies``).
_MAX_COPY_LOCATIONS = 200


def _merge_location_copies(
    ambiguous: list[dict], criteria: dict | None, *, discarded: list[dict], reasons: Counter[str],
) -> list[dict]:
    """``ambiguous`` without the per-city copies of a posting (``location_copies``), discarded as ``duplicate_role``;
    each representative lists the copies' locations in ``location_copies``."""
    copies = location_copies(ambiguous, lambda job: home_match_rank(job.get("location") or "", job.get("title") or "",
                                                                    criteria))
    for index, best in copies.items():
        entry, representative = ambiguous[index], ambiguous[best]
        job = ExtractedJob(**entry["job"])
        recorded = representative.setdefault("location_copies", [])
        if len(recorded) < _MAX_COPY_LOCATIONS:
            recorded.append(job.location)
        discarded.append(_copy_discard(job, entry["identity_key"], "duplicate_role", representative["identity_key"]))
        reasons["duplicate_role"] += 1
    return [entry for index, entry in enumerate(ambiguous) if index not in copies]


def _scope_discard(job: ExtractedJob, identity: str) -> dict:
    """The discard row of a posting outside the profile's place scope (``outside_profile_scope``)."""
    record = DiscardRecord(
        apply_url=job.apply_url, reason=SCOPE_DISCARD_REASON, detail="outside the profile's location scope",
        title=job.title, company=job.company, location=job.location, remote_text=job.remote_text,
    ).model_dump(mode="json")
    return {**record, "stage": "hard_filter", "identity_key": identity}


def _copy_discard(job: ExtractedJob, identity: str, reason: str, original: str) -> dict:
    """The discard record of a copy whose posting ``original`` is evaluated instead."""
    label = "employer posting" if reason == EMPLOYER_COPY_REASON else "copy of"
    record = DiscardRecord(
        apply_url=job.apply_url, reason=reason, detail=f"{label} {original}",
        title=job.title, company=job.company, location=job.location, remote_text=job.remote_text,
    ).model_dump(mode="json")
    return {**record, "stage": "pre_filter", "identity_key": identity}


def _move_semantic_rescues(
    role_discards: list[_RoleDiscard], recall: SemanticRecall, criteria: dict | None,
    taken: Iterable[tuple[str, str]], *, ambiguous: list[dict], discarded: list[dict], reasons: Counter[str],
) -> list[dict]:
    """Append the semantic rescues of the still-discarded rows to ``ambiguous``; return the remaining discards.

    ``reasons`` loses the moved rows' reasons in place; the other discards keep their order.
    """
    still_discarded = {discard["identity_key"] for discard in discarded}
    semantic = semantic_rescues([item for item in role_discards if item.discard["identity_key"] in still_discarded],
                                recall, criteria, taken)
    return _move_to_queue(semantic, ambiguous, discarded, reasons)


def _move_alternatives(
    proposals: list[dict], kept: list[dict], ambiguous: list[dict], discarded: list[dict], reasons: Counter,
    *, limit: int | None = None,
) -> list[dict]:
    """Fill a separate manual queue only after ordinary and semantic rescues have claimed their places."""
    pending = {row["identity_key"] for row in discarded}
    taken = {_requested_group(entry) for entry in (*kept, *ambiguous)}
    additions = []
    for entry in proposals:
        if entry["identity_key"] not in pending:
            continue
        group = _requested_group(entry)
        if group is not None and group not in taken:
            additions.append(entry)
            taken.add(group)
            if len(additions) == limit:
                break
    return _move_to_queue(additions, ambiguous, discarded, reasons)


def _move_to_queue(additions: list[dict], ambiguous: list[dict], discarded: list[dict], reasons: Counter) -> list[dict]:
    moved = {entry["identity_key"] for entry in additions}
    if not moved:
        return discarded
    ambiguous.extend(additions)
    reasons.subtract(discard["reason"] for discard in discarded if discard["identity_key"] in moved)
    for reason in [reason for reason, count in reasons.items() if count <= 0]:
        del reasons[reason]
    return [discard for discard in discarded if discard["identity_key"] not in moved]
