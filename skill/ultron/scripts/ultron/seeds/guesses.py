"""Which vendor boards ``seeds verify`` guesses for a company named without a board: vendors, slugs and their order."""

from __future__ import annotations

from ultron.seeds.naming import domain_slug, slug_candidate_passes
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
