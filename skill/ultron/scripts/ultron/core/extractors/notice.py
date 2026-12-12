"""Evidence in one employer-published vacancy notice, independent of the file reader and run state."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date

from ultron.core.extractors.base import posting_places
from ultron.core.extractors.notice_labels import DOCUMENT_NUMBER_LABELS, OTHER_EVENTS
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.models import CandidateUrl, ExtractedJob
from ultron.core.rules.hard_filters_data import ROLE_LEVEL_WORDS, STUDENT_LEVEL_TITLE_TERMS
from ultron.core.rules.seniority_levels import JUNIOR_LEVEL_TERMS
from ultron.core.rules.term_matching import find_terms, normalize_text

EMPLOYER_DOCUMENT = "employer_document"
_DATE = re.compile(r"(?<![\d./-])([0-9]{1,4})([./-])([0-9]{1,2})\2([0-9]{1,4})(?!\d|[./-]\d)")
_REFERENCE = r"[A-Z]{1,12}-[0-9]{2,24}"
_TRAILING_REFERENCE = re.compile(r"[/|]\s{0,8}(" + _REFERENCE + r")\s{0,8}\Z")
_REFERENCE_TOKEN = re.compile(r"(?<![\w-])" + _REFERENCE + r"(?![\w-])")
_CODE_TOKEN = re.compile(r"(?<![\w/-])[^\W_][\w/-]{2,38}[^\W_](?![\w/-])")
_LEVELS = ROLE_LEVEL_WORDS.union(STUDENT_LEVEL_TITLE_TERMS, JUNIOR_LEVEL_TERMS)
_MAX_QUOTE = 240
_TITLE_SEPARATOR = re.compile(r" (?:[-–—/|] |\()")


def _calendar_date(match: re.Match[str]) -> date | None:
    first, _, middle, last = match.groups()
    if len(first) == 4 and len(last) <= 2:
        year, month, day = int(first), int(middle), int(last)
    elif len(last) == 4 and len(first) <= 2:
        # Without a locale, 03/04 cannot establish either application deadline.
        day, month, year = int(first), int(middle), int(last)
        if day <= 12 and month <= 12 and day != month:
            return None
        if month > 12:
            day, month = month, day
    else:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def _level(header: list[str], index: int) -> str:
    if 0 <= index < len(header):
        line = header[index].strip(" -:–—().")
        if normalize_text(line) in _LEVELS:
            return line
    return ""


def _posted_label(header: list[str], title: str, *, levels: bool = True) -> str:
    """Match an entire line or a wrapped title, never a mention within another job."""
    for i, line in enumerate(header):
        for after, label in ((i + 1, line), (i + 2, " ".join(header[i:i + 2]))):
            if label.casefold() != title.casefold():
                continue
            if levels:
                return " ".join(filter(None, (_level(header, i - 1), label, _level(header, after))))
            return label
    return ""


def _heading(lines: list[str], title: str, location: str) -> str:
    header = [collapse_whitespace(line) for line in lines[:10]]
    title = collapse_whitespace(title)
    if full := _posted_label(header, title):
        return full
    # Search cards often concatenate the heading with a separately printed reference, city or unit.
    parts = _TITLE_SEPARATOR.split(title, maxsplit=1)
    if len(parts) != 2 or not (posted := _posted_label(header, parts[0])):
        return ""
    detail = parts[1].removesuffix(")").strip()
    if not detail:
        return ""
    if find_terms(location.casefold(), (detail.casefold(),)):
        return posted
    if sum(c.isdigit() for c in detail) >= 2 and find_terms(" ".join(header).casefold(), (detail.casefold(),)):
        return posted
    # Keep a separate qualification visible to level and role filters, even when printed on its own line.
    if unit := _posted_label(header, detail, levels=False):
        if find_terms(posted, (unit,)):
            return posted
        return f"{posted} / {unit}"
    return ""


def _place_lines(lines: list[str]) -> list[str]:
    # Dated references and their running headers may look like a region code. Preserve workplace and mode.
    references = {
        ref[1] for line in lines[:10] if _DATE.search(line) and (ref := _TRAILING_REFERENCE.search(line))
    }
    if not references:
        return lines
    return [_REFERENCE_TOKEN.sub(lambda m: "" if m[0] in references else m[0], line) for line in lines]


def notice_job(item: CandidateUrl, text: str, *, today: date) -> ExtractedJob | None:
    """Require the employer, title and a possible future date before asking for a manual reading."""
    lines = text.splitlines()
    if not item.company_hint or not find_terms(collapse_whitespace(text).casefold(), (item.company_hint.casefold(),)):
        return None
    if not any((day := _calendar_date(m)) and day > today for m in _DATE.finditer(text)):
        return None
    location, remote = posting_places(_place_lines(lines))
    if not item.hit_title or not (title := _heading(lines, item.hit_title, location)):
        return None
    return ExtractedJob(
        apply_url=item.normalized_url, domain=item.domain, title=title, company=item.company_hint,
        location=location, remote_text=remote, body_text=text, is_open_hint=False,
    )


def _quote(evidence: dict, key: str, body: str) -> str:
    value = evidence.get(key)
    if not isinstance(value, str) or len(value) > _MAX_QUOTE:
        return ""
    text = collapse_whitespace(value)
    return text if sum(c.isalpha() for c in text) >= 4 and text in body else ""


def _stamp(entry: dict, purpose: str) -> str:
    data = json.dumps([entry["identity_key"], entry["job"], purpose], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def review_token(run_id: str, entry: dict) -> str:
    """Bind the pending review to this run and the content actually shown to the reader."""
    return _stamp(entry, f"review:{run_id}")[:24]


def _letters(text: str) -> str:
    return "".join(char for char in text.casefold() if char.isalnum())


def _independent(quote: str, closing: str, job: dict, body: str) -> bool:
    key = _letters(quote)
    if not key or key in _letters(closing) or _letters(closing) in key:
        return False
    if any(key in _letters(job.get(field) or "") for field in ("title", "company", "location", "remote_text")):
        return False
    start, end = body.find(quote), body.find(closing)
    return start + len(quote) <= end or end + len(closing) <= start


def _application_reference(text: str, how: str, code: object) -> str:
    """Bind the reviewer's optional vacancy identifier to the header and the cited instructions."""
    if not isinstance(code, str) or not 4 <= len(code) <= 40 or not _CODE_TOKEN.fullmatch(code):
        return ""
    if not any(c.isalpha() for c in code) or sum(c.isdigit() for c in code) < 2:
        return ""
    # Stop before the instructions even on a short, one-page notice.
    start = collapse_whitespace(text).index(how)
    lines = text.splitlines()[:10]
    if any(code in line and find_terms(line.partition(code)[0][-80:], DOCUMENT_NUMBER_LABELS) for line in lines):
        return ""
    header = collapse_whitespace(" ".join(lines))[:start]
    for part in (header, how):
        matches = {word for word in _CODE_TOKEN.findall(part)
                   if any(c.isalpha() for c in word) and sum(c.isdigit() for c in word) >= 2}
        if matches != {code}:
            return ""
    return hashlib.sha256(code.casefold().encode()).hexdigest()


