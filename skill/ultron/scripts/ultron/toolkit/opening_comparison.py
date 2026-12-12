"""Show what differs between same-role Quick readings without treating every publication as a vacancy."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from ultron.core.discovery.url_filter import domain_of
from ultron.core.extractors.text import BODY_SCAN_LIMIT, evidence_sentences
from ultron.core.models import COMPANY_NOT_FOUND, TITLE_NOT_FOUND
from ultron.core.ranker.lexical import review_role
from ultron.core.rules.term_matching import normalize_text
from ultron.toolkit.evidence_cache import gather_identity

_QUOTE_WIDTH = 260
_MAX_QUOTES = 4
_WORD = re.compile(r"\w+")


def _words(text: str) -> str:
    return " ".join(_WORD.findall(normalize_text(text)))


def _source(record: dict) -> str:
    if record.get("source_type") == "ats_api":
        return record.get("source_key") or ""
    return f"{record.get('source_type')}@{domain_of(record['url'])}"


def _requisition(record: dict) -> str:
    if record.get("source_type") == "ats_api" and not record.get("unverified_employer"):
        return record.get("provider_job_key") or ""
    return ""


def _body(record: dict) -> str:
    return record.get("job", {}).get("body_text", "")[:BODY_SCAN_LIMIT]


@dataclass(slots=True)
class _Read:
    sentences: dict[str, str]
    tokens: set[str]
    longer: bool


def _read(record: dict) -> _Read:
    text = _body(record)
    sentences = {_words(line): line for line in evidence_sentences(text)}
    return _Read(sentences, set(_words(text).split()), len(record["job"]["body_text"]) > BODY_SCAN_LIMIT)


def _piece(line: str, other: set[str]) -> tuple[bool, str]:
    # Prioritize the location of a differing number even when the vacancy code is well beyond the role excerpt.
    first = None
    numeric = False
    for word in _WORD.finditer(line):
        if normalize_text(word[0]) in other:
            continue
        if first is None:
            first = word.start()
        if any(c.isdigit() for c in word[0]):
            first, numeric = word.start(), True
            break
    start = min(max(0, len(line) - _QUOTE_WIDTH), max(0, (first or 0) - _QUOTE_WIDTH // 2))
    return numeric, line[start:start + _QUOTE_WIDTH]


def _quotes(current: _Read, other: _Read) -> tuple[list[str], bool]:
    pieces = []
    partial = current.longer
    for key, line in current.sentences.items():
        if key and key not in other.sentences:
            pieces.append(_piece(line, other.tokens))
            partial |= len(line) > _QUOTE_WIDTH
    pieces.sort(key=lambda item: not item[0])
    return [quote for _, quote in pieces[:_MAX_QUOTES]], partial or len(pieces) > _MAX_QUOTES


@dataclass(slots=True)
class _Family:
    first: dict
    signatures: set[str] = field(default_factory=set)
    requisitions: set[str] = field(default_factory=set)
    original: _Read | None = None

    def compare(self, record: dict) -> dict | None:
        """Return two-sided evidence for review, never a judgment about the posting."""
        previous, current = _requisition(self.first), _requisition(record)
        signature = gather_identity(_words(_body(record)))
        if not self.signatures:
            self.signatures.add(gather_identity(_words(_body(self.first))))
            self.requisitions.add(previous)
        if current and current in self.requisitions:
            return None
        distinct = bool(previous and current)
        if not distinct and signature in self.signatures:
            return None
        self.signatures.add(signature)
        self.requisitions.add(current)
        self.original = self.original or _read(self.first)
        reading = _read(record)
        earlier, a_cut = _quotes(self.original, reading)
        now, b_cut = _quotes(reading, self.original)
        if not (distinct or earlier or now):
            return None
        return {"id": self.first["identity_key"], "earlier": earlier, "current": now,
                "different_requisitions": distinct, "excerpts_omitted": a_cut or b_cut}


def _key(dossier: dict, row: dict) -> tuple[str, ...] | None:
    if dossier["status"] != "open" or not _body(row):
        return None
    company, title, location = review_role(dossier)
    if not company or not title or company == normalize_text(COMPANY_NOT_FOUND) or title == normalize_text(TITLE_NOT_FOUND):
        return None
    source = _source(row)
    return (company, title, location, source) if source else None


def comparisons(ranked: list[dict], alternatives: list[dict], evidence: list[dict]) -> Iterator[tuple[dict, dict]]:
    """Compare only complete readings of the same role, at the same place and from the same source."""
    families = {}
    for dossier, record in zip(ranked, evidence[:len(ranked)], strict=True):
        if key := _key(dossier, record):
            families[key] = _Family(record)
    for dossier, record in zip(alternatives, evidence[len(ranked):], strict=True):
        family = families.get(_key(dossier, record))
        if family and (contrast := family.compare(record)):
            yield {**dossier, "compare_with": contrast}, record
