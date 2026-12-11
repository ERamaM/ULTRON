"""Explicit ATS requisition identities and conservative aliases for blind experiments."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import NamedTuple
from urllib.parse import parse_qsl, urlsplit

from ultron.core.ats.board_policy import board_is_valid
from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import (
    GREENHOUSE_BOARD_HOSTS,
    GREENHOUSE_RESERVED,
    extract_seed_from_url,
    infer_vendor_from_host,
)
from ultron.core.job_identity import CanonicalJobIdentity, canonical_job_identity
from ultron.core.models import COMPANY_NOT_FOUND, TITLE_NOT_FOUND
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.seeds.naming import registrable_domain
from ultron.seeds.ownership import company_key, company_keys

_PLACEHOLDER_COMPANIES = {"", COMPANY_NOT_FOUND, "not found", "unknown", "n/a", "company not found", "confidential",
                          "confidential company", "undisclosed", "stealth", "stealth startup"}


def _fold(text: str) -> str:
    return " ".join(str(text or "").casefold().split())


class BoardRequisition(NamedTuple):
    """An explicitly identified requisition on a known ATS board."""

    board: str
    identity: str


@dataclass(frozen=True, slots=True)
class PoolIdentity:
    """A row's canonical key and the evidence, if any, for cross-URL pooling."""

    key: str
    alias: str = ""
    job_id: str = ""
    legacy_key: str = ""
    domain: str = ""
    company: str = ""
    title: str = ""
    requisition: BoardRequisition | None = None


def _regional_key(legacy_key: str, region: str) -> str:
    return legacy_key.replace("id:greenhouse:", f"id:greenhouse-region:{region}:", 1)


def prior_ids(identity: PoolIdentity, known: dict[str, str]) -> set[str]:
    """Reuse old unscoped Greenhouse IDs only until that requisition records a region-scoped key."""
    if identity.key in known:
        return {known[identity.key]}
    legacy = identity.legacy_key
    if legacy in known and not any(_regional_key(legacy, region) in known for region in ("eu", "us")):
        return {known[legacy]}
    return set()


def _has_numeric_id(value: str) -> bool:
    return value.isascii() and value.isdigit()


def _hosted_posting(path: str, board: str, number: str, pairs: list[tuple[str, str]]) -> bool:
    path = path.casefold()
    if path == "/embed/job_app":
        return ([value.casefold() for name, value in pairs if name.casefold() == "for"] == [board]
                and [value for name, value in pairs if name.casefold() == "token"] == [number])
    return path in {f"/{board}/jobs/{number}", f"/{board}/job/{number}", f"/{board}/embed/jobs/{number}"}


def _greenhouse_identity(
    url: str, key: str, company: str, title: str,
) -> PoolIdentity | None:
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    params = [value for name, value in pairs if name.casefold() == "gh_jid"]
    hosted = key.startswith("id:greenhouse:")
    if not hosted and not params:
        return None
    if parts.port is not None and parts.port != (443 if parts.scheme == "https" else 80):
        return PoolIdentity(key)
    if hosted:
        _, _, board, number = key.split(":", 3)
        if (host in GREENHOUSE_BOARD_HOSTS and board not in GREENHOUSE_RESERVED and board != host
                and board_is_valid("greenhouse", board) and _has_numeric_id(number)
                and (not params or params == [number]) and _hosted_posting(parts.path, board, number, pairs)):
            region = "eu" if ".eu." in host else "us"
            return PoolIdentity(_regional_key(key, region), job_id=number, legacy_key=key,
                                company=company_key(company), title=title)
        return PoolIdentity(key)
    if len(params) != 1 or not _has_numeric_id(params[0]) or not key.startswith("id:url:"):
        return PoolIdentity(key)
    domain = registrable_domain(host)
    employer = domain.partition(".")[0].replace("-", "")
    return PoolIdentity(key, job_id=params[0], domain=domain if employer in company_keys(company) else "",
                        company=company_key(company), title=title)


