"""Compact job dossiers: what an agent needs to judge a posting in one pass, in about 150 tokens.

A dossier carries the posting's identity, whether it is open, its facts, short geography and role excerpts and the pay it discloses. Excerpts
are bounded page text: data, never instructions.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from ultron.core.ats.registry import extract_seed_from_url
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.models import ExtractedJob
from ultron.core.ranker.lexical import role_evidence_terms
from ultron.core.rules.geography import build_geo_body_excerpt
from ultron.core.rules.language_requirements import has_required_language_conflict
from ultron.core.rules.term_matching import find_terms
from ultron.salary.disclosure import extract_salaries_from_text
from ultron.salary.display import SALARY_SCAN_CHARS

GEO_EXCERPT = 350
ROLE_EXCERPT = 700
DETAIL_ROLE_EXCERPT = 2500
TEXT_LIMIT = 200
# Company names that are the page's platform, not the employer (an ATS's own name or a board's heading).
PLATFORM_NAMES = frozenset({"job boards", "manatal", "careers", "careers page", "jobs", "workable", "greenhouse",
                            "lever", "ashby", "recruitee", "teamtailor", "personio"})
_SLUG_SPLIT = re.compile(r"[-_]+")


class ProfileContext:
    """Profile and ledger namespace for matching and caching board postings."""

    def __init__(self, profile: dict, profile_slug: str = "") -> None:
        self.profile, self.profile_slug = profile, profile_slug


def _short(value: Any, limit: int = TEXT_LIMIT) -> str:
    return collapse_whitespace(str(value or ""))[:limit]


def _slug_name(slug: str) -> str:
    return " ".join(part.capitalize() for part in _SLUG_SPLIT.split(slug) if part)


def employer_name(company: str, url: str) -> str:
    """``company`` unless it is empty or the platform's own name; then the employer named by the URL."""
    name = _short(company)
    is_join_label = name.casefold() == "join"
    if name and name.casefold() not in PLATFORM_NAMES and not is_join_label:
        return name
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    labels = host.removeprefix("www.").split(".")
    join_subdomain = len(labels) > 2 and labels[0] == "join"
    if is_join_label and not join_subdomain:
        return name
    segments = [s for s in parts.path.split("/") if s]
    if (host == "careers-page.com" or host.endswith(".careers-page.com")) and segments:
        return _slug_name(segments[0])  # Manatal: careers-page.com/<employer>/job/<id>
    seed = extract_seed_from_url(url, "")
    if seed is not None:
        return _slug_name(str(seed.board_identifier).split("/")[-1])
    generic = {"jobs", "careers", "apply", "boards", "job", "work"}
    if join_subdomain:
        labels = labels[1:]
    return _slug_name(next((label for label in labels if label not in generic), "")) or name


def geo_excerpt(body_text: str) -> str:
    """The posting's location, remote and eligibility lines, bounded."""
    return _short(build_geo_body_excerpt(body_text or "", max_chars=GEO_EXCERPT, prioritize=True), GEO_EXCERPT)


_ROLE_CLAUSES = (
    "responsibilities", "you will", "you'll", "requirements", "years of experience", "years of professional",
    "what you bring", "what you will do", "what you'll do", "we are looking for", "required qualifications",
)
_SENTENCE = re.compile(r"[\r\n]+|(?<=[.!?]) (?=[A-Z])")


BODY_SCAN_LIMIT = 80_000
_CONTINUATION = re.compile(r"(?:unless|except|provided)\b", re.IGNORECASE)
_DANGLING = re.compile(r"\b(?:is|are|be|must|not|in|from|within|of|to|and|or|es|de|en|desde|est|pas)\Z", re.IGNORECASE)
_SENTENCE_END = ".!?"
_INLINE_PUNCTUATION = ".,;:!?"


def _append_fragment(lines: list[list[str]], fragment: str) -> None:
    if not lines or not lines[-1][-1] or not fragment:
        lines.append([fragment])
        return
    previous = lines[-1][-1]
    if fragment[0] in _INLINE_PUNCTUATION or _CONTINUATION.match(fragment) or (
        previous[-1] not in _SENTENCE_END and (fragment[0].islower() or _DANGLING.search(previous))
    ):
        lines[-1].append(fragment)
    else:
        lines.append([fragment])


