"""Postings an employer lists twice with the same text: one evaluation slot for both.

Some boards list one job under two titles, the second with a qualifier ("Finance Business Partner" and "Finance
Business Partner (Revenue & Product)"), with the same text and the same location. ``same_text_copies`` finds such
pairs before evaluation; the employer's own vendor-API posting, else the first listed, is evaluated and the other is
discarded as its copy. Postings of one job in different locations are not merged by ``same_text_copies``: their
location decides eligibility (finalize merges remote location variants itself). ``location_copies`` merges them only
for a remote-only profile, among the postings already queued for the agent (after the place-scope gate), so one
agent slot covers a job listed once per city; the representative records the other cities. For any other profile
each city stays a job of its own, but ``cap_requisition_copies`` keeps at most ``MAX_REQUISITION_COPIES`` rows of one
requisition text in the final shortlist (A/B session rn1: one agency listed the same nursing job in 28 towns).

``same_job_id_copies`` finds a web find whose URL carries the numeric job id of the same employer's vendor-API posting
("canonical.com/careers/5830044/..." and ``greenhouse:canonical:5830044``): one job under two URLs, whatever their
texts and locations say. The board posting is evaluated and the web find is discarded as its copy.

``same_job_url_copies`` finds postings whose URLs on one host end in the same numeric job id under different slug
text ("careers.ensto.com/jobs/8773918-materials-engineer" and ".../jobs/8773918-materials-engineer-materiaali-insinoori",
session ab-mat1): an employer-hosted board with no ``vendor:board:id`` identity and a web find of the same job. The
vendor-API posting, else the first listed, is evaluated and the other is discarded as its copy.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Hashable, Sequence
from urllib.parse import urlsplit

from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.core.rules.geography import listed_countries
from ultron.core.rules.term_matching import normalize_text
from ultron.seeds.naming import company_key, domain_slug

# A text this short is a teaser, not a posting body: two teasers can match by chance.
MIN_COPY_TEXT_CHARS = 400
# Bounds that keep the pass linear on hostile boards: only this much of a body is compared, and only this many
# postings of one company and location are checked against each other.
MAX_COPY_TEXT_CHARS = 20_000
MAX_GROUP_POSTINGS = 80
_NON_WORD_RE = re.compile(r"\W+")
# A job id is a whole number of this many digits in a URL's path or query: shorter numbers are years or page numbers.
# Bounded and anchored on non-alphanumerics, so the scan stays linear.
_JOB_ID_RE = re.compile(r"(?<![0-9A-Za-z])\d{5,20}(?![0-9A-Za-z])")
# The parts of a URL's last path segment ("8773918-materials-engineer"): a job id is the first of them.
_SLUG_PART_RE = re.compile(r"[-_.]")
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
# An amount never starts inside a digit run, so a long run of digits is tried once, not from every offset.
_AMOUNT = (rf"(?:{_CURRENCY}\s?)?(?<![\d.,'])\d+(?:[.,']\d{{3}})*(?:[.,]\d{{1,2}})?"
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


def _url_job_ids(url: str) -> set[str]:
    """Whole numbers of five digits or more in the path and query of ``url``."""
    try:
        parts = urlsplit(str(url or ""))
    except ValueError:
        return set()
    return set(_JOB_ID_RE.findall(f"{parts.path}?{parts.query}"[:2_000]))


def _board_posting_id(row: dict) -> str:
    """The numeric job id of a vendor-API posting: the last part of its ``vendor:board:id`` identity, else ``""``."""
    job_id = str(row.get("identity_key") or "").rsplit(":", 1)[-1]
    return job_id if _JOB_ID_RE.fullmatch(job_id) else ""


def _employer_names(row: dict) -> set[str]:
    """Keys the row's employer goes by: its company key and, for a board posting, its board identifier."""
    job = row.get("job") or {}
    names = {company_key(str(job.get("company") or ""))}
    source_key = str((row.get("candidate") or {}).get("source_key") or "")
    if source_key.count(":") == 1:
        names.add(company_key(source_key.split(":", 1)[1]))
    return {name for name in names if name}


