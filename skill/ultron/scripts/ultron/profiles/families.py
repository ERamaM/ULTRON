"""Shared role-family matching for the watch, its ledger view and reusing other profiles' verified boards."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Iterable
from pathlib import Path

import yaml

from ultron.core.rules.hard_filters_data import ROLE_LEVEL_WORDS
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


def load_saved_profiles(user_dir: Path | None = None) -> dict[str, dict]:
    """Read every valid saved profile once, by slug, without loading run state."""
    profiles: dict[str, dict] = {}
    kwargs = {"user_dir": user_dir} if user_dir is not None else {}
    try:
        items = store.list_profiles(**kwargs)
    except (OSError, ValueError, TypeError):
        return profiles
    for item in items:
        slug = item["slug"]
        if not slug:
            continue
        try:
            profiles[slug] = store.load_profile(slug, **kwargs)
        except (OSError, ValueError, yaml.YAMLError):
            continue
    return profiles


def load_profile_families(user_dir: Path | None = None) -> dict[str, Family]:
    """Read valid profile families from disk without loading run state."""
    return {slug: role_family(profile) for slug, profile in load_saved_profiles(user_dir).items()}


def related_profiles(profile_slug: str, family: Family, families: dict[str, Family]) -> list[str]:
    """Return other profiles with the same label or a shared vocabulary pack."""
    label, packs = family
    return sorted(slug for slug, (other_label, other_packs) in families.items() if slug != profile_slug
                  and ((label and label == other_label) or packs & other_packs))


# Words every role family uses, besides level words ("senior", "ii"): they say nothing about which family a
# profile is in.
GENERIC_ROLE_WORDS = frozenset({
    "engineer", "engineers", "engineering", "developer", "developers", "development", "manager", "management",
    "specialist", "expert", "associate", "graduate", "analyst", "consultant", "officer", "assistant", "director",
    "architect", "technician", "and", "the", "for", "of", "in", "de", "del", "la", "el", "y", "en", "ingeniero",
    "ingeniera", "desarrollador", "desarrolladora", "programador", "programadora", "tecnico", "tecnica",
    "consultor", "analista", "responsable", "jefe", "ingenieur", "entwickler", "chef",
})


def distinctive_words(terms: Iterable[object]) -> frozenset[str]:
    """Words of role ``terms`` that name a family ("data", "backend", "accountant"), without generic or level words."""
    words = {word for term in terms if isinstance(term, str) for word in re.findall(r"[a-z0-9]+", normalize_text(term))}
    return frozenset(
        word for word in words
        if len(word) >= 2 and not word.isdigit() and word not in GENERIC_ROLE_WORDS and word not in ROLE_LEVEL_WORDS
    )


def distinctive_role_words(profile: dict) -> frozenset[str]:
    """Words of the profile's role focus terms that name its family ("data", "backend", "accountant")."""
    criteria = profile.get("criteria") if isinstance(profile, dict) else None
    terms = criteria.get("role_focus_terms") if isinstance(criteria, dict) else None
    if not isinstance(terms, list):
        return frozenset()
    return distinctive_words(terms)


def related_profiles_by_role_word(profile_slug: str, profile: dict, saved: dict[str, dict]) -> list[str]:
    """Other ``saved`` profiles sharing at least one distinctive role word with ``profile``.

    Family labels are free text, so "data engineering / analytics" and "full-stack & data engineering" never
    match as labels (issue #172); their shared word "data" relates them for reusing verified company boards.
    """
    words = distinctive_role_words(profile)
    if not words:
        return []
    return sorted(slug for slug, other in saved.items() if slug != profile_slug and words & distinctive_role_words(other))


# Titles of a board that ``family_title_hits`` confirms with the profile's full title matcher, at most: that matcher
# is precise but slow (about 10 ms a title), so titles are first narrowed by the profile's distinctive role words.
FAMILY_CHECKS_PER_BOARD = 3
_FAMILY_FINGERPRINT_VERSION = 2


def family_fingerprint(profile: dict, *, legacy: bool = False) -> str:
    """A versioned key for the profile's role terms, or the pre-version hash for legacy cache reads."""
    criteria = profile.get("criteria") if isinstance(profile, dict) else None
    criteria = criteria if isinstance(criteria, dict) else {}
    keys = ("role_family_label", "role_focus_terms", "target_titles", "role_signal_terms", "specialties",
            "vocabulary_packs")
    payload = json.dumps({key: criteria.get(key) for key in keys}, sort_keys=True, ensure_ascii=False, default=str)
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]
    return digest if legacy else f"v{_FAMILY_FINGERPRINT_VERSION}:{digest}"


def title_words(title: str) -> frozenset[str]:
    """The normalized words of a posting title."""
    return frozenset(re.findall(r"[a-z0-9]+", normalize_text(str(title or ""))))


def family_title_hits(titles: list[str], words: frozenset[str], matches: Callable[[str], bool],
                      max_checks: int = FAMILY_CHECKS_PER_BOARD) -> tuple[int, int]:
    """``(candidates, matched)`` among a board's ``titles`` for a profile's role family.

    ``candidates`` counts titles that name one of the family's distinctive ``words``; ``matched`` counts those the
    profile's title matcher ``matches`` confirms, checking at most ``max_checks`` of them (it stops at the first
    confirmed title, enough to show the board lists the family).
    """
    candidates = [title for title in titles if words & title_words(title)] if words else []
    matched = 0
    for title in candidates[:max(0, max_checks)]:
        if matches(title):
            matched += 1
            break
    return len(candidates), matched
