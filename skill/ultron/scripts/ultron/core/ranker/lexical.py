"""Deterministic BM25F-style pre-ranking of factual job dossiers."""

import re
from collections import Counter
from datetime import UTC, date, datetime
from itertools import groupby
from math import log1p

from ultron.core.discovery.query_plan import work_mode_term
from ultron.core.models import LOCATION_NOT_SHOWN
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.remote_requirement import is_remote_required
from ultron.core.rules.geo_eu import home_locality_terms
from ultron.core.rules.geography import (
    COUNTRY_ALIASES,
    COUNTRY_TERMS,
    WIDE_REGION_PHRASES,
    WIDE_REGION_WORDS,
    location_scope,
    other_country_restriction,
)
from ultron.core.rules.term_matching import normalize_text
from ultron.core.text_clean import clean_text

MAX_PER_COMPANY = 3
_MAX_PER_REVIEW_FAMILY = 3
_MIN_COPY_EVIDENCE = 200
_NON_SPECIFIC_LOCATIONS = frozenset({"", LOCATION_NOT_SHOWN, "anywhere", "global", "worldwide"})
_TITLE_DETAIL = re.compile(r" (?:-|\u2013|\u2014|\|) ")
_REVIEW_MARKETS = frozenset(COUNTRY_TERMS).union(WIDE_REGION_WORDS, WIDE_REGION_PHRASES,
                                                *(set(aliases) for aliases in COUNTRY_ALIASES))
_ROLE_EVIDENCE_BOOST = 1.8
_TITLE_PHRASE_BOOST = 1.3
_CONTEXT_SCOPE_BOOST = 1.1
_FIELDS = {"title": (5.0, 6), "location": (1.8, 5), "remote": (1.0, 4),
           "geo_excerpt": (1.3, 28), "role_excerpt": (1.5, 90), "snippet": (0.65, 38)}


def review_role(dossier: dict) -> tuple[str, str, str]:
    """The job labels that share one position in Quick's first review order."""
    return (normalize_text(str(dossier.get("company") or "")), normalize_text(str(dossier.get("title") or "")),
            normalize_text(str(dossier.get("location") or "")))


def _tokens(text: str) -> list[str]:
    return "".join(char if char.isalnum() else " " for char in normalize_text(text)).split()


def _values(criteria: dict, *names: str) -> list[str]:
    values: list[str] = []
    for name in names:
        raw = criteria.get(name)
        items = raw if isinstance(raw, list | tuple) else [raw]
        values.extend(clean_text(item)[:200] for item in items[:40] if isinstance(item, str))
    return [value for value in values if value]


def role_evidence_terms(profile: dict) -> tuple[str, ...]:
    """Return bounded role-specific phrases for ranking and evidence selection."""
    return tuple(dict.fromkeys(_values(profile.get("criteria") or {},
                                      "specialties", "must_have_terms", "role_signal_terms")))


def _phrase_text(text: str) -> str:
    return " " + " ".join(_tokens(text)) + " "


def _phrases(values: list[str] | tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(text for value in values if (text := _phrase_text(value)).strip()))


def _fresh(posted: object, today: date) -> float:
    try:
        age = (today - date.fromisoformat(str(posted)[:10])).days
    except ValueError:
        return 0.0
    if 0 <= age <= 14:
        return 0.35
    return 0.15 if 14 < age <= 30 else 0.0


def _field_weights(dossier: dict) -> dict[str, float]:
    weights: dict[str, float] = {}
    for name, (boost, typical_length) in _FIELDS.items():
        tokens = _tokens(str(dossier.get(name) or "")[:800])
        scale = boost / (0.65 + 0.35 * len(tokens) / typical_length)
        for token, count in Counter(tokens).items():
            weights[token] = weights.get(token, 0.0) + scale * count
    return weights


def _review_locations(dossier: dict) -> set[str]:
    location = str(dossier.get("location") or "")
    segments = [*location.split(";"), *re.split(r"[;,]", location)]
    return {normalize_title_for_dedup(segment) for segment in segments} - _NON_SPECIFIC_LOCATIONS


def _review_title(title: str, locations: set[str]) -> str:
    boundaries = list(_TITLE_DETAIL.finditer(title))
    if not boundaries:
        return title
    boundary = boundaries[-1]
    suffix = title[boundary.end():]
    if suffix in locations or suffix in _REVIEW_MARKETS:
        return title[:boundary.start()]
    detail, separator, market = suffix.rpartition(",")
    market = market.strip()
    if not separator or market not in _REVIEW_MARKETS:
        return title
    detail = detail.strip()
    if detail in locations or detail in home_locality_terms((market,)):
        return title[:boundary.start()]
    return title[:boundary.end()] + detail


def _matches_review_copy(
    dossier: dict, title_key: tuple[str, str], locations: set[str], evidence_markets: dict[tuple[str, ...], set[str]],
) -> bool:
    board = str(dossier.get("board") or "")
    excerpt = str(dossier.get("role_excerpt") or "")
    if not board or len(excerpt) < _MIN_COPY_EVIDENCE or not locations:
        return False
    salary = str(dossier.get("salary") or "")
    reviewed = evidence_markets.setdefault((*title_key, board, excerpt, salary), set())
    if not reviewed.isdisjoint(locations):
        return True
    reviewed.update(locations)
    return False