def approval(entry: dict, evidence: object, *, today: date) -> dict | None:
    """Check the agent's two quotations. Only the reviewer can attest to what the date and instructions mean."""
    if not isinstance(evidence, dict):
        return None
    body = collapse_whitespace(entry["job"]["body_text"])
    closing = _quote(evidence, "deadline_quote", body)
    how = _quote(evidence, "application_quote", body)
    if not closing or not _independent(how, closing, entry["job"], body):
        return None
    dates = list(_DATE.finditer(closing))
    if len(dates) != 1 or not (end := _calendar_date(dates[0])) or end <= today:
        return None
    # Recheck boundaries at the quoted position. Another date elsewhere cannot validate a partial quote.
    pos = body.index(closing) + dates[0].start()
    # A short quotation can omit a conflicting label immediately before the cited date.
    prefix = body[max(0, pos - 120):pos]
    prefix = _DATE.split(prefix)[-1].rpartition(".")[-1]
    if find_terms(prefix, OTHER_EVENTS) or find_terms(closing, OTHER_EVENTS):
        return None
    if not (match := _DATE.match(body, pos)) or match[0] != dates[0][0]:
        return None
    deadline = end.isoformat()
    reference = _application_reference(entry["job"]["body_text"], how, evidence.get("opening_reference"))
    return {"deadline": deadline, "reference": reference, "stamp": _stamp(entry, f"{deadline}:{reference}")}


def current_approval(entry: dict, proof: object, *, today: date) -> bool:
    """An approval applies only to that document and only before the closing day."""
    if not isinstance(proof, dict):
        return False
    deadline = proof.get("deadline")
    reference = proof.get("reference")
    return (isinstance(deadline, str) and deadline > today.isoformat() and isinstance(reference, str)
            and proof.get("stamp") == _stamp(entry, f"{deadline}:{reference}"))
