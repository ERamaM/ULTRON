"""Web-search query plan built from a profile's titles, geography and work mode."""

from __future__ import annotations

from collections.abc import Sequence
from urllib.parse import urlsplit

from ultron.core.discovery.blocked_sources import is_blocked_host
from ultron.core.discovery.localization_data import SEARCH_TERMS
from ultron.core.discovery.localized_queries import interleave_localized_queries, phrase_query
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.rules.geography import location_scope
from ultron.core.rules.term_matching import find_terms
from ultron.core.sectors import SECTOR_LABELS, Sector

# A bare role title finds dictionaries and encyclopedias: every query carries these job words.
_JOB_INTENT = SEARCH_TERMS["en"][1]
_MAX_EMPLOYER_QUERIES = 3
_MIN_UNSECTORED_PLAN = 8


def _clean(values: object) -> list[str]:
    """Bounded, unquoted, case-insensitively unique strings from a string or a list of strings."""
    if isinstance(values, str):
        values = [values]
    if not isinstance(values, list | tuple):
        return []
    cleaned = (collapse_whitespace(value[:120]).replace('"', "").strip() for value in values[:40]
               if isinstance(value, str))
    unique: dict[str, str] = {}
    for value in cleaned:
        if value:
            unique.setdefault(value.casefold(), value)
    return list(unique.values())


def work_mode_term(profile: dict) -> str:
    """Convert the profile work-mode preference into a search term."""
    criteria = profile.get("criteria") or {}
    policy = criteria.get("remote_policy")
    if isinstance(policy, dict) and policy.get("required") == "full_remote":
        return "remote"
    modes = _clean(criteria.get("work_mode"))
    return modes[0] if len(modes) == 1 else ""


def scope_host(scope: object) -> str:
    """The host a ``site:`` scope names, lowercased, without ``site:``, scheme, path or trailing dot."""
    text = str(scope or "").strip().casefold().removeprefix("site:").strip().strip("\"'()")
    try:
        parsed = urlsplit(text if "://" in text or text.startswith("//") else f"//{text}")
    except ValueError:
        return ""
    return (parsed.hostname or "").rstrip(".")


def _profile_scopes(profile: dict) -> list[str]:
    """The profile's ``query_templates.site_scopes``, without ``site:``, each once, in order."""
    raw = (profile.get("query_templates") or {}).get("site_scopes") or []
    if not isinstance(raw, list | tuple):
        return []
    return list(dict.fromkeys(
        scope for value in raw if (scope := str(value).strip().removeprefix("site:").strip())
    ))


def blocked_site_scopes(profile: dict) -> list[str]:
    """The profile's site scopes on a host ULTRON never requests (``blocked_sources``): the plan leaves them out."""
    return [scope for scope in _profile_scopes(profile) if is_blocked_host(scope_host(scope))]


def allowed_site_scopes(scopes: list[str]) -> list[str]:
    """``scopes`` without those on a blocked host."""
    return [scope for scope in scopes if not is_blocked_host(scope_host(scope))]


def without_blocked_sites(queries: list[str]) -> list[str]:
    """``queries`` without any query that carries a ``site:`` operator on a blocked host."""
    return [
        query for query in queries
        if not any(is_blocked_host(scope_host(word)) for token in query.split()
                   if (word := token.lstrip("(")).casefold().startswith("site:"))
    ]


def _employer_intent(sector: str) -> str:
    label = SECTOR_LABELS.get(sector.casefold(), sector).lower()
    terms = " OR ".join(f'"{term}"' for term in label.split(" and "))
    return f"careers ({terms})"