def ats_board_key(url: str) -> str:
    """Parse a board locator from a recognized ATS vendor's URL."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return ""
    if not infer_vendor_from_host(host or ""):
        return ""
    seed = extract_seed_from_url(url, "")
    return ":".join(seed_identity(seed.ats, seed.board_identifier)) if seed else ""


def _path_requisition(url: str, vendor: str) -> str:
    """Use a job path instead of generic query IDs or a Workday site/segment name."""
    parts = urlsplit(url)
    if vendor == "workday":
        segments = parts.path.split("/")
        marker = next((index for index, segment in enumerate(segments) if segment.casefold() in {"job", "details"}), -1)
        if marker == -1:
            return ""
        parts = parts._replace(path="/" + "/".join(segments[marker:]))
    return canonical_job_identity(parts._replace(query="").geturl()).identity_key


def _board_requisition(url: str, canonical: CanonicalJobIdentity) -> BoardRequisition | None:
    if canonical.fallback_reason or canonical.identity_key.startswith("url:"):
        return None
    if urlsplit(canonical.canonical_url).port is not None:
        return None  # The canonical URL already drops the default port.
    vendor, _, _ = canonical.identity_key.partition(":")
    if vendor == "greenhouse":
        hosted = _greenhouse_identity(canonical.canonical_url, f"id:{canonical.identity_key}", "", "")
        if hosted and hosted.legacy_key and ats_board_key(url):
            return BoardRequisition(hosted.key.rpartition(":")[0], hosted.job_id)
        return None

    board = ats_board_key(url)
    if not board.startswith(f"{vendor}:") or vendor == "recruitee":
        # Recruitee's mutable title slug does not establish a conflict.
        return None
    identity = canonical.identity_key
    if vendor in {"workday", "personio"}:
        # A generic ID on a board/search query is weaker than a requisition in its job path.
        identity = _path_requisition(canonical.canonical_url, vendor)
    if vendor == "personio" and not _has_numeric_id(identity.rpartition(":")[2]):
        return None
    return BoardRequisition(board, identity) if identity.startswith(f"{vendor}:") else None


def board_requisition(url: str) -> BoardRequisition | None:
    """Return explicit stable requisition evidence for a hosted ATS URL."""
    return _board_requisition(url, canonical_job_identity(url)) if url else None


def row_identity(row: dict[str, str]) -> PoolIdentity:
    """Use canonical URL identity; keep explicit Greenhouse IDs out of fuzzy alias chains."""
    canonical = canonical_job_identity(row["apply_url"])
    key = "id:" + canonical.identity_key
    company = _fold(row.get("company", ""))
    if company in _PLACEHOLDER_COMPANIES:
        company = ""
    title = _fold(row["title"])
    alias_title = "" if title == TITLE_NOT_FOUND else normalize_title_for_dedup(row["title"])
    if not canonical.fallback_reason:
        greenhouse = _greenhouse_identity(canonical.canonical_url, key, company, title if alias_title else "")
        if greenhouse is not None:
            return greenhouse
    location = _fold(row.get("location", ""))
    alias = f"alias:{company}|{alias_title}|{location}" if company and alias_title and location else ""
    return PoolIdentity(key, alias=alias, requisition=_board_requisition(row["apply_url"], canonical))


def confirmed_greenhouse_groups(identities: Iterable[PoolIdentity]) -> dict[str, set[str]]:
    """One hosted region/board, one employer domain and unanimous company/title for each copy group."""
    candidates: dict[str, set[PoolIdentity]] = defaultdict(set)
    for identity in identities:
        if identity.job_id:
            candidates[identity.job_id].add(identity)

    confirmed = {}
    for group in candidates.values():
        hosted = {item.key for item in group if item.legacy_key}
        copies = {item.domain for item in group if not item.legacy_key}
        facts = {(item.company, item.title) for item in group}
        if len(hosted) == len(copies) == len(facts) == 1 and "" not in copies and all(next(iter(facts))):
            anchor = next(iter(hosted))
            confirmed[anchor] = {item.key for item in group}
    return confirmed
