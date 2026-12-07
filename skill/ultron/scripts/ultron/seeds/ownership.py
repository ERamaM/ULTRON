"""Board ownership: whether a guessed or page-linked ATS board belongs to the proposed company.

The company name an ATS tenant reports (``company_name``, ``company.name``) is written by whoever controls the
tenant, so it never proves ownership on its own: anyone can register a tenant at a predictable slug under another
employer's name. It can only rule a board out (it names another company) or rank one board above another.
"""

from __future__ import annotations

import re
from typing import Literal, Protocol

from ultron.seeds.naming import ascii_fold, company_key, core_company_words, domain_slug


class Claim(Protocol):
    """The proposal fields ownership is judged on (``seeds.verify.Proposal`` provides them)."""

    company: str
    domain: str
    title: str

# ``owned``: proven. ``name_match``: the vendor reports the company's name, which the tenant writes (unproven).
# ``ownership_unknown``: the vendor reports no name. ``wrong_tenant``: the vendor reports another company.
Ownership = Literal["owned", "name_match", "ownership_unknown", "wrong_tenant"]

# A name with one core word or a short key ("Acme", "Acme GmbH", "Nova") is shared by many companies.
_SHORT_COMPANY_KEY = 6


def vendor_company_names(jobs) -> set[str]:
    """Company names the vendor reports in its postings (Greenhouse/Recruitee ``company_name``,
    SmartRecruiters ``company.name``, ``companyName``), as company keys. Empty when it reports none."""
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


def is_short_name(company: str) -> bool:
    """Whether ``company`` has fewer than two core words or a short key, so many companies share it."""
    words = core_company_words(company)
    return len(words) < 2 or len("".join(words)) < _SHORT_COMPANY_KEY


def lists_title(jobs, title: str) -> bool:
    """Whether one of the board's postings has ``title`` (case and spacing ignored)."""
    wanted = " ".join(title.casefold().split())
    return bool(wanted) and any(" ".join(str(getattr(job, "title", "") or "").casefold().split()) == wanted
                                for job in jobs)


def guessed_board_ownership(p: Claim, board: str, jobs) -> Ownership:
    """Whether a board found by guessing ``board`` from the proposal belongs to the proposed company.

    ``wrong_tenant`` when the vendor reports another company, checked first: a tenant at the domain's label that
    names someone else is not the company's. ``owned`` when the slug is the proposal domain's registrable label,
    or when the board lists the posting that named the company (``Proposal.title``). Otherwise ``name_match`` when the vendor reports the company's name, else
    ``ownership_unknown``: the reported name is the tenant's own claim, never proof.
    """
    vendor_names = vendor_company_names(jobs)
    if vendor_names and not vendor_names & company_keys(p.company):
        return "wrong_tenant"
    domain_label = domain_slug(p.domain).replace("-", "")
    if (domain_label and board.lower().replace("-", "") == domain_label) or lists_title(jobs, p.title):
        return "owned"
    return "name_match" if vendor_names else "ownership_unknown"


def linked_board_ownership(p: Claim, board: str, jobs) -> Ownership:
    """Ownership of a board linked from a page that is not the company's own (an aggregator posting page).

    Such a page links other companies' boards too, and an aggregator may label a board with the tenant's own
    claim. ``wrong_tenant`` when the vendor names another company, or names none and the slug is not the company
    key. ``owned`` only when the board lists the posting that named the company; otherwise ``name_match``.
    """
    vendor_names = vendor_company_names(jobs)
    keys = company_keys(p.company)
    if vendor_names:
        named = bool(vendor_names & keys)
    else:
        named = board.lower().replace("-", "") in keys
    if not named:
        return "wrong_tenant"
    return "owned" if lists_title(jobs, p.title) else "name_match"