def mix_employer_queries(
    profile: dict, queries: list[str], limit: int, *, titles: Sequence[str], regions: Sequence[str], mode: str,
) -> list[str]:
    """Give direct employer searches a few early slots in the existing query budget."""
    if not titles or not regions or not any(regions):
        return queries
    criteria = profile.get("criteria") or {}
    sectors = [value for value in _clean(criteria.get("sectors")) if value.casefold() != Sector.OTHER]
    quota = min(_MAX_EMPLOYER_QUERIES, limit // 5) if sectors else int(len(queries) >= _MIN_UNSECTORED_PLAN)
    intents = [_employer_intent(sector) for sector in sectors[:quota]] or ["careers"]
    variants = dict.fromkeys(
        phrase_query(titles[index % len(titles)], regions[index % len(regions)], mode, intents[index % len(intents)])
        for index in range(quota)
    )
    existing = set(queries)
    additions = [query for query in variants if query not in existing]
    if not additions:
        return queries
    # Keep the first role queries. Make room by dropping later ATS-scoped variants before general searches.
    tail = queries[2:]
    overflow = max(0, len(queries) + len(additions) - limit)
    drop = set(sorted(range(len(tail)), key=lambda index: (tail[index].startswith("site:"), index),
                      reverse=True)[:overflow])
    return [*queries[:2], *additions, *(query for index, query in enumerate(tail) if index not in drop)]


def build_query_plan(profile: dict, max_queries: int) -> list[str]:
    """Generate a bounded list of search query strings from a search profile.

    A site scope on a blocked host (``blocked_site_scopes``) never reaches the plan.
    """
    mode = work_mode_term(profile)
    english = mix_employer_queries(
        profile, _base_plan(profile, max_queries), max_queries,
        titles=planned_query_titles(profile), regions=_plan_regions(profile), mode=mode,
    )
    return without_blocked_sites(interleave_localized_queries(
        profile, english, max_queries, mode=mode, specialties=_discovery_specialties(profile),
        specialty_region=next(iter(_template_regions(profile)), ""),
    ))


def _discovery_specialties(profile: dict) -> list[str]:
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    configured = _clean(templates.get("specialties"))
    values = configured or _clean(criteria.get("specialties"))
    role_titles = " ".join([*planned_query_titles(profile), *_clean(templates.get("localized_titles"))])
    return sorted(values, key=lambda value: bool(find_terms(role_titles, (value,))))


def planned_query_titles(profile: dict) -> list[str]:
    """The bounded core and supplementary titles, falling back to role focus terms when needed."""
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    supplementary = templates.get("titles") if isinstance(templates.get("titles"), list) else []
    primary = (_clean(templates.get("core_titles")) or _clean(criteria.get("target_titles"))
               or _clean(criteria.get("role_focus_terms")))
    return _clean([*primary, *supplementary])


def _plan_regions(profile: dict) -> list[str]:
    """The query regions: ``query_templates.regions``, else the profile's preferred locations."""
    return _template_regions(profile) or _clean(location_scope(profile)["preferred"])


def _template_regions(profile: dict) -> list[str]:
    return _clean((profile.get("query_templates") or {}).get("regions"))


def _broad_queries(profile: dict) -> list[str]:
    """One job-intent query per title and region, rotating regions so the first queries cover every title."""
    titles, regions = planned_query_titles(profile), _plan_regions(profile) or [""]
    mode = work_mode_term(profile)
    pairs = ((title, regions[(index + offset) % len(regions)])
             for offset in range(len(regions)) for index, title in enumerate(titles))
    # An explicit first market gets early coverage across core roles before rotating the market.
    primary = (phrase_query(title, regions[0], mode, _JOB_INTENT) for title in titles[:3]) if (
        len(regions) > 1 and _template_regions(profile)
    ) else ()
    rotated = (phrase_query(title, region, mode, _JOB_INTENT) for title, region in pairs)
    return list(dict.fromkeys((*primary, *rotated)))


def _base_plan(profile: dict, max_queries: int) -> list[str]:
    if max_queries <= 0:
        return []
    broad = _broad_queries(profile)
    scopes = allowed_site_scopes(_profile_scopes(profile))
    if not scopes or not broad:
        return broad[:max_queries]
    scoped: list[str] = []
    for round_idx in range(len(broad)):
        for scope_idx, scope in enumerate(scopes):
            scoped.append(f"site:{scope} {broad[(scope_idx + round_idx) % len(broad)]}")
            if len(scoped) >= max_queries:
                break
        if len(scoped) >= max_queries:
            break
    # Interleave broad and site:-scoped ATS queries so even small presets include both.
    plan: list[str] = []
    seen: set[str] = set()
    for i in range(max(len(broad), len(scoped))):
        for pool in (broad, scoped):
            if i < len(pool) and pool[i] not in seen:
                seen.add(pool[i])
                plan.append(pool[i])
                if len(plan) >= max_queries:
                    return plan
    return plan