def same_job_id_copies(rows: Sequence[dict], skip: Collection[int] = ()) -> dict[int, str]:
    """Positions of non-board postings whose URL carries the job id of the same employer's board posting, with that
    posting's identity key.

    The employer matches when the company keys agree or the web find's host names the board's employer
    (``canonical.com`` for ``greenhouse:canonical``). Board postings are never copies here, and positions in ``skip``
    (already discarded) are neither copies nor originals.
    """
    boards: dict[str, list[int]] = {}
    for index, row in enumerate(rows):
        job_id = _board_posting_id(row)
        if job_id and index not in skip and (row.get("candidate") or {}).get("source_type") == "ats_api":
            boards.setdefault(job_id, []).append(index)
    copies: dict[int, str] = {}
    if not boards:
        return copies
    for index, row in enumerate(rows):
        if index in skip or (row.get("candidate") or {}).get("source_type") == "ats_api":
            continue
        url = str((row.get("job") or {}).get("apply_url") or "")
        names = _employer_names(row) | {company_key(domain_slug(urlsplit(url).hostname or ""))} - {""}
        original = next((board for job_id in sorted(_url_job_ids(url)) for board in boards.get(job_id, ())
                         if names & _employer_names(rows[board])), None)
        if original is not None:
            copies[index] = str(rows[original].get("identity_key") or "")
    return copies


def _slug_job_id(url: str) -> tuple[str, str, str] | None:
    """``(host, parent path, job id)`` when the last path segment of ``url`` starts with a numeric job id and holds no
    other one ("/jobs/8773918-materials-engineer"); ``None`` otherwise, and on an aggregator host, which lists many
    employers. A trailing number ("/jobs/engineer-28001", a postcode or a date) is never read as the id. The parent path keeps apart the copies of one requisition a board lists per location
    ("/job/Madrid/Engineer_JR-161100" and "/job/Sevilla/Engineer_JR-161100"): their location decides eligibility."""
    try:
        parts = urlsplit(str(url or "")[:2_000])
        host = (parts.hostname or "").casefold().removeprefix("www.")
    except ValueError:
        return None
    pieces = [piece for piece in parts.path.split("/") if piece]
    segment = pieces[-1] if pieces else ""
    slug = _SLUG_PART_RE.split(segment)
    ids = [piece for piece in slug if _JOB_ID_RE.fullmatch(piece)]
    if not host or len(ids) != 1 or ids[0] != slug[0] or is_aggregator_host(host):
        return None
    return host, "/".join(pieces[:-1]).casefold(), ids[0]


def _row_slug_job_ids(row: dict) -> set[tuple[str, str, str]]:
    """The ``(host, parent path, job id)`` keys of a row's apply URL and the URL its candidate was found at."""
    candidate = row.get("candidate") or {}
    urls = ((row.get("job") or {}).get("apply_url"), candidate.get("normalized_url"), candidate.get("source_url"))
    return {key for url in urls if (key := _slug_job_id(str(url or ""))) is not None}


def same_job_url_copies(rows: Sequence[dict], skip: Collection[int] = ()) -> dict[int, str]:
    """Positions of postings whose URL ends in the same host, parent path and numeric job id as another posting's,
    with that posting's identity key.

    The employer's own vendor-API postings are the originals before any other listing, then the first listed.
    Positions in ``skip`` (already discarded) are neither copies nor originals.
    """
    keys = {index: _row_slug_job_ids(row) for index, row in enumerate(rows) if index not in skip}
    originals: dict[tuple[str, str, str], int] = {}
    copies: dict[int, str] = {}
    for index in _employer_first(rows, list(keys)):
        original = next((originals[key] for key in sorted(keys[index]) if key in originals), None)
        if original is not None:
            copies[index] = str(rows[original].get("identity_key") or "")
            continue
        for key in keys[index]:
            originals.setdefault(key, index)
    return copies


# How a queued posting's heuristic verdict ranks when one location copy represents the others: the best one stays.
_VERDICT_RANK = {"keep": 0, "unsure": 1}
_LOCATION_SPLIT_RE = re.compile(r"[;|/]")


def _board_of(identity_key: str) -> str:
    """The ``vendor:board`` of a vendor-API identity (``greenhouse:acme:123``), else ``""``."""
    parts = str(identity_key or "").split(":")
    return f"{parts[0]}:{parts[1]}" if len(parts) >= 3 and parts[0] != "url" and parts[1] else ""


# The last part of a title after a dash or bar ("Software Engineer - Aarhus, Denmark"), split linearly.
_TITLE_PART_SPLIT_RE = re.compile(r"\s[-–—|]\s")


