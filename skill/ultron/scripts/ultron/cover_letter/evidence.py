"""Select posting requirements and source-scoped CV proof for cover letters."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from ultron.core.privacy import redact
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.cv.claim_attribution import split_role_heading
from ultron.cv.experience import BULLET_PREFIX_RE, parse_date_ranges_from_lines, split_sections

_SENTENCE = re.compile(r"[\r\n]|(?<=[.!?])[ \t]{1,8}(?=[A-ZÀ-Þ])")
_WORD = re.compile(r"[^\W\d_]{4,32}")
_DOMAIN_SIGNALS = (
    "retrieval", "reranking", "ranking", "latency", "latencia", "throughput", "availability", "scalability",
    "cost", "costs", "coste", "evaluation", "evaluación", "serving", "compliance", "regulatory",
    "validación", "validation", "quality control", "manufacturing", "manufactura", "process control",
    "process improvement", "clinical", "patient care", "forecasting", "budgeting", "reporting", "trade-offs",
    "production", "deliverables",
)
_ACTION_SIGNALS = (
    "design", "implement", "optimize", "develop", "responsible for",
    "diseñar", "desarrollar", "optimizar", "mitigate", "must have", "responsibilities",
    "entwickeln", "anforderungen", "concevoir", "développer", "desenvolver", "requisiti", "sviluppare",
)
_TEAM_SIGNALS = (
    "our team", "team is building", "team builds", "team develops", "team operates", "you will join",
    "we build", "we are building", "our product", "our platform", "nuestro equipo", "nosso time",
    "notre équipe", "unser team", "il nostro team",
)
_TEAM_WORK = (
    "build", "builds", "building", "develop", "develops", "developing", "operates", "maintains",
    "designs", "runs", "delivers", "creates", "powers", "scaling", "develops", "desarrolla", "desenvolve",
    "développe", "entwickelt", "sviluppa",
)
_LOCATION_SIGNALS = (
    "remote", "hybrid", "on-site", "onsite", "eligible locations", "location", "based in", "must reside",
    "remoto", "híbrido", "presencial", "ubicación", "télétravail", "hybride", "standort", "ibrido",
)
_GENERIC = frozenset({
    "candidate", "experience", "requirements", "role", "work", "working", "team", "with", "using", "used",
    "platform", "systems", "solutions", "skills", "looking", "support", "include", "design",
    "implement", "develop", "responsibilities", "delivering", "have", "will", "from", "your", "years",
    "para", "sobre", "conhecimento", "experiencia", "requisitos", "responsabilidades", "equipe",
    "entwicklung", "kenntnisse", "competences", "competenze",
})
_META_PREFIXES = ("company:", "title:", "role:", "location:", "apply_url:")


@dataclass(frozen=True)
class _Proof:
    role_title: str
    employer: str
    date_range: str
    excerpt: str
    words: frozenset[str]


def _sentences(body: str) -> list[str]:
    fragments = (BULLET_PREFIX_RE.sub("", raw.strip()).strip() for raw in _SENTENCE.split(body[:60_000]))
    return list(dict.fromkeys(piece[:420] for piece in fragments if len(piece) >= 20))[:250]


def _lexical_terms(text: str) -> frozenset[str]:
    return frozenset(_WORD.findall(normalize_text(text))) - _GENERIC


def _shortlist(sentences: list[str], terms: Sequence[str]) -> list[tuple[str, tuple[str, ...]]]:
    options: list[tuple[int, str, tuple[str, ...]]] = []
    for sentence in sentences:
        if sentence.casefold().startswith(_META_PREFIXES):
            continue
        hits = tuple(find_terms(sentence, terms))
        signals = find_terms(sentence, (*_DOMAIN_SIGNALS, *_ACTION_SIGNALS))
        if hits or signals:
            options.append((2 * len(hits) + len(signals), sentence, hits))
    options.sort(key=lambda row: row[0], reverse=True)
    return [(sentence, hits) for _, sentence, hits in options[:5]]


def select_posting_evidence(body: str, terms: Sequence[str], location: str) -> dict:
    """Return bounded team, logistics and job requirements drawn from the actual posting."""
    sentences = _sentences(body)
    team = [sentence for sentence in sentences if find_terms(sentence, _TEAM_SIGNALS)
            and find_terms(sentence, _TEAM_WORK)]
    logistics = [sentence for sentence in sentences if find_terms(sentence, _LOCATION_SIGNALS)]
    return {
        "requirements": _shortlist(sentences, tuple(dict.fromkeys((*terms, *_DOMAIN_SIGNALS)))),
        "company_and_team": [str(redact(sentence)) for sentence in team[:2]],
        "work_mode_and_location": {
            "posting_location": str(redact(location)),
            "evidence": [str(redact(sentence)) for sentence in logistics[:3]],
        },
    }


def _is_body_sentence(line: str) -> bool:
    # Plain CV extracts can contain sentences without bullet markers. A short label or unfinished
    # line has ambiguous scope, so stop attributing evidence to the current dated role there.
    return line.endswith((".", "!", "?")) and len(line.split()) >= 5 and not (
        line.startswith("#") or "|" in line or " · " in line
    )


def _proof_candidates(cv_text: str, as_of: date) -> list[_Proof]:
    sections, _ = split_sections(cv_text)
    work = sections.get("experience", [])
    entries = parse_date_ranges_from_lines(work, as_of=as_of)
    candidates = []
    for index, entry in enumerate(entries):
        title, company = split_role_heading(entry.title_hint)
        if not title:
            continue
        end = entries[index + 1].heading_line_index if index + 1 < len(entries) else len(work)
        for raw in work[entry.line_index + 1:end]:
            line = raw.strip()
            if not line:
                continue
            prefix = BULLET_PREFIX_RE.match(line)
            if not prefix and not _is_body_sentence(line):
                break  # A plain undated heading can start another role, even without an employer separator.
            text = (line[prefix.end():] if prefix else line).strip()[:420]
            if len(text) >= 18:
                candidates.append(_Proof(title, company, entry.date_text, text, _lexical_terms(text)))
    return candidates


def _best_proof(requirement: str, terms: tuple[str, ...], candidates: list[_Proof]) -> dict | None:
    requirement_words = _lexical_terms(requirement)
    best = None
    best_score = 0
    for candidate in candidates:
        exact = find_terms(candidate.excerpt, terms)
        shared = requirement_words & candidate.words
        score = 3 * len(exact) + len(shared)
        if score <= best_score or (not exact and len(shared) < 2):
            continue
        best_score = score
        best = {
            "role_title": str(redact(candidate.role_title)),
            "employer": str(redact(candidate.employer)),
            "date_range": str(redact(candidate.date_range)),
            "source_excerpt": str(redact(candidate.excerpt)),
            "shared_terms": list(dict.fromkeys((*exact, *sorted(shared))))[:8],
        }
    return best


def match_requirements(requirements: list[tuple[str, tuple[str, ...]]], cv_text: str, *, as_of: date) -> list[dict]:
    """Pair each posting requirement with the best single attributable CV excerpt, if supported."""
    candidates = _proof_candidates(cv_text, as_of)
    return [{"requirement": str(redact(requirement)), "proof": _best_proof(requirement, terms, candidates)}
            for requirement, terms in requirements]
