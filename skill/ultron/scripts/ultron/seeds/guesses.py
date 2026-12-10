"""Which vendor boards ``seeds verify`` guesses for a company named without a board: vendors, slugs and their order."""

from __future__ import annotations

import re

from ultron.seeds.naming import LEGAL_COMPANY_SUFFIXES, ascii_fold, domain_slug, slug_candidate_passes
from ultron.seeds.ownership import is_short_name

# Vendors probed by slug, in order. The bare-slug vendors added last (jobvite, bamboohr, jazzhr, factorial) cost
# about 2, 2, 1 and 2 requests per missed slug. The rest need a host
# or another explicit locator, so they are reached via an ats/board pair or a careers_url.
# Workable is never guessed either: it answers a burst of 404s for guessed accounts with HTTP 429 for every account,
# and in campaigns C16 and C17 those guesses kept it paused for the rest of the run, so 27 known Workable boards and
# a valid employer's posting pages were skipped. Its boards come from explicit proposals, careers-page links, web
# search and feeds.
PROBE_VENDORS = (
    "greenhouse",
    "lever",
    "ashby",
    "recruitee",
    "teamtailor",
    "personio",
    "pinpoint",
    "homerun",
    "breezy",
    "jobvite",
    "bamboohr",
    "jazzhr",
    "factorial",
)
# Vendors guessed only with the slug of the company's own domain, never with slugs built from its name. A missed
# Personio slug costs up to four requests (``/xml`` and ``search.json`` on ``.de`` and ``.com``): in the six runs of
# A/B session ab-fin2 verification sent 136-169 Personio requests per run, and every Personio board those guesses
# found (Personio, Vivid, Juni) was its company's domain slug.
DOMAIN_SLUG_ONLY_VENDORS = frozenset({"personio"})


def guessed_boards(company: str, domain: str) -> list[tuple[str, str]]:
    """``(vendor, slug)`` pairs to probe for a company, in order.

    Literal and domain slugs are probed on every vendor before any normalized guess, so "acme" on an early vendor
    cannot preempt the company's literal "acmegmbh" board on a later one. A short name probes its domain slug
    first. A vendor of ``DOMAIN_SLUG_ONLY_VENDORS`` is probed only with the domain slug (not at all without one).
    """
    primary, normalized = slug_candidate_passes(company, domain)
    passes = [primary, normalized]
    own_slug = domain_slug(domain)
    if own_slug and is_short_name(company):
        passes = [[own_slug], [s for s in primary if s != own_slug], [s for s in normalized if s != own_slug]]
    return [(vendor, slug) for slugs in passes for vendor in PROBE_VENDORS for slug in slugs
            if vendor not in DOMAIN_SLUG_ONLY_VENDORS or slug == own_slug]


# Vendors whose slug guesses found no board in about 600 requests across recent runs: verification guesses them last
# and only a few times without evidence (``seeds.guess_deferral``), and board-lead guessing tries them only after
# every other lead, for a few leads per run (``stages.board_leads``).
LOW_YIELD_VENDORS = frozenset({"homerun", "breezy", "jobvite", "bamboohr", "jazzhr", "factorial"})


def domain_slug_guesses(domain: str, *, low_yield: bool = False) -> list[tuple[str, str]]:
    """``(vendor, slug)`` pairs guessing a board from the company's domain slug only, in ``PROBE_VENDORS`` order.

    One request or a few per vendor: the vendors outside ``LOW_YIELD_VENDORS``, or only those with ``low_yield``.
    Empty when the domain has no usable slug.
    """
    slug = domain_slug(domain)
    if not slug:
        return []
    return [(vendor, slug) for vendor in PROBE_VENDORS if (vendor in LOW_YIELD_VENDORS) == low_yield]


# Legal forms a board slug often appends to a company name that is used without them: Greenhouse EU
# ``rootstocklabsltd`` for "RootstockLabs" (A/B session ab-fin5). Joined to the name, as Greenhouse spells slugs.
SLUG_LEGAL_SUFFIXES = ("ltd", "inc")
# A name this short joined with a legal form could be any company's slug ("acmeinc").
_MIN_SUFFIXED_NAME_CHARS = 6


def legal_suffix_guesses(company: str) -> list[tuple[str, str]]:
    """``(vendor, slug)`` pairs of the company name joined with a legal form, on the vendors outside
    ``LOW_YIELD_VENDORS`` and ``DOMAIN_SLUG_ONLY_VENDORS``; empty for a name under ``_MIN_SUFFIXED_NAME_CHARS`` letters or one that names a legal form.

    One slug per suffix and vendor: ``verify_proposal`` sends them last, only for a proposal a fitting posting named.
    """
    words = re.findall(r"[a-z0-9]+", ascii_fold(company))
    joined = "".join(words)
    if not words or words[-1] in LEGAL_COMPANY_SUFFIXES or len(joined) < _MIN_SUFFIXED_NAME_CHARS:
        return []
    return [(vendor, f"{joined}{suffix}") for suffix in SLUG_LEGAL_SUFFIXES for vendor in PROBE_VENDORS
            if vendor not in LOW_YIELD_VENDORS and vendor not in DOMAIN_SLUG_ONLY_VENDORS]
