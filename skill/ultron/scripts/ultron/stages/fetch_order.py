"""The order ``fetch`` reads candidates in: the profile's role family first, then one candidate per lane in turn.

``max_pages`` caps how many candidates a fetch reads. Candidates whose listed title already shows the profile's
role family (``core.discovery.demand.RoleFamilyTitles``) come first, so a cap, when hit, drops the least relevant
ones. Within each tier the boards, feeds and web queries take turns. Links expanded from an employer's directory
use only spare slots after those sources, so they cannot displace a direct match.
"""

from __future__ import annotations

from collections.abc import Callable

from ultron.core.discovery.employer_links import EMPLOYER_INDEX
from ultron.core.models import CandidateUrl

FetchItem = tuple[CandidateUrl, str]


def fetch_lane(candidate: CandidateUrl) -> str:
    """Round-robin lane: the ATS board or feed (``source_key``); web-search hits get one lane per submitted query."""
    if candidate.source_type == "web_search" or not candidate.source_key:
        query = " ".join(str(candidate.query or "").split()).casefold()
        return f"web_search:{query}" if query else "web_search"
    return candidate.source_key


def round_robin(items: list[FetchItem]) -> list[FetchItem]:
    """One candidate per lane in turn (first-seen lane order), keeping within-lane order."""
    groups: dict[str, list[FetchItem]] = {}
    for item in items:
        groups.setdefault(fetch_lane(item[0]), []).append(item)
    queues = list(groups.values())
    out: list[FetchItem] = []
    for rank in range(max((len(q) for q in queues), default=0)):
        out.extend(q[rank] for q in queues if rank < len(q))
    return out


def listed_title(candidate: CandidateUrl) -> str:
    """The title the board, feed or search result gave the candidate before any fetch (``""`` when none)."""
    return (candidate.ats_title or candidate.hit_title or "").strip()


def fetch_order(items: list[FetchItem], in_family: Callable[[str], bool]) -> list[FetchItem]:
    """Prioritize the role family within the original lanes, using spare slots for derived vacancies."""
    first: list[FetchItem] = []
    rest: list[FetchItem] = []
    openings: list[FetchItem] = []
    for item in items:
        if item[0].source_type == EMPLOYER_INDEX:
            openings.append(item)
            continue
        title = listed_title(item[0])
        (first if title and in_family(title) else rest).append(item)
    return [*round_robin(first), *round_robin(rest), *openings]
