"""Web-search query plan built from a profile's titles, geography and work mode."""

from __future__ import annotations

from urllib.parse import urlsplit

from ultron.core.discovery.blocked_sources import is_blocked_host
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


def build_query_plan(profile: dict, max_queries: int) -> list[str]:
    """Generate a bounded list of search query strings from a search profile.

    A site scope on a blocked host (``blocked_site_scopes``) never reaches the plan.
    """
    return without_blocked_sites(interleave_localized_queries(
        profile, _base_plan(profile, max_queries), max_queries, mode=work_mode_term(profile),
    ))


def planned_query_titles(profile: dict) -> list[str]:
    """The bounded core and supplementary titles explicitly requested by the profile's query plan."""
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    supplementary = templates.get("titles") if isinstance(templates.get("titles"), list) else []
    return _clean([*(templates.get("core_titles") or criteria.get("target_titles") or []), *supplementary])


def _plan_regions(profile: dict) -> list[str]:
    """The query regions: ``query_templates.regions``, else the profile's preferred locations."""
    return _clean((profile.get("query_templates") or {}).get("regions")) or _clean(location_scope(profile)["preferred"])


def _broad_queries(profile: dict) -> list[str]:
    """One job-intent query per title and region, rotating regions so the first queries cover every title."""
    titles, regions = planned_query_titles(profile), _plan_regions(profile) or [""]
    mode = work_mode_term(profile)
    pairs = ((title, regions[(index + offset) % len(regions)])
             for offset in range(len(regions)) for index, title in enumerate(titles))
    return list(dict.fromkeys(phrase_query(title, region, mode, _JOB_INTENT) for title, region in pairs))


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