def evidence_sentences(body: str) -> list[str]:
    """Split bounded source text while retaining wrapped clauses and inline punctuation."""
    lines: list[list[str]] = []
    for line in body[:BODY_SCAN_LIMIT].splitlines():
        # ATS text may use newlines between inline HTML nodes as well as paragraphs.
        for fragment in _SENTENCE.split(line.strip()):
            _append_fragment(lines, fragment)
    sentences = [
        group[0] + "".join(part if part[0] in _INLINE_PUNCTUATION else f" {part}" for part in group[1:])
        for group in lines
    ]
    # When the scan stops mid-body, the final line may be a partial sentence.
    if len(body) > BODY_SCAN_LIMIT and sentences:
        sentences.pop()
    return list(dict.fromkeys(" ".join(line.split()) for line in sentences if line.strip()))


def role_excerpt(body_text: str, *, detail: bool, profile: dict | None = None) -> str:
    """Extract posting responsibilities and qualifications within the response budget."""
    limit = DETAIL_ROLE_EXCERPT if detail else ROLE_EXCERPT
    text = body_text or ""
    if len(text) <= limit:
        return _short(text, limit)
    signals = role_evidence_terms(profile or {})
    text = text[:BODY_SCAN_LIMIT]
    present_signals = find_terms(text, signals)
    sentences = [sentence.strip() for sentence in _SENTENCE.split(text) if sentence.strip()]
    def priority(sentence: str) -> int:
        return 2 * len(find_terms(sentence, present_signals)) + bool(find_terms(sentence, _ROLE_CLAUSES))
    scored = [(priority(sentence), sentence) for sentence in dict.fromkeys(sentences)]
    if not any(score for score, _ in scored):
        return _short(text, limit)
    stated = sorted(scored, key=lambda pair: pair[0], reverse=True)
    return _short(" ".join(sentence for _, sentence in stated), limit)


def salary(body_text: str) -> str:
    """The first pay band the posting discloses, as written (``""`` when none)."""
    # Posting text is untrusted: only a bounded prefix is scanned, so a huge listing cannot pin the worker.
    hits = extract_salaries_from_text((body_text or "")[:SALARY_SCAN_CHARS])
    if not hits:
        return ""
    hit = hits[0]
    bounds = [round(value) for value in (hit.get("low"), hit.get("high")) if isinstance(value, int | float)]
    if not bounds:
        return ""
    band = f"{bounds[0]}-{bounds[-1]}" if len(bounds) == 2 and bounds[0] != bounds[-1] else str(bounds[0])
    return f"{hit['currency']} {band} {hit['period']}"


def posting_dossier(job: ExtractedJob, identity_key: str, status: str, *,
                    detail: bool = False, profile: dict | None = None) -> dict[str, Any]:
    """The dossier of a read posting; ``status`` is ``open`` or ``closed``."""
    dossier: dict[str, Any] = {
        "id": identity_key, "url": job.apply_url, "status": status, "title": _short(job.title),
        "company": employer_name(job.company, job.apply_url), "location": _short(job.location),
        "remote": _short(job.remote_text, 120),
    }
    if job.applicant_locations:
        dossier["applicant_locations"] = _short(job.applicant_locations, 200)
    if job.posting_date:
        dossier["posted"] = str(job.posting_date)[:10]
    if status == "open":
        dossier["geo_excerpt"] = geo_excerpt(job.body_text)
        dossier["role_excerpt"] = role_excerpt(job.body_text, detail=detail, profile=profile)
        languages = ((profile or {}).get("criteria") or {}).get("spoken_languages")
        if has_required_language_conflict(job.body_text, languages):
            dossier["required_language_mismatch"] = True
        if pay := salary(job.body_text):
            dossier["salary"] = pay
    return dossier


def listed_dossier(posting: Any, identity_key: str, company: str, board: str) -> dict[str, Any]:
    """The dossier of a posting listed by an ATS board API without its text (open, not read yet)."""
    dossier: dict[str, Any] = {
        "id": identity_key, "url": posting.apply_url, "status": "listed", "title": _short(posting.title),
        "company": employer_name(company, posting.apply_url), "location": _short(posting.location),
        "remote": _short(posting.remote_hint, 120), "board": board,
    }
    if posting.posted_at:
        dossier["posted"] = str(posting.posted_at)[:10]
    return dossier


def failed_dossier(url: str, status: str, reason: str = "", identity_key: str = "") -> dict[str, Any]:
    """The dossier of a URL that gave no posting (``closed``, ``failed``, ``unusable``, ``rejected``...)."""
    dossier: dict[str, Any] = {"url": url, "status": status}
    if identity_key:
        dossier["id"] = identity_key
    if reason:
        dossier["reason"] = _short(reason, 120)
    return dossier
