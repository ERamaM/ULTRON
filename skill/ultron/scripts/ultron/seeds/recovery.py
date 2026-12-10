"""Bounded recovery of failed ATS boards from trusted employer careers pages."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.ats.registry import extract_seed_from_url, is_direct_supported_ats_host
from ultron.core.discovery.blocked_sources import is_blocked_source
from ultron.core.feeds.urls import is_aggregator_host
from ultron.core.models import AtsBoardSeed
from ultron.infra.net import HttpClient, URLRejected
from ultron.infra.urlpolicy import admit_url
from ultron.seeds.inventory import is_unconfirmed
from ultron.seeds.naming import registrable_domain
from ultron.seeds.page_hops import PageHops
from ultron.seeds.proposal import Proposal
from ultron.seeds.store import SeedFileError, add_seeds
from ultron.seeds.verify import verify_proposal

MAX_RECOVERY_PAGES = 5


def _trusted_domain(seed: AtsBoardSeed) -> str:
    if is_unconfirmed(seed) or not seed.source_url.startswith("https://"):
        return ""
    if seed.source_type != "manual_yaml" and seed.verification.get("method") != "company_page":
        return ""
    try:
        host = admit_url(seed.source_url).hostname
    except URLRejected:
        return ""
    if (is_blocked_source(seed.source_url) or is_aggregator_host(host) or is_direct_supported_ats_host(host)
            or extract_seed_from_url(seed.source_url, "") is not None):
        return ""
    return registrable_domain(host)


@dataclass
class BoardRecovery:
    """Try alternate ATS boards after primary boards, sharing the discovery HTTP budget."""

    profile_slug: str
    country_scope: str
    pending: deque[tuple[AtsBoardSeed, str, str]] = field(default_factory=deque)
    hops: PageHops = field(default_factory=lambda: PageHops(total=MAX_RECOVERY_PAGES, per_host=1))
    recovered: list[dict] = field(default_factory=list)
    _seen: set[str] = field(default_factory=set)

    def offer(self, seed: AtsBoardSeed, group: str) -> None:
        """Queue one eligible employer once, capped before consuming any requests."""
        if len(self._seen) >= MAX_RECOVERY_PAGES:
            return
        domain = _trusted_domain(seed)
        if domain and domain not in self._seen:
            self._seen.add(domain)
            self.pending.append((seed, group, domain))

    def resolve(
        self, client: HttpClient, timeout: int, known_ids: set[str],
    ) -> tuple[AtsBoardSeed, str, list[AtsPosting]] | None:
        """Use a trusted first-party link to find, persist and return a different vendor's board."""
        seed, group, domain = self.pending.popleft()
        result = verify_proposal(
            Proposal(company=seed.company, domain=domain, careers_url=seed.source_url),
            client=client, timeout=timeout, page_hops=self.hops, excluded_vendors=frozenset({seed.ats}),
            excluded_seed_ids=frozenset(known_ids), include_content=True,  # discover uses these postings
        )
        alternative = result.seed
        if result.status != "verified" or alternative is None:
            return None
        postings: list[AtsPosting] = list(result.jobs)
        if not postings:
            return None
        try:
            add_seeds([alternative], profile_slug=self.profile_slug, country_scope=self.country_scope)
        except (OSError, SeedFileError):
            persisted = False
        else:
            persisted = True
        self.recovered.append({"from": seed.seed_id, "to": alternative.seed_id, "persisted": persisted})
        return alternative, group, postings
