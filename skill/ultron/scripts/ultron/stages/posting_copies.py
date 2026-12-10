"""Postings an employer lists twice with the same text: one evaluation slot for both.

Some boards list one job under two titles, the second with a qualifier ("Finance Business Partner" and "Finance
Business Partner (Revenue & Product)"), with the same text and the same location. ``same_text_copies`` finds such
pairs before evaluation; the employer's own vendor-API posting, else the first listed, is evaluated and the other is
discarded as its copy. Postings of one job in different locations are never merged here: their location decides
eligibility (finalize merges remote location variants itself).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Collection, Sequence

from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.rules.term_matching import normalize_text
from ultron.seeds.naming import company_key

# A text this short is a teaser, not a posting body: two teasers can match by chance.
MIN_COPY_TEXT_CHARS = 400
# Bounds that keep the pass linear on hostile boards: only this much of a body is compared, and only this many
# postings of one company and location are checked against each other.
MAX_COPY_TEXT_CHARS = 20_000
MAX_GROUP_POSTINGS = 80
_NON_WORD_RE = re.compile(r"\W+")
# A pay line names pay ("salary", "compensation", "gross/yearly"); only its compensation amounts, a figure tied to a
# currency or a "k" (a range included), are left out of the comparison, so one job listed twice with two pay ranges is
# still one job (PVcase listed "Finance Business Partner" at 38,000 - 50,000 EUR and the same text as "Finance
# Business Partner (Revenue & Product)" at 38,000 - 60,000 EUR). Any other figure, "3+ years" or a "EUR 5 million"
# budget, still tells two postings apart. Every pattern is linear: no nested or overlapping repetition.
_PAY_WORD_RE = re.compile(
    r"\b(?:salary|salaries|pay|compensation|remuneration|gross|brutto|bruto|yearly|annual|annually|per annum"
    r"|per year|per month|ote|gehalt|jahresgehalt|salario|sueldo|retribuci[oó]n|remuneraci[oó]n)\b",
    re.IGNORECASE,
)
_CURRENCY = r"(?:[€$£]|\b(?:eur|euros?|usd|gbp|chf|pln|sek|nok|dkk)\b)"
_AMOUNT = (rf"(?:{_CURRENCY}\s?)?\d+(?:[.,']\d{{3}})*(?:[.,]\d{{1,2}})?"
           r"(?!\s?(?:m|mm|bn|million|billion|mio|mrd)\b)\s?k?\b" rf"(?:\s?{_CURRENCY})?")
_PAY_AMOUNT_RE = re.compile(rf"{_AMOUNT}(?:\s?(?:-|–|to|bis)\s?{_AMOUNT})?", re.IGNORECASE)
_PAY_MARKER_RE = re.compile(rf"{_CURRENCY}|\dk\b|\d\sk\b", re.IGNORECASE)


def _mask_pay_amounts(line: str) -> str:
    """``line`` with its compensation amounts replaced by one placeholder when it is a pay line, else unchanged."""
    if not _PAY_WORD_RE.search(line):
        return line
    return _PAY_AMOUNT_RE.sub(lambda match: " payamount " if _PAY_MARKER_RE.search(match.group()) else match.group(),
                              line)


def _text_key(body: str, titles: Sequence[str]) -> str:
    """The body's words, without the lines that only name one of ``titles`` (alone or after the company) and without
    the compensation amounts of pay lines."""
    names = {_NON_WORD_RE.sub(" ", normalize_text(title)).strip() for title in titles}
    kept = []
    for line in str(body or "").splitlines():
        words = _NON_WORD_RE.sub(" ", normalize_text(line)).strip()
        if words and not any(words == name or words.endswith(f" {name}") for name in names if name):
            kept.append(_NON_WORD_RE.sub(" ", normalize_text(_mask_pay_amounts(line))).strip())
    return " ".join(kept)


def _titles_related(first: str, second: str) -> bool:
    """One normalized title is the other followed by more words ("finance business partner revenue product")."""
    shorter, longer = sorted((normalize_title_for_dedup(first), normalize_title_for_dedup(second)), key=len)
    return bool(shorter) and (longer == shorter or longer.startswith(f"{shorter} "))


def _text_digest(job: dict, titles: Sequence[str]) -> str:
    """A digest of the bounded body without the lines naming any of ``titles``, or ``""`` for a teaser."""
    text = _text_key(str(job.get("body_text") or "")[:MAX_COPY_TEXT_CHARS], titles)
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if len(text) >= MIN_COPY_TEXT_CHARS else ""


def _employer_first(rows: Sequence[dict], members: list[int]) -> list[int]:
    """``members`` with the employer's own vendor-API postings first, each part in listing order."""
    return sorted(members, key=lambda index: (rows[index].get("candidate") or {}).get("source_type") != "ats_api")


def same_text_copies(rows: Sequence[dict], skip: Collection[int] = ()) -> dict[int, str]:
    """Positions of postings that repeat another posting of the same employer, with that posting's identity key.

    A copy names the same company and location, a related title (``_titles_related``) and the same text once the
    lines naming either title, and the compensation amounts of pay lines, are left out. The employer's own vendor-API postings are the originals before any
    other listing, then the first listed. Positions in ``skip`` (already discarded) are neither copies nor originals.
    """
    groups: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(rows):
        job = row.get("job") or {}
        company = company_key(str(job.get("company") or ""))
        if company and index not in skip:
            groups.setdefault((company, str(job.get("location") or "").strip().casefold()), []).append(index)
    copies: dict[int, str] = {}
    for members in groups.values():
        ordered = _employer_first(rows, members)[:MAX_GROUP_POSTINGS]
        titles = [str((rows[index].get("job") or {}).get("title") or "") for index in ordered]
        unique_titles = list(dict.fromkeys(titles))
        digests = [_text_digest(rows[index].get("job") or {}, unique_titles) for index in ordered]
        for position, index in enumerate(ordered):
            if not digests[position]:
                continue
            original = next((ordered[earlier] for earlier in range(position) if ordered[earlier] not in copies
                             and digests[earlier] == digests[position]
                             and _titles_related(titles[earlier], titles[position])), None)
            if original is not None:
                copies[index] = str(rows[original].get("identity_key") or "")
    return copies