def _title_and_place(title: str) -> tuple[str, str]:
    """``title`` without a trailing part that names a place ("Aarhus, Denmark"), and that part (``""`` without one).

    A/B session ab-fs2: one employer listed "Software Engineer, AI Data - <city>, <country>" in 35 cities.
    """
    parts = _TITLE_PART_SPLIT_RE.split(title[:300])
    if len(parts) > 1 and listed_countries(parts[-1]):
        return " - ".join(parts[:-1]), parts[-1]
    return title, ""


def _location_masked_digest(job: dict) -> str:
    """A digest of the bounded body without the words of the posting's own location, or ``""`` for a teaser.

    Per-city copies of one job often name their city in the text ("Remote, Latin America - Salto, Uruguay"), and so
    does a title ending in its place, whose words are left out too, as are the compensation amounts of pay lines
    (``_mask_pay_amounts``): each country's copy may state its own pay range ("Salary range for this role is:
    30,000-120,000 USD/Year", session ab-fs2). Any other figure ("3+ years") still tells two jobs apart.
    """
    place_text = f"{str(job.get('location') or '')[:500]} {_title_and_place(str(job.get('title') or ''))[1]}"
    places = {word for word in _NON_WORD_RE.split(normalize_text(place_text)) if len(word) > 2}
    body = str(job.get("body_text") or "")[:MAX_COPY_TEXT_CHARS]
    masked = "\n".join(_mask_pay_amounts(line) for line in body.splitlines())
    words = [word for word in _NON_WORD_RE.split(normalize_text(masked)) if word and word not in places]
    text = " ".join(words)
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if len(text) >= MIN_COPY_TEXT_CHARS else ""


def requisition_key(identity_key: str, job: dict) -> tuple[str, str, str, str] | None:
    """The board, company, title (without a trailing place, ``_title_and_place``) and location-masked text digest one
    requisition's per-city postings share, or ``None`` for a posting with no vendor-API board, company, title or full
    text."""
    board = _board_of(identity_key)
    company = company_key(str(job.get("company") or ""))
    title = normalize_title_for_dedup(_title_and_place(str(job.get("title") or ""))[0])
    digest = _location_masked_digest(job) if board and company and title else ""
    return (board, company, title, digest) if digest else None


# The rows of one requisition text a shortlist keeps for an on-site or hybrid profile (best-ranked first).
MAX_REQUISITION_COPIES = 3


def cap_requisition_copies[T](
    rows: Sequence[T], key_of: Callable[[T], Hashable | None], limit: int = MAX_REQUISITION_COPIES,
) -> tuple[list[T], list[tuple[T, T]]]:
    """``rows`` (ranked) without the per-city copies of one requisition past the first ``limit``, and each copy left
    out paired with its group's first row, which lists the copies' places. Rows whose key is ``None`` all stay."""
    kept: list[T] = []
    dropped: list[tuple[T, T]] = []
    groups: dict[Hashable, list[T]] = {}
    for row in rows:
        key = key_of(row)
        members = groups.setdefault(key, []) if key is not None else None
        if members is not None and len(members) >= limit:
            dropped.append((row, members[0]))
            continue
        if members is not None:
            members.append(row)
        kept.append(row)
    return kept, dropped


def location_copies(entries: Sequence[dict], home_rank: Callable[[dict], tuple[int, ...]]) -> dict[int, int]:
    """Positions of queued postings that repeat another one in another city, mapped to the representative's position.

    A copy is a vendor-API posting of the same board, company and title whose text matches once each posting's own
    location words are left out. The representative has the best heuristic verdict, then the best ``home_rank`` for
    its job, then the most listed places, then the smallest apply URL. Only a remote-only profile may merge them, as
    finalize merges their rows (session ab-bk1: one role listed in 35 cities took 35 agent slots).
    """
    groups: dict[tuple[str, str, str, str], list[int]] = {}
    for index, entry in enumerate(entries):
        if (key := requisition_key(entry.get("identity_key", ""), entry.get("job") or {})) is not None:
            groups.setdefault(key, []).append(index)
    copies: dict[int, int] = {}
    for members in groups.values():
        if len(members) < 2:
            continue
        best = min(members, key=lambda index: (
            _VERDICT_RANK.get(str((entries[index].get("heuristic") or {}).get("verdict")), 2),
            home_rank(entries[index]["job"]),
            -len(_LOCATION_SPLIT_RE.split(str(entries[index]["job"].get("location") or "")[:2_000])),
            str(entries[index]["job"].get("apply_url") or ""),
        ))
        copies.update({index: best for index in members if index != best})
    return copies
