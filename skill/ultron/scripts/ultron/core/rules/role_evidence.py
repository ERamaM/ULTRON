"""Whether a posting's text proves the profile's role when its title does not name it."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ultron.core.discovery.demand import family_titles
from ultron.core.feeds.open_index import title_terms
from ultron.core.rules.term_matching import find_terms, normalize_text

MIN_SKILLS = 3


def role_proof(profile: Mapping[str, Any]) -> Callable[[str, str], bool]:
    """A test of ``(title, text)``: the title names the role, or the text names ``MIN_SKILLS`` of its skills."""
    criteria = profile.get("criteria") or {}
    in_family = family_titles(profile)
    words = title_terms(profile)
    skills = [str(term) for key in ("specialties", "role_signal_terms") for term in criteria.get(key) or ()]

    def proves(title: str, text: str) -> bool:
        name = normalize_text(title)
        if in_family(title) or any(all(word in name for word in group) for group in words):
            return True
        return len(find_terms(text, skills)) >= MIN_SKILLS

    return proves