class LexicalRanker:
    """Use role and profile terms to order dossiers without making eligibility decisions."""

    def __init__(self, profile: dict, *, query: str = "", today: date | None = None) -> None:
        criteria = profile.get("criteria") or {}
        titles = _values(criteria, "target_titles", "role_focus_terms")
        scope = location_scope(profile)
        regions = [region.removeprefix("remote ") for value in scope["preferred"]
                   if (region := normalize_text(value).strip()) not in {"remote", "worldwide", "global", "anywhere"}]
        evidence = role_evidence_terms(profile)
        body = [*evidence, *_values(criteria, "work_mode"), *regions, work_mode_term(profile)]
        self.roles = tuple(dict.fromkeys(_tokens(" ".join(titles or [query]))))
        self.context = tuple(sorted(set(_tokens(" ".join(body))) - set(self.roles)))
        self.title_phrases = _phrases(titles)
        self.evidence_phrases = _phrases(evidence)
        self.regions = _phrases(regions)
        self.criteria = criteria
        self.remote_required = is_remote_required(criteria)
        self.query_phrase = _phrase_text(query) if query.strip() else ""
        self.exclusions = _phrases(_values(criteria, "excluded_titles", "exclude_terms", "exclusion_terms"))
        self.today = today if today is not None else datetime.now(UTC).date()

    def ordered(self, dossiers: list[dict]) -> list[dict]:
        """Return every dossier, ordered by lexical relevance and small objective boosts."""
        weighted = [_field_weights(dossier) for dossier in dossiers]
        terms = set(self.roles) | set(self.context)
        frequency = Counter(term for weights in weighted for term in weights if term in terms)
        count = len(dossiers)
        idf = {term: log1p((count - frequency[term] + 0.5) / (frequency[term] + 0.5)) for term in terms}

        def score(dossier: dict, weights: dict[str, float]) -> float:
            role = sum(idf[term] * weights[term] / (1.2 + weights[term]) for term in self.roles if term in weights)
            context = sum(idf[term] * weights[term] / (1.2 + weights[term])
                          for term in self.context if term in weights)
            title = _phrase_text(str(dossier.get("title") or ""))
            role_text = _phrase_text(str(dossier.get("role_excerpt") or ""))
            location = _phrase_text(" ".join(str(dossier.get(k) or "") for k in ("location", "remote")))
            title_match = _TITLE_PHRASE_BOOST * any(phrase in title for phrase in self.title_phrases)
            query_match = _TITLE_PHRASE_BOOST * bool(self.query_phrase and self.query_phrase in title)
            evidence = _ROLE_EVIDENCE_BOOST * min(4, sum(phrase in role_text for phrase in self.evidence_phrases))
            regional_match = _CONTEXT_SCOPE_BOOST * any(phrase in location for phrase in self.regions)
            if self._other_country(dossier):
                regional_match -= 5.0
            penalty = 2.0 * sum(term in title for term in self.exclusions)
            boost = (0.3 * (dossier.get("source") == "watch") + 0.2 * (dossier.get("memory") == "new")
                     + 0.2 * bool(dossier.get("board")) + _fresh(dossier.get("posted"), self.today))
            return 1.4 * role + 0.65 * context + title_match + query_match + evidence + regional_match + boost - penalty

        pairs = zip(dossiers, weighted, strict=True)
        return [dossier for dossier, _ in sorted(pairs, key=lambda pair: -score(*pair))]

    def _other_country(self, dossier: dict) -> str | None:
        return other_country_restriction(
            str(dossier.get("location") or ""), str(dossier.get("remote") or ""),
            self.criteria, str(dossier.get("geo_excerpt") or ""),
        )

    def _review_priority(self, dossier: dict) -> tuple[bool, bool]:
        return self.remote_required and self._other_country(dossier) is not None, dossier.get("status") != "open"

    def review_order(self, dossiers: list[dict]) -> list[dict]:
        """Defer repeated evidence and excess location variants without dropping posting identities."""
        ranked = self.shortlist(dossiers, len(dossiers), diversify=False)
        result = []
        for _, tier in groupby(ranked, key=self._review_priority):
            families: Counter[tuple[str, str]] = Counter()
            evidence_markets: dict[tuple[str, ...], set[str]] = {}
            deferred = []
            for dossier in tier:
                company = normalize_text(str(dossier.get("company") or ""))
                locations = _review_locations(dossier)
                display_title = clean_text(dossier.get("title"))
                family_title = _review_title(normalize_title_for_dedup(display_title), locations)
                family = (company, family_title)
                title_key = (company, normalize_text(display_title))
                if company and (families[family] >= _MAX_PER_REVIEW_FAMILY
                                or _matches_review_copy(dossier, title_key, locations, evidence_markets)):
                    deferred.append(dossier)
                    continue
                families[family] += 1
                result.append(dossier)
            result.extend(deferred)
        return result

    def shortlist(self, dossiers: list[dict], limit: int, *, diversify: bool = True) -> list[dict]:
        """Defer other-country restrictions for remote profiles and prefer read postings within each group."""
        ranked = sorted(self.ordered(dossiers), key=self._review_priority)
        seen_ids: set[str] = set()
        seen_roles: set[tuple[str, str, str]] = set()
        companies: Counter = Counter()
        result = []
        for dossier in ranked:
            if len(result) == limit:
                break
            company, title, location = review_role(dossier)
            role = (company, title, "" if diversify else location)
            identity = dossier["id"]
            if identity in seen_ids or (company and role in seen_roles):
                continue
            if diversify and company and companies[company] >= MAX_PER_COMPANY:
                continue
            seen_ids.add(identity)
            seen_roles.add(role)
            companies[company] += 1
            result.append(dossier)
        return result
