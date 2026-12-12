"""Board ownership: whether a guessed or page-linked ATS board belongs to the proposed company.

The company name an ATS tenant reports (``company_name``, ``company.name``) is written by whoever controls the
tenant, so it never proves ownership on its own: anyone can register a tenant at a predictable slug under another
employer's name. It can only rule a board out (it names another company) or rank one board above another.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Literal, Protocol

from ultron.seeds.naming import ascii_fold, company_key, core_company_words


class Claim(Protocol):
    """The proposal fields ownership is judged on (``seeds.proposal.Proposal`` provides them)."""

    company: str

# ``name_match``: the vendor reports the proposed company (unproven).
# ``ownership_unknown``: the vendor reports no name. ``wrong_tenant``: the vendor reports another company.
Ownership = Literal["name_match", "ownership_unknown", "wrong_tenant"]

# A name with one core word or a short key ("Acme", "Acme GmbH", "Nova") is shared by many companies.
_SHORT_COMPANY_KEY = 6
_TITLE_WORD_RE = re.compile(r"\w+")


def vendor_company_names(jobs) -> set[str]:
    """Company names the vendor reports in its postings (Greenhouse/Recruitee ``company_name``,
    ``companyName``), as company keys. Empty when it reports none."""
    names: set[str] = set()
    for job in list(jobs)[:20]:
        names.update(company_key(v) for v in _reported_names(job))
    names.discard("")
    return names


def vendor_company_display(jobs) -> str:
    """The first company name the vendor reports in its postings, as written ("" when none)."""
    for job in list(jobs)[:20]:
        for value in _reported_names(job):
            if company_key(value):
                return " ".join(value.split())
    return ""


def _reported_names(job) -> list[str]:
    raw = getattr(job, "raw_payload", None)
    if not isinstance(raw, dict):
        return []
    company = raw.get("company")
    values = (raw.get("company_name"), raw.get("companyName"),
              company.get("name") if isinstance(company, dict) else company)
    return [v for v in values if isinstance(v, str) and v.strip()]


def company_keys(company: str) -> set[str]:
    """The company key with and without legal forms ("acme", "acmegmbh" for "Acme GmbH")."""
    return {company_key(company), "".join(re.findall(r"[a-z0-9]+", ascii_fold(company)))} - {""}


def observed_company_keys(company: str) -> set[str]:
    """Preserve the complete name when transliteration would drop letters or numbers."""
    name = unicodedata.normalize("NFKC", company).casefold()
    if any(not c.isascii() and c.isalnum() and not ascii_fold(c) for c in name):
        return {" ".join(name.split())}
    return company_keys(name)


def is_short_name(company: str) -> bool:
    """Whether ``company`` has fewer than two core words or a short key, so many companies share it."""
    words = core_company_words(company)
    return len(words) < 2 or len("".join(words)) < _SHORT_COMPANY_KEY


def _title_words(title: str) -> str:
    return " ".join(_TITLE_WORD_RE.findall(str(title or "").casefold()))


def lists_title(jobs, title: str) -> bool:
    """Whether one of the board's postings has ``title`` (case, spacing and punctuation between words ignored:
    an aggregator's "Financial Controller - Lead" is the board's "Financial Controller Lead")."""
    wanted = _title_words(title)
    return bool(wanted) and any(_title_words(getattr(job, "title", "")) == wanted for job in jobs)


def guessed_board_ownership(p: Claim, jobs) -> Ownership:
    """Rank the board's self-reported employer against the proposed company."""
    names = vendor_company_names(jobs)
    if not names:
        return "ownership_unknown"
    return "name_match" if names & company_keys(p.company) else "wrong_tenant"


def linked_board_ownership(p: Claim, board: str, jobs) -> Ownership:
    """Rank a third-party page link without accepting it as employer evidence."""
    verdict = guessed_board_ownership(p, jobs)
    if verdict == "ownership_unknown" and board.lower().replace("-", "") not in company_keys(p.company):
        return "wrong_tenant"
    return verdict
