"""The company or career-site candidate proposed for ATS verification, and how it is read from JSON rows."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Proposal:
    """Company or career-site candidate proposed for ATS verification."""
    company: str
    domain: str = ""
    ats: str = ""
    board: str = ""
    careers_url: str = ""
    source_url: str = ""
    # A title from a feed can help rank candidates but does not prove ownership.
    title: str = ""


PROPOSAL_FIELDS = ("company", "domain", "ats", "board", "careers_url", "source_url", "title")


def proposal_from_row(row: dict) -> Proposal:
    """A ``Proposal`` from one JSON row (a proposals file or the agent's input), text fields stripped."""
    return Proposal(**{k: str(row.get(k) or "").strip() for k in PROPOSAL_FIELDS})
