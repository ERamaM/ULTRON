"""Web-search query plan built from a profile's titles, geography and work mode."""

from __future__ import annotations

from ultron.core.discovery.localization_data import SEARCH_TERMS
from ultron.core.discovery.localized_queries import interleave_localized_queries, phrase_query
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.rules.geography import location_scope

# A bare role title finds dictionaries and encyclopedias: every query carries these job words.
_JOB_INTENT = SEARCH_TERMS["en"][1]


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


def build_query_plan(profile: dict, max_queries: int) -> list[str]:
    """Generate a bounded list of search query strings from a search profile."""
    return interleave_localized_queries(
        profile, _base_plan(profile, max_queries), max_queries, mode=work_mode_term(profile),
    )


def _plan_titles(profile: dict) -> list[str]:
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    supplementary = templates.get("titles") if isinstance(templates.get("titles"), list) else []
    return _clean([*(templates.get("core_titles") or criteria.get("target_titles") or []), *supplementary])


def _plan_regions(profile: dict) -> list[str]:
    """The query regions: ``query_templates.regions``, else the profile's preferred locations."""
    return _clean((profile.get("query_templates") or {}).get("regions")) or _clean(location_scope(profile)["preferred"])


def _broad_queries(profile: dict) -> list[str]:
    """One job-intent query per title and region, rotating regions so the first queries cover every title."""
    titles, regions = _plan_titles(profile), _plan_regions(profile) or [""]
    mode = work_mode_term(profile)
    pairs = ((title, regions[(index + offset) % len(regions)])
             for offset in range(len(regions)) for index, title in enumerate(titles))
    return list(dict.fromkeys(phrase_query(title, region, mode, _JOB_INTENT) for title, region in pairs))


def _base_plan(profile: dict, max_queries: int) -> list[str]:
    if max_queries <= 0:
        return []
    broad = _broad_queries(profile)
    scopes = list(dict.fromkeys(
        str(s).strip().removeprefix("site:").strip()
        for s in ((profile.get("query_templates") or {}).get("site_scopes") or [])
        if str(s).strip().removeprefix("site:").strip()
    ))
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
