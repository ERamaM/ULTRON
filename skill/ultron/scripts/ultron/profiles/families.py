"""Shared role-family matching for the watch and its ledger view."""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from ultron.core.rules.term_matching import normalize_text
from ultron.profiles import store

Family = tuple[str, set[str]]


def role_family(profile: dict) -> Family:
    """Return the normalized role family label and vocabulary packs."""
    criteria = profile.get("criteria") if isinstance(profile, dict) else None
    if not isinstance(criteria, dict):
        return "", set()
    label = " ".join(str(criteria.get("role_family_label") or "").casefold().split())
    packs = criteria.get("vocabulary_packs")
    return label, {item.casefold() for item in packs if isinstance(item, str) and item} if isinstance(packs, list) else set()


def load_profile_families(user_dir: Path | None = None) -> dict[str, Family]:
    """Read valid profile families from disk without loading run state."""
    families = {}
    kwargs = {"user_dir": user_dir} if user_dir is not None else {}
    try:
        items = store.list_profiles(**kwargs)
    except (OSError, ValueError, TypeError):
        return families
    for item in items:
        slug = item["slug"]
        if not slug:
            continue
        try:
            profile = store.load_profile(slug, **kwargs)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        families[slug] = role_family(profile)
    return families


def related_profiles(profile_slug: str, family: Family, families: dict[str, Family]) -> list[str]:
    """Return other profiles with the same label or a shared vocabulary pack."""
    label, packs = family
    return sorted(slug for slug, (other_label, other_packs) in families.items() if slug != profile_slug
                  and ((label and label == other_label) or packs & other_packs))


# Words every role family uses: they say nothing about which family a profile is in.
GENERIC_ROLE_WORDS = frozenset({
    "engineer", "engineers", "engineering", "developer", "developers", "development", "senior", "junior", "jr",
    "sr", "lead", "staff", "principal", "head", "manager", "management", "specialist", "expert", "associate",
    "intern", "graduate", "entry", "level", "mid", "analyst", "consultant", "officer", "assistant", "director",
    "architect", "technician", "and", "the", "for", "of", "in", "de", "del", "la", "el", "y", "en", "ingeniero",
    "ingeniera", "desarrollador", "desarrolladora", "programador", "programadora", "tecnico", "tecnica",
    "consultor", "analista", "responsable", "jefe", "ingenieur", "entwickler", "chef",
})


def distinctive_role_words(profile: dict) -> frozenset[str]:
    """Words of the profile's role focus terms that name its family ("data", "backend", "accountant")."""
    criteria = profile.get("criteria") if isinstance(profile, dict) else None
    terms = criteria.get("role_focus_terms") if isinstance(criteria, dict) else None
    if not isinstance(terms, list):
        return frozenset()
    words = {word for term in terms if isinstance(term, str) for word in re.findall(r"[a-z0-9]+", normalize_text(term))}
    return frozenset(word for word in words if len(word) >= 2 and word not in GENERIC_ROLE_WORDS)


def role_word_related_profiles(profile_slug: str, profile: dict, user_dir: Path | None = None) -> list[str]:
    """Other saved profiles sharing at least one distinctive role word with ``profile``.

    Family labels are free text, so "data engineering / analytics" and "full-stack & data engineering" never
    match as labels (issue #172); their shared word "data" relates them for reusing verified company boards.
    """
    words = distinctive_role_words(profile)
    if not words:
        return []
    kwargs = {"user_dir": user_dir} if user_dir is not None else {}
    try:
        items = store.list_profiles(**kwargs)
    except (OSError, ValueError, TypeError):
        return []
    related = []
    for item in items:
        slug = item["slug"]
        if not slug or slug == profile_slug:
            continue
        try:
            other = store.load_profile(slug, **kwargs)
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if words & distinctive_role_words(other):
            related.append(slug)
    return sorted(related)
