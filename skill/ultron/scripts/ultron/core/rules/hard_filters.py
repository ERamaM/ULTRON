"""Deterministic seniority, remote-policy, eligibility, and hard-filter rules."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Iterator

from ultron.core.models import ClassificationSignals, Eligibility, ExtractedJob, ExtractionMeta, GeoScope, RemotePolicy
from ultron.core.rules import hard_filters_data as rules_data
from ultron.core.rules import hard_filters_signals as signals
from ultron.core.rules.geo_eu import (
    classify_eu_eligibility,
    classify_eu_remote_policy,
)
from ultron.core.rules.geography import assess_geography
from ultron.core.rules.language_requirements import has_required_language_conflict
from ultron.core.rules.role_matching import (
    DEFAULT_ROLE_NEGATIVES,
    RoleNegatives,
    role_ambiguity_detected,
    score_role_family,
)
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.rules.text_patterns import (
    contains_any_substring,
    contains_any_word_boundary,
    term_boundary_pattern,
    word_boundary_pattern,
)
from ultron.core.vocabulary import EMPTY_PACK, VocabularyPack

logger = logging.getLogger(__name__)


def _names_hybrid_work_context(window: str) -> bool:
    """True when ``window`` holds a whole ``HYBRID_WORK_CONTEXT_TERMS`` term ("Officer" and "Office 365" do not)."""
    for term in rules_data.HYBRID_WORK_CONTEXT_TERMS:
        for match in term_boundary_pattern(term).finditer(window):
            if not (term.endswith("office") and _ONSITE_TERM_PRODUCT_SUFFIX_RE.match(window, match.end())):
                return True
    return False


def _has_contextual_hybrid_conflict(body_text: str) -> bool:
    low = body_text.lower()
    for match in word_boundary_pattern("hybrid").finditer(low):
        if any(term_boundary_pattern(term).match(low, match.start()) for term in rules_data.HYBRID_TECH_CONTEXT_TERMS):
            continue
        start = max(0, match.start() - 70)
        end = min(len(low), match.end() + 70)
        window = low[start:end]
        if any(token in window for token in rules_data.HYBRID_NEGATION_TERMS) or lists_every_arrangement(low, match):
            continue
        if _names_hybrid_work_context(window):
            return True
    return False


# A sentence listing every arrangement the company supports, fully remote included, is not this job's work mode:
# campaign E14, "whether they are working on-site, in a hybrid model, or fully remotely" (Samsara) and "a range
# of working arrangements, from fully remote to in-office" (SentiLink) discarded "Remote - US" roles as hybrid.
_FULLY_REMOTE_IN_CLAUSE_RE = re.compile(r"\bfully[\s-]remote(?:ly)?\b")
_NOT_BEFORE_RE = re.compile(r"\b(?:not|isn't|isnt|never)\s+$")
_ARRANGEMENT_CLAUSE_BREAK_RE = re.compile(r"[.;!?\n]")
# The two arrangements must be alternatives ("on-site ... or fully remote", "from fully remote to in-office"), not a
# contrast ("on-site every Monday, although other teams are fully remote").
_ARRANGEMENT_ALTERNATIVE_RE = re.compile(r"\b(?:or|to)\b")
_ARRANGEMENT_CONTRAST_RE = re.compile(r"\b(?:although|though|but|while|whereas|unlike|except|however|other)\b")


def lists_every_arrangement(text: str, match: re.Match[str]) -> bool:
    """True when the clause of an on-site or hybrid term offers fully remote work as an alternative (see above)."""
    start = max(0, match.start() - 160)
    end = min(len(text), match.end() + 160)
    breaks_before = [m.end() for m in _ARRANGEMENT_CLAUSE_BREAK_RE.finditer(text, start, match.start())]
    clause_start = breaks_before[-1] if breaks_before else start
    after = _ARRANGEMENT_CLAUSE_BREAK_RE.search(text, match.end(), end)
    clause_end = after.start() if after else end
    for found in _FULLY_REMOTE_IN_CLAUSE_RE.finditer(text, clause_start, clause_end):
        if _NOT_BEFORE_RE.search(text, max(clause_start, found.start() - 12), found.start()):
            continue
        between = text[min(match.end(), found.end()):max(match.start(), found.start())]
        if _ARRANGEMENT_ALTERNATIVE_RE.search(between) and not _ARRANGEMENT_CONTRAST_RE.search(between):
            return True
    return False


# "No geographic restriction or office attendance": a negation whose coordinated list (same clause, up to
# three words before "or"/"nor") ends right before the term negates the term too.
_COORDINATED_NEGATION_BEFORE_RE = re.compile(r"\b(?:no|without|not)\s+(?:[^\s.;:!?,]+\s+){0,3}(?:or|nor)\s+$")


def _negated_by_coordination(text: str, start: int) -> bool:
    return _COORDINATED_NEGATION_BEFORE_RE.search(text, max(0, start - 60), start) is not None


# A negated attendance duty: a negator right before the term, with at most four requirement words in between ("no
# office days", "we do not require office presence", "you will never be required to work on-site"), or an
# attendance term the same clause calls optional or not required ("office attendance is not required"). A negator
# about something else ("not remote and requires on-site presence", "no relocation support, on-site") does not count.
_NEGATED_DUTY_BEFORE_RE = re.compile(
    r"\b(?:no|not|never|without|don't|doesn't|won't)\s+"
    r"(?:(?:be|been|ever|any|to|have|work|working|require[ds]?|requiring|required|need(?:ed|s)?|expected)\s+){0,4}$"
)
_NEGATED_DUTY_AFTER_RE = re.compile(
    r"\s+(?:(?:(?:is|are)\s+)?(?:not|never)|isn't|aren't)\s+(?:required|mandatory|expected|needed|necessary)\b"
    r"|\s+(?:is|are)\s+(?:entirely\s+|fully\s+)?(?P<optional>optional)\b"
)
# A reduced requirement ("not required every day") still permits a mandatory office schedule.
_DUTY_FREQUENCY_RE = re.compile(
    r"[ \t]+(?:every|each|daily|weekly|regularly|on[ \t]+a[ \t]+(?:daily|weekly|regular)[ \t]+basis)\b"
)
_DUTY_EXCEPTION_RE = re.compile(
    r",?[ \t]+(?:except|unless|but[ \t]+(?:(?:is|are|it[ \t]+is)[ \t]+)?(?:still[ \t]+)?"
    r"(?:required|mandatory|expected|needed|necessary))\b"
)
# A day count describes a schedule unless the clause ties it to an attendance or remote-work limit.
_ATTENDANCE_PLACE_RE = re.compile(
    r"\b(?:office(?:[ \t]+(?:attendance|days?|presence))?|on-?site|in[ \t-]person|commute|campus|hub)\b"
)
_REMOTE_SCHEDULE_PREFIX_RE = re.compile(
    r"\bremote(?:[ \t]+work)?[ \t]+(?:(?:is[ \t]+)?(?:available|allowed|offered|permitted)[ \t]+)"
    r"(?:for[ \t]+)?(?:up[ \t]+to[ \t]+)?(?:[0-9]+[ \t]+)?$"
)
_HOME_OFFICE_PREFIX_RE = re.compile(r"\bhome[ \t-]+$")
_DAYS_PER_WEEK_RE = re.compile(r"\b(?:\d+\s+)?days?\s*(?:/|per)\s*week\b")


def _negated_duty(text: str, match: re.Match[str]) -> bool:
    """True when the attendance term at ``match`` is negated or optional (see ``_NEGATED_DUTY_BEFORE_RE``)."""
    after = _NEGATED_DUTY_AFTER_RE.match(text, match.end())
    if not after and not _NEGATED_DUTY_BEFORE_RE.search(text, max(0, match.start() - 60), match.start()):
        return False
    end = after.end() if after else match.end()
    if _DUTY_EXCEPTION_RE.match(text, end):
        return False
    return bool(after and after["optional"]) or _DUTY_FREQUENCY_RE.match(text, end) is None


def _is_schedule_without_attendance(text: str, match: re.Match[str]) -> bool:
    """True for a "N days per week" schedule without office or on-site work in the same clause."""
    if not _DAYS_PER_WEEK_RE.fullmatch(text, match.start(), match.end()):
        return False
    window_start, window_end = max(0, match.start() - 160), min(len(text), match.end() + 160)
    breaks_before = [found.end() for found in _ARRANGEMENT_CLAUSE_BREAK_RE.finditer(text, window_start, match.start())]
    clause_start = breaks_before[-1] if breaks_before else window_start
    after = _ARRANGEMENT_CLAUSE_BREAK_RE.search(text, match.end(), window_end)
    clause_end = after.start() if after else window_end
    if _REMOTE_SCHEDULE_PREFIX_RE.search(text, clause_start, match.start()):
        return False
    for place in _ATTENDANCE_PLACE_RE.finditer(text, clause_start, clause_end):
        if not (
            _negated_duty(text, place)
            or _is_onsite_benefit(text, place)
            or (place.group() == "office" and (
                _ONSITE_TERM_PRODUCT_SUFFIX_RE.match(text, place.end())
                or _HOME_OFFICE_PREFIX_RE.search(text, max(clause_start, place.start() - 10), place.start())
            ))
        ):
            return False
    return True


def _has_contextual_onsite_conflict(body_text: str) -> bool:
    low = body_text.lower()
    negation_terms = rules_data.ONSITE_NEGATION_TERMS | rules_data.REMOTE_CONFLICT_NEGATION_TERMS
    for pattern in rules_data.ONSITE_BODY_CONFLICT_PATTERNS:
        for match in re.finditer(pattern, low, re.IGNORECASE):
            context_start = max(0, match.start() - 45)
            context_end = min(len(low), match.end() + 25)
            context = low[context_start:context_end]
            if any(negation in context for negation in negation_terms) or lists_every_arrangement(low, match):
                continue
            if _negated_duty(low, match) or _is_schedule_without_attendance(low, match):
                continue
            return True

    for term in rules_data.ONSITE_BODY_CONFLICT_TERMS:
        pattern = re.compile(re.escape(term), re.IGNORECASE)
        for match in pattern.finditer(low):
            context_start = max(0, match.start() - 45)
            context_end = min(len(low), match.end() + 25)
            context = low[context_start:context_end]
            if any(negation in context for negation in negation_terms) or _negated_by_coordination(low, match.start()):
                continue
            if _negated_duty(low, match) or _is_schedule_without_attendance(low, match):
                continue
            return True

    for match in _iter_onsite_term_matches(low):
        context_start = max(0, match.start() - 60)
        context_end = min(len(low), match.end() + 25)
        context = low[context_start:context_end]
        if any(negation in context for negation in negation_terms) or _negated_by_coordination(low, match.start()):
            continue
        if _negated_duty(low, match) or _is_onsite_benefit(low, match) or lists_every_arrangement(low, match):
            continue
        return True
    return False


_ONSITE_BENEFIT_TERMS_RE = "|".join(re.escape(term) for term in sorted(rules_data.ONSITE_BENEFIT_CONTEXT_TERMS))
# Up to two modifier words may sit between the term and the perk noun ("on-site fully equipped gym",
# "on-site mental-health counseling"), but not a conjunction or verb that starts another clause. Any
# whitespace counts, since extracted HTML can break "on-site <b>gym</b>" into "on-site\ngym".
_ONSITE_BENEFIT_AFTER_RE = re.compile(
    r"[\s-]*(?:(?!(?:and|or|but|with|is|are|was|were|be|to|for)\b)[\w-]+\s+){0,2}?"
    r"(?:" + _ONSITE_BENEFIT_TERMS_RE + r")\b"
    # Team socials: "in-office and after-hours activities", "on-site team events", "office socials". Bare
    # "on-site activities" or "events" is not a perk: "you must perform on-site activities" is a duty.
    r"|[\s-]*(?:(?:and\s+[\w-]+|team|social)\s+(?:activities|events|gatherings)|(?:team\s+)?(?:socials|gatherings))\b"
)
_ONSITE_BENEFIT_BEFORE_RE = re.compile(r"\b(?:" + _ONSITE_BENEFIT_TERMS_RE + r")\b[^.;:!?\n]*(?:,|\band|\bor)\s+$")
# The perk noun right before the term ("gym on-site"), optionally with "is/are" and one participle
# ("meals are provided on-site", "parking is available on-site").
_ONSITE_BENEFIT_PRECEDES_RE = re.compile(
    r"\b(?:" + _ONSITE_BENEFIT_TERMS_RE + r")(?:\s+(?:is|are))?(?:\s+(?:provided|available|offered|included))?\s+$"
)
# An event held both on-site and online ("meetups and hackathons, both on-site and online"): campaign E12, a
# "Fully Remote" FYUL role was discarded as hybrid for it. The event noun must lead the same clause.
_ONSITE_EVENT_BEFORE_RE = re.compile(
    r"\b(?:meetups?|hackathons?|workshops?|conferences?|events?|trainings?|offsites?|retreats?)\b[^.;:!?\n]{0,40}$"
)
_ONSITE_OR_ONLINE_AFTER_RE = re.compile(r"\s+(?:and|or)\s+(?:online|virtual(?:ly)?|remote(?:ly)?)\b")
# A duty in the same clause keeps the event a requirement: "You must attend training on-site and online",
# "deliver workshops on-site or remotely".
_EVENT_DUTY_RE = re.compile(
    r"\b(?:must|required?|requires|need|needs|expected|will|shall|attend|attending|deliver|delivering|lead|leading"
    r"|run|running|facilitate|facilitating|conduct|conducting|host|hosting|organi[sz]e|organi[sz]ing|present"
    r"|presenting|travel|responsible)\b"
)


def _is_onsite_event_perk(text: str, match: re.Match[str], window_start: int) -> bool:
    """True for an event held on-site and online whose clause names no duty ("hackathons, both on-site and online")."""
    if not _ONSITE_OR_ONLINE_AFTER_RE.match(text, match.end()):
        return False
    if not _ONSITE_EVENT_BEFORE_RE.search(text, window_start, match.start()):
        return False
    clause = re.split(r"[.;:!?\n]", text[window_start:match.start()])[-1]
    return _EVENT_DUTY_RE.search(clause) is None


def _is_onsite_benefit(text: str, match: re.Match[str]) -> bool:
    """True when the onsite term describes a perk, not the work mode.

    Recognized (deliberately bounded; other perk wordings are a known limitation and count as onsite):
    - the perk noun after the term, at most two modifier words later: "on-site gym", "on-site fully equipped
      gym", "in-office lunch" (line breaks from extracted HTML allowed; no conjunction or verb in between);
    - the perk noun right before the term, optionally with "is/are" plus provided/available/offered/included:
      "gym on-site", "meals are provided on-site", "parking is available on-site";
    - the term as the next item of a perk list in the same clause, after a comma/"and"/"or": "counseling,
      therapy placement, on-site support";
    - an event held on-site and online, the event noun leading a clause with no duty: "hackathons, both on-site
      and online" (but not "You must attend training on-site and online").
    Not recognized, so still onsite: a perk in another clause ("The position is onsite; gym membership
    included", "The role is on-site and meals are provided", "You will work on-site with gym access").
    """
    if _ONSITE_BENEFIT_AFTER_RE.match(text, match.end()):
        return True
    window_start = max(0, match.start() - 60)
    if _ONSITE_BENEFIT_PRECEDES_RE.search(text, window_start, match.start()):
        return True
    if _is_onsite_event_perk(text, match, window_start):
        return True
    return _ONSITE_BENEFIT_BEFORE_RE.search(text, window_start, match.start()) is not None


_ONSITE_TERM_PRODUCT_SUFFIX_RE = re.compile(rules_data.ONSITE_TERM_PRODUCT_SUFFIX_PATTERN, re.IGNORECASE)


def _iter_onsite_term_matches(text: str) -> Iterator[re.Match[str]]:
    """Yield whole-term ONSITE_TERMS matches ("Berlin office" and "in Office 365" do not count)."""
    for term in rules_data.ONSITE_TERMS:
        product_exempt = term.endswith("office")
        for match in term_boundary_pattern(term).finditer(text):
            if not (product_exempt and _ONSITE_TERM_PRODUCT_SUFFIX_RE.match(text, match.end())):
                yield match


def _has_closed_status_with_context(text: str) -> bool:
    low = normalize_text(text)
    for term in ("closed", "expired"):
        for match in word_boundary_pattern(term).finditer(low):
            if signals.closure_is_conditional(low, match.start()):
                continue
            if term == "closed" and signals.closed_match_is_technical_or_negated(low, match):
                continue
            if (
                term == "closed"
                and _APPLICATIONS_BEFORE_RE.search(low, 0, match.start())
                and _CLOSED_STATUS_AGENCY_SUFFIX_RE.match(low, match.end())
            ):
                continue  # "applications closed via recruitment agencies" is agency boilerplate
            start = max(0, match.start() - 45)
            end = min(len(low), match.end() + 45)
            window = low[start:end]
            if contains_any_word_boundary(window, rules_data.CLOSED_STATUS_EXEMPT_TERMS):
                continue
            if _names_closed_position(low, match):
                return True
    return False


_POSITION_NOUNS_RE = "|".join(sorted(rules_data.CLOSED_STATUS_POSITION_CONTEXT_TERMS, key=len, reverse=True))
# The position must be what closed: its noun as the subject, with only auxiliaries in between ("This position is now
# closed", "Applications for this role are now closed", "Job status: closed"), or right after the word ("a closed
# position"). A duty near the word is no closure: "In this role you will remove expired products", "The job: review
# closed tickets", "track deals closed by the sales team".
_CLOSURE_SUBJECT_BEFORE_RE = re.compile(
    r"\b(?:" + _POSITION_NOUNS_RE + r")s?[\s:]+"
    r"(?:(?:is|are|was|were|has|have|had|been|now|currently|already|officially|"
    r"permanently|temporarily|recently|status)[\s:]+)*$"
)
_CLOSURE_NOUN_AFTER_RE = re.compile(r"\s+(?:" + _POSITION_NOUNS_RE + r")s?\b")


def _names_closed_position(text: str, match: re.Match[str]) -> bool:
    """True when the "closed"/"expired" at ``match`` says the position closed (see ``_CLOSURE_SUBJECT_BEFORE_RE``)."""
    return (_CLOSURE_SUBJECT_BEFORE_RE.search(text, max(0, match.start() - 60), match.start()) is not None
            or _CLOSURE_NOUN_AFTER_RE.match(text, match.end()) is not None)


def _is_allowed_domain(domain: str, allowed_domains: Iterable[str]) -> bool:
    normalized = (domain or "").lower().strip()
    if not normalized:
        return False
    return any(normalized == d.lower() or normalized.endswith(f".{d.lower()}") for d in allowed_domains if d)


def _source_gate_reason(job: ExtractedJob, allowed_domains: Iterable[str], allow_outside: bool) -> str | None:
    """The first gate a posting fails before any text is read: its own expiry, then the ATS allowlist.

    A ``validThrough`` deadline in the past is the posting's own structured evidence that it closed, so it wins over
    the host: an expired page off the allowlist is discarded as ``expired_or_closed``, not ``outside_ats_allowlist``.
    """
    if job.valid_through_expired:
        return "expired_or_closed"
    if not allow_outside and not _is_allowed_domain(job.domain, allowed_domains):
        return "outside_ats_allowlist"
    return None


def body_offers_remote_option(body_text: str) -> bool:
    """True when the body says this role may be done remotely, with no on-site or hybrid duty elsewhere in it.

    It outweighs a structured hybrid or on-site work-mode label, which some boards set for every role near an
    office even when the text lets the hire work remotely.
    """
    low = normalize_text(body_text)
    return (
        signals.states_remote_option(low)
        and not signals.explicitly_denies_full_remote(low)
        and not _has_contextual_onsite_conflict(low)
        and not _has_contextual_hybrid_conflict(low)
    )


# A remote field that offers remote work as one alternative ("Remote or Hybrid", "Hybrid or Remote", "Remote, Hybrid,
# or On-site"), as the body negation terms "remote or on-site" and "hybrid or remote" already read it.
_LABEL_NONREMOTE_MODE = r"(?:hybrid|on[ \t-]?site|in[ \t-]office|in[ \t-]person)"
_LABEL_REMOTE_ALTERNATIVE_RE = re.compile(
    rf"\bremote(?:,[ \t]*{_LABEL_NONREMOTE_MODE}){{0,3}},?[ \t]+or[ \t]+{_LABEL_NONREMOTE_MODE}\b"
    rf"|\b{_LABEL_NONREMOTE_MODE}(?:,[ \t]*{_LABEL_NONREMOTE_MODE}){{0,3}},?[ \t]+or[ \t]+"
    r"(?:(?:fully|100%)[ \t]+)?remote\b"
)


def remote_label_conflict(remote_text: str, body_text: str = "") -> bool:
    """True when the remote field explicitly denies remote work or names a conflicting work mode.

    A strong remote term in the same field ("Hybrid or fully remote") or remote offered as an alternative ("Remote or
    Hybrid") overrides it, and so does a body that says
    this role may be done remotely (a structured "Hybrid" label next to "can be based remotely", issue #217).
    Shared by the hard filters, the pre-filter and the classification signals so they agree.
    """
    remote_low = normalize_text(remote_text)
    if signals.explicitly_denies_full_remote(remote_low):
        return True
    return (
        contains_any_substring(remote_low, rules_data.DISALLOWED_REMOTE_TERMS)
        and not contains_any_substring(remote_low, rules_data.STRONG_REMOTE_POSITIVE_TERMS)
        and _LABEL_REMOTE_ALTERNATIVE_RE.search(remote_low) is None
        and not body_offers_remote_option(body_text)
    )


# Work-mode label words in Spanish and Portuguese ("presencial", "híbrido", "en oficina"), which the contextual body
# checks only read inside a labelled phrase.
_ROMANCE_WORK_MODE_TERMS = tuple(sorted(
    rules_data.DISALLOWED_REMOTE_TERMS - rules_data.ONSITE_TERMS - {"hybrid"}))


def has_work_mode_evidence(remote_text: str, body_text: str) -> bool:
    """True when a posting says anything about its work mode, read with the same contextual checks as the decision.

    "Work remotely" is remote evidence; "hybrid cloud", an "onsite gym" or "in Office 365" are none. A posting with no
    evidence is left to the agent instead of being discarded as not remote.
    """
    remote_low = normalize_text(remote_text)
    body_low = normalize_text(body_text)
    full_text = f"{remote_low}\n{body_low}"
    return (
        signals.has_remote_work_hint(full_text, adverb=True)
        or signals.explicitly_denies_full_remote(full_text)
        or signals.states_remote_option(body_low)
        or contains_any_substring(remote_low, rules_data.DISALLOWED_REMOTE_TERMS)
        or contains_any_substring(full_text, _ROMANCE_WORK_MODE_TERMS)
        or _has_contextual_onsite_conflict(body_low)
        or _has_contextual_hybrid_conflict(body_low)
    )


def is_full_remote_only(remote_text: str, body_text: str = "", title: str = "") -> bool:
    """Return True if posting signals strict full-remote eligibility without onsite conflict.

    A title that sets "Remote" apart ("Senior Backend Engineer (Remote, LATAM)", ``title_states_remote``) is a
    remote signal too, still overridden by a hybrid or on-site work mode in the remote field or the body.
    """
    remote_low = normalize_text(remote_text)
    body_low = normalize_text(body_text)
    full_text = f"{remote_low}\n{body_low}"

    if signals.explicitly_denies_full_remote(full_text):
        return False

    # "This role can be based remotely" is a remote hint too, though it never says "remote".
    if (not signals.has_remote_work_hint(full_text, adverb=True) and not signals.states_remote_option(body_low)
            and not signals.title_states_remote(title)):
        return False
    # If the remote_text field explicitly says hybrid/onsite, reject unless the label is overridden.
    if contains_any_substring(remote_low, rules_data.DISALLOWED_REMOTE_TERMS):
        return not remote_label_conflict(remote_low, body_low)
    # Strong remote signals in remote_text override body-text conflicts.
    if contains_any_substring(remote_low, rules_data.STRONG_REMOTE_POSITIVE_TERMS):
        return True
    # Only check body for conflicts — body boilerplate can trigger false positives,
    # so we only reject if there's a strong on-site/hybrid signal in body.
    if _has_contextual_onsite_conflict(body_low):
        return False
    return not _has_contextual_hybrid_conflict(body_low)


_CLOSED_STATUS_AGENCY_SUFFIX_RE = signals.CLOSED_STATUS_AGENCY_SUFFIX_RE
# The agency exemption for a bare "closed" only covers the application channel ("applications closed via ...").
_APPLICATIONS_BEFORE_RE = re.compile(
    r"\bapplications?\s+(?:(?:are|is|were|was|have|has|been|now|currently)\s+)*$"
)


def is_open_status_ok(text: str, apply_available: bool, is_open_hint: bool, *, expired: bool = False) -> bool:
    """Reject only explicit closed-status evidence.

    ``apply_available`` and ``is_open_hint`` are intentionally not trusted:
    ATS buttons and heuristic hints are often missing or stale, while an
    explicit closed phrase in the body is actionable evidence. ``expired`` is
    explicit evidence too: a structured ``validThrough`` deadline that parsed
    and is in the past.
    """

    if expired:
        return False
    low = normalize_text(text)
    if signals.has_closed_status_phrase(low):
        return False
    if _has_closed_status_with_context(low):
        return False
    # A missing apply button is weak evidence: many ATS templates hide it from
    # scraped HTML. Only explicit closed phrases reject the posting.
    return True


def classify_remote_policy(
    text: str, geo: GeoScope = "eu", *, remote_text: str = "", body_text: str = "", title: str = "",
    home_countries: Iterable[str] = (),
) -> RemotePolicy | None:
    """Classify explicit remote geography without inventing missing evidence.

    European policies come from ``geo_eu`` (on ``text``) for every scope: they describe
    the posting. Outside a European scope, a posting with no European policy is
    ``"remote_other"`` when it is full remote, decided on the split ``remote_text`` /
    ``body_text`` fields exactly like the evaluator (``is_full_remote_only``), so body
    phrases such as "hybrid cloud" only count through the contextual body checks.
    ``None`` means the text gave no reliable policy signal. ``home_countries``: see ``geo_eu.home_signal_terms``.
    """
    policy = classify_eu_remote_policy(text, home_countries)
    if geo != "eu" and policy == "remote_spain" and home_countries:
        policy = None  # the home country of a profile outside Europe is no European policy
    if geo == "eu" or policy is not None:
        return policy
    return "remote_other" if is_full_remote_only(remote_text, body_text, title) else None


def classify_eligibility(
    text: str, geo: GeoScope = "eu", eligibility_terms: Iterable[str] = (), home_countries: Iterable[str] = ()
) -> Eligibility | None:
    """Classify eligibility from textual evidence for the profile's geographic scope.

    European scope: the EU rules of ``geo_eu``. Other scopes: ``"high"`` only when the
    text names one of the profile's ``location_scope.eligibility_terms``, else ``None``
    (the agent decides). The result is a confidence label, not an acceptance decision.
    """
    if geo == "eu":
        return classify_eu_eligibility(text, home_countries)
    return "high" if find_terms(text, tuple(eligibility_terms)) else None


def location_excluded(text: str, excluded_terms: Iterable[str]) -> bool:
    """True when the text names one of the profile's ``location_scope.excluded_terms``."""
    return bool(find_terms(text, tuple(excluded_terms)))


def apply_hard_filters(
    job: ExtractedJob,
    allowed_domains: list[str],
    *,
    allow_outside_ats_allowlist: bool = False,
    recall_mode_active: bool = False,
    soft_reasons: list[str] | None = None,
    remote_required: bool = True,
    target_regions: Iterable[str] | None = None,
    home_countries: Iterable[str] = (),
    geo: GeoScope = "eu",
    spoken_languages: object = None,
) -> tuple[bool, str | None]:
    """Apply authoritative domain, remote, geography, status, and language gates.

    With ``recall_mode_active`` clear remote/geography negatives are appended
    to ``soft_reasons`` instead of being rejected. ``target_regions`` controls
    whether the European geography guard runs; outside a European ``geo`` scope it
    never runs. ``home_countries`` supplies the profile's accepted home country names.
    The return value is ``(accepted, discard_reason)``.
    """
    if reason := _source_gate_reason(job, allowed_domains, allow_outside_ats_allowlist):
        return False, reason

    # Only reject remote policy when there IS remote-related evidence.
    # Jobs with no remote hints at all (neither positive nor negative) should
    # pass through to the LLM/guardrail instead of being treated as non-remote.
    if (
        remote_required
        and has_work_mode_evidence(job.remote_text, job.body_text)
        and not is_full_remote_only(job.remote_text, job.body_text, job.title)
    ):
        if recall_mode_active:
            if soft_reasons is not None:
                soft_reasons.append("hybrid_or_not_explicit_remote")
        else:
            return False, "hybrid_or_not_explicit_remote"

    geography = (
        assess_geography(
            location=job.location,
            remote_text=job.remote_text,
            body_text=job.body_text,
            target_regions=target_regions or (),
            home_countries=home_countries,
            title=job.title,
        )
        if geo == "eu"
        else None
    )
    if geography is not None and geography.conflict:
        if recall_mode_active:
            if soft_reasons is not None:
                soft_reasons.append("non_eu_remote")
        else:
            return False, "non_eu_remote"

    if not is_open_status_ok(
        job.body_text, job.apply_available, job.is_open_hint, expired=job.valid_through_expired
    ):
        return False, "expired_or_closed"
    if has_required_language_conflict(job.body_text, spoken_languages):
        return False, "required_language_mismatch"

    return True, None


def pre_filter_candidate(
    job: ExtractedJob,
    allowed_domains: list[str],
    role_focus_terms: Iterable[str] | None = None,
    *,
    extraction_meta: ExtractionMeta | None = None,
    classification_signals: ClassificationSignals | None = None,
    allow_outside_ats_allowlist: bool = False,
    recall_mode_active: bool = False,
    soft_reasons: list[str] | None = None,
    remote_required: bool = True,
    target_regions: Iterable[str] | None = None,
    home_countries: Iterable[str] = (),
    role_signal_terms: Iterable[str] | None = None,
    data_scientist_signal_terms: Iterable[str] | None = None,
    vocabulary: VocabularyPack = EMPTY_PACK,
    geo: GeoScope = "eu",
    role_negatives: RoleNegatives = DEFAULT_ROLE_NEGATIVES,
) -> tuple[bool, str | None]:
    """Reject only clear negatives before expensive fetch/evaluation.

    In recall mode, ambiguous remote/role/eligibility signals are recorded in
    ``soft_reasons`` and allowed through for downstream classification. The European
    geography guard only runs for a European ``geo`` scope and accepts the supplied
    ``home_countries``.
    """
    if reason := _source_gate_reason(job, allowed_domains, allow_outside_ats_allowlist):
        return False, reason

    if not is_open_status_ok(
        job.body_text, job.apply_available, job.is_open_hint, expired=job.valid_through_expired
    ):
        return False, "expired_or_closed"

    if classification_signals is None:
        role_score, _role_hits = score_role_family(
            job.title,
            job.body_text,
            allowed_terms=role_focus_terms,
            strong_signal_terms=role_signal_terms,
            data_scientist_signal_terms=data_scientist_signal_terms,
            vocabulary=vocabulary,
            negatives=role_negatives,
        )
        role_ambiguous = role_ambiguity_detected(role_score, f"{job.title}\n{job.body_text}", vocabulary=vocabulary)
        remote_conflict = None
        eligibility_hint = None
    else:
        role_score = int(classification_signals.role_score)
        role_ambiguous = bool(classification_signals.role_ambiguous)
        remote_conflict = classification_signals.remote_conflict
        eligibility_hint = classification_signals.eligibility_hint

    if role_score < rules_data.ROLE_FAMILY_CLEAR_REJECT_SCORE and not role_ambiguous:
        logger.debug(
            "prefilter reject reason=non_matching_role_family role_score=%s title=%s",
            role_score,
            (job.title or "")[:100],
        )
        return False, "non_matching_role_family"

    # A hybrid/on-site label or explicit role denial is actionable. Other body conflicts can be boilerplate;
    # the full evaluator handles them. A genuine remote option can override a hybrid/on-site label.
    explicit_remote_conflict = remote_label_conflict(job.remote_text, job.body_text)
    if remote_required and (
        explicit_remote_conflict or remote_conflict is True or signals.explicitly_denies_full_remote(job.body_text)
    ):
        if recall_mode_active:
            if soft_reasons is not None:
                soft_reasons.append("hybrid_or_not_explicit_remote")
            logger.debug(
                "prefilter soften reason=hybrid_or_not_explicit_remote remote_source=%s title=%s",
                getattr(extraction_meta, "remote_source", "unknown"),
                (job.title or "")[:100],
            )
        else:
            logger.debug(
                "prefilter reject reason=hybrid_or_not_explicit_remote remote_source=%s title=%s",
                getattr(extraction_meta, "remote_source", "unknown"),
                (job.title or "")[:100],
            )
            return False, "hybrid_or_not_explicit_remote"
    geography = (
        assess_geography(
            location=job.location,
            remote_text=job.remote_text,
            body_text=job.body_text,
            target_regions=target_regions or (),
            eligibility_hint=eligibility_hint,
            home_countries=home_countries,
            title=job.title,
        )
        if geo == "eu"
        else None
    )
    if geography is not None and geography.conflict:
        if recall_mode_active:
            if soft_reasons is not None:
                soft_reasons.append("non_eu_remote")
            logger.debug(
                "prefilter soften reason=non_eu_remote role_score=%s eligibility_hint=%s title=%s",
                role_score,
                eligibility_hint,
                (job.title or "")[:100],
            )
        else:
            logger.debug(
                "prefilter reject reason=non_eu_remote role_score=%s eligibility_hint=%s title=%s",
                role_score,
                eligibility_hint,
                (job.title or "")[:100],
            )
            return False, "non_eu_remote"
    logger.debug(
        "prefilter pass role_score=%s ambiguous=%s remote_conflict=%s title=%s",
        role_score,
        role_ambiguous,
        remote_conflict,
        (job.title or "")[:100],
    )
    return True, None
