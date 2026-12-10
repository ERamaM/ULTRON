"""Postings an employer lists twice with the same text: one evaluation slot for both.

Some boards list one job under two titles, the second with a qualifier ("Finance Business Partner" and "Finance
Business Partner (Revenue & Product)"), with the same text and the same location. ``same_text_copies`` finds such
pairs before evaluation; the first posting listed is evaluated and the other is discarded as its copy. Postings of
one job in different locations are never merged here: their location decides eligibility (finalize merges remote
location variants itself).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.rules.term_matching import normalize_text
from ultron.seeds.naming import company_key

# A text this short is a teaser, not a posting body: two teasers can match by chance.
MIN_COPY_TEXT_CHARS = 400
_NON_WORD_RE = re.compile(r"\W+")


def _text_key(body: str, titles: Sequence[str]) -> str:
    """The body's words, without the lines that only name one of ``titles`` (alone or after the company)."""
    names = {_NON_WORD_RE.sub(" ", normalize_text(title)).strip() for title in titles}
    kept = []
    for line in str(body or "").splitlines():
        words = _NON_WORD_RE.sub(" ", normalize_text(line)).strip()
        if words and not any(words == name or words.endswith(f" {name}") for name in names if name):
            kept.append(words)
    return " ".join(kept)


def _titles_related(first: str, second: str) -> bool:
    """One normalized title is the other followed by more words ("finance business partner revenue product")."""
    shorter, longer = sorted((normalize_title_for_dedup(first), normalize_title_for_dedup(second)), key=len)
    return bool(shorter) and (longer == shorter or longer.startswith(f"{shorter} "))


def _same_text(first: dict, second: dict) -> bool:
    titles = (str(first.get("title") or ""), str(second.get("title") or ""))
    text = _text_key(str(first.get("body_text") or ""), titles)
    return len(text) >= MIN_COPY_TEXT_CHARS and text == _text_key(str(second.get("body_text") or ""), titles)


def same_text_copies(rows: Sequence[dict]) -> dict[int, str]:
    """Positions of postings that repeat an earlier posting of the same employer, with that posting's identity key.

    A copy names the same company and location, a related title (``_titles_related``) and the same text once the
    lines naming either title are left out.
    """
    groups: dict[tuple[str, str], list[int]] = {}
    for index, row in enumerate(rows):
        job = row.get("job") or {}
        company = company_key(str(job.get("company") or ""))
        if company:
            groups.setdefault((company, str(job.get("location") or "").strip().casefold()), []).append(index)
    copies: dict[int, str] = {}
    for members in groups.values():
        for position, index in enumerate(members):
            job = rows[index].get("job") or {}
            original = next((other for other in members[:position] if other not in copies and _titles_related(
                str((rows[other].get("job") or {}).get("title") or ""), str(job.get("title") or ""))
                and _same_text(rows[other].get("job") or {}, job)), None)
            if original is not None:
                copies[index] = str(rows[original].get("identity_key") or "")
    return copies
