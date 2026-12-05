"""Build bounded, profile-driven search queries and relaxed variants."""

from itertools import product

from ultron.core.discovery.localization_data import SEARCH_TERMS
from ultron.core.discovery.localized_queries import interleave_localized_queries
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.rules.geography import location_scope

DEFAULT_QUICK_QUERIES = 20
_WORKDAY_HOST = "myworkdayjobs.com"
ATS_HOSTS = (
    "boards.greenhouse.io", _WORKDAY_HOST, "jobs.ashbyhq.com", "jobs.lever.co", "apply.workable.com",
    "jobs.smartrecruiters.com", "recruitee.com", "teamtailor.com", "jobs.personio.de",
    "job-boards.greenhouse.io",
)
# The English job intent; local-language queries carry their own (campaign E14: "empleo" was added to every
# query of a US profile).
_JOB_INTENT = SEARCH_TERMS["en"][1]
_ALIASES = {
    "boards.greenhouse.io": "job-boards.greenhouse.io",
    "job-boards.greenhouse.io": "boards.greenhouse.io",
    "jobs.lever.co": "lever.co",
    "lever.co": "jobs.lever.co",
}


def _terms(*values: object) -> tuple[str, ...]:
    flattened = []
    for value in values:
        items = value[:40] if isinstance(value, list | tuple) else [value]
        flattened.extend(collapse_whitespace(item[:120]).replace('"', "") for item in items if isinstance(item, str))
    return tuple(dict.fromkeys(item for item in flattened if item))


def _interleave(broad: list[str], scoped: list[str]) -> list[str]:
    pools = (iter(scoped), iter(broad))
    result = []
    while len(result) < len(broad) + len(scoped):
        for index in (0, 1, 0, 1, 0):
            if query := next(pools[index], ""):
                result.append(query)
    return result


def work_mode_term(profile: dict) -> str:
    """Convert the profile work-mode preference into a search term."""
    criteria = profile.get("criteria") or {}
    policy = criteria.get("remote_policy")
    if isinstance(policy, dict) and policy.get("required") == "full_remote":
        return "remote"
    modes = _terms(criteria.get("work_mode"))
    return modes[0] if len(modes) == 1 else ""


def _scoped_query(host: str, phrase: str) -> str:
    # Workday indexes the role title in several localized forms.
    if host == _WORKDAY_HOST:
        phrase = phrase.replace('"', "")
    return f"site:{host} {phrase}"


def _broad_query(phrase: str, override: str | None) -> str:
    if any(word.startswith("site:") for word in phrase.split()):
        return phrase
    if override is not None:
        return f"{override} {_JOB_INTENT}{phrase.removeprefix(override)}"
    return f"{phrase} {_JOB_INTENT}"


def _specialty_queries(
    profile: dict, regions: tuple[str, ...], mode: str, hosts: tuple[str, ...], limit: int,
) -> list[str]:
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    specialties = _terms(templates.get("specialties"), criteria.get("specialties"))
    roles = _terms(criteria.get("role_focus_terms"))
    if not roles:
        return []
    # Spread specialty queries across employers and distinct ATS providers.
    scoped_hosts = tuple(host for host in hosts if host != "job-boards.greenhouse.io" or "boards.greenhouse.io" not in hosts)
    queries = []
    for index, specialty in enumerate(specialties[:limit // 5]):
        region = regions[(index // 2) % len(regions)]
        phrase = collapse_whitespace(f'"{roles[0]}" "{specialty}" {region} {mode}')
        if index % 2 and scoped_hosts:
            host = scoped_hosts[(index // 2) % len(scoped_hosts)]
            queries.append(_scoped_query(host, phrase))
        else:
            queries.append(_broad_query(phrase, None))
    return queries


def build_queries(profile: dict, max_queries: int, *, query: str | None = None) -> list[str]:
    """Build up to 40 queries from role, region and work mode preferences."""
    limit = min(40, max(0, max_queries))
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    titles = _terms(templates.get("core_titles"), criteria.get("target_titles"),
                    criteria.get("role_focus_terms"), templates.get("titles"))
    regions = _terms(location_scope(profile)["preferred"], templates.get("regions")) or ("",)
    mode = work_mode_term(profile)
    override = None if query is None else collapse_whitespace(query[:300])
    if override is None:
        roles = tuple(f'"{title}"' for title in titles)
    elif override:
        roles = (override,)
    else:
        return []
    broad = [collapse_whitespace(f"{role} {region} {mode}") for region, role in product(regions, roles)]
    broad = list(dict.fromkeys(phrase for phrase in broad if phrase))[:limit]
    local_specialties = _terms(templates.get("specialties"), criteria.get("specialties"))
    if not broad:
        return interleave_localized_queries(profile, [], limit, mode=mode, specialties=local_specialties)
    scopes = _terms(templates.get("site_scopes"), ATS_HOSTS)
    hosts = tuple(dict.fromkeys(scope.removeprefix("site:") for scope in scopes if scope.removeprefix("site:")))
    scoped = [_scoped_query(host, broad[(index + rotation) % len(broad)])
              for rotation in range(len(broad)) for index, host in enumerate(hosts)]
    job_queries = [_broad_query(phrase, override) for phrase in broad]
    plan = _interleave(job_queries, scoped[:limit])
    if override is not None:
        first = job_queries[0]
        plan = [first, *(item for item in plan if item != first)]
    if override is not None:
        return plan[:limit]
    # Keep the first exact-title searches and give specialties a share of the same budget.
    specialty_queries = _specialty_queries(profile, regions, mode, hosts, limit)
    final = list(dict.fromkeys([*plan[:2], *specialty_queries, *plan[2:]]))[:limit]
    # Preserve the Workday role rotation when localization reserves some of the Quick budget.
    return interleave_localized_queries(
        profile, final, limit, mode=mode, priority_scope=f"site:{_WORKDAY_HOST} ", specialties=local_specialties,
    )


def relaxed_queries(query: str) -> tuple[str, ...]:
    """Return unquoted and alternate ATS host variants for a zero-hit query."""
    unquoted = query.replace('"', "")
    variants = [unquoted]
    scope, separator, rest = unquoted.partition(" ")
    if separator and (alias := _ALIASES.get(scope.removeprefix("site:"))) and scope.startswith("site:"):
        variants.append(f"site:{alias} {rest}")
    return tuple(dict.fromkeys(variant for variant in variants if variant != query))
