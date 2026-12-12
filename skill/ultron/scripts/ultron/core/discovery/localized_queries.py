"""Build deterministic localized role, geography and search query variants."""

import re
import unicodedata
from collections.abc import Iterator, Sequence
from itertools import islice, product, zip_longest

from ultron.core.discovery.localization_data import (
    DOMAIN_ALIASES,
    DOMAINS,
    FACTORIAL_HOST,
    FACTORIAL_MARKET_HOSTS,
    HEADS,
    LANGUAGES,
    LOCAL_ATS,
    REGIONS,
    SEARCH_TERMS,
)
from ultron.core.extractors.text import collapse_whitespace
from ultron.core.rules.geography import geo_scope, location_scope
from ultron.core.rules.term_matching import find_terms, normalize_text
from ultron.core.vocabulary import active_pack

SEARCH_LANGUAGES = frozenset(LANGUAGES)
_LOCAL = LANGUAGES[1:]
_TITLE_LIMIT = 12


def _strings(items: object) -> tuple[str, ...]:
    if not isinstance(items, (list, tuple)):
        return ()
    return tuple(clean for item in items[:40] if isinstance(item, str)
                 and (clean := collapse_whitespace(item[:120]).replace('"', "")))


def _unique(values: Sequence[str]) -> tuple[str, ...]:
    unique: dict[str, str] = {}
    for value in values:
        unique.setdefault(value.casefold(), value)
    return tuple(unique.values())


def _market_names(region: str, language: str) -> tuple[str, ...]:
    # The country name inside the US state's name is not an overseas eligibility signal.
    text = re.sub(r"\bnew[ -]mexico\b", "", normalize_text(region[:160]))
    return tuple(name for name, aliases in REGIONS.get(language, ()) if find_terms(text, aliases))


def infer_search_languages(profile: dict) -> tuple[str, ...]:
    """Get configured search languages or infer them from bounded geography terms."""
    templates = profile.get("query_templates") or {}
    explicit = templates.get("languages")
    if explicit is not None:
        return ("en", *dict.fromkeys(code for code in _strings(explicit) if code in _LOCAL))
    return market_languages(profile)


def market_languages(profile: dict) -> tuple[str, ...]:
    """English, then the local languages of the supported markets the profile's location terms name."""
    scope = location_scope(profile)
    regions = (*scope["preferred"][:40], *scope["eligibility_terms"][:40])
    return ("en", *(lang for lang in _LOCAL if any(_market_names(region, lang) for region in regions)))


def _translate(title: str, language: str) -> str:
    title = normalize_text(title)
    senior = title.startswith("senior ")
    domain, _, head = title.removeprefix("senior ").rpartition(" ")
    domain = DOMAIN_ALIASES.get(domain, domain)
    if head not in HEADS or (domain and domain not in DOMAINS):
        return ""
    index = _LOCAL.index(language)
    translated = HEADS[head][index]
    if domain:
        translated += " " + DOMAINS[domain][index]
    if senior:
        return "Senior " + translated if language == "de" else translated + " Senior"
    return translated


def _title_languages(title: str) -> set[str]:
    parts = set(normalize_text(title).replace("-", " ").split())
    matched: set[str] = set()
    for cells in HEADS.values():
        for language, spelling in zip(_LOCAL, cells, strict=True):
            if normalize_text(spelling) in parts and normalize_text(spelling) != "consultant":
                matched.add(language)
    if parts & {"ingeniera", "desarrolladora", "cientifica", "investigadora"}:
        matched.add("es")
    if len(matched) == 1:
        return matched
    # Some heads are shared, and some titles have no known head: common connectors and words tell the language.
    marked = {language for language, words in _TITLE_MARKERS.items() if parts & words}
    if not matched:
        # Campaign E13: "Gestor de Cuentas" and "Gerente de Sucesso do Cliente" were dropped for an es + pt profile.
        return marked
    return (matched & marked) or matched


# Campaign E13: "Especialista en Atención al Cliente" (a head shared by Spanish and Portuguese) was paired with
# Portuguese search words. Shared words ("remoto", "en") mark each language that uses them.
_TITLE_MARKERS = {
    "es": frozenset({"del", "desarrollo", "procesos", "datos", "financiero", "al", "el", "con", "en", "atencion",
                     "cuentas", "exito", "ventas", "remoto"}),
    "pt": frozenset({"do", "da", "desenvolvimento", "dados", "financeiro", "ao", "em", "com", "atendimento",
                     "contas", "sucesso", "vendas", "remoto"}),
    "it": frozenset({"di", "dello", "della", "dei", "finanziario", "remoto"}),
    "fr": frozenset({"en", "des", "aux", "financier"}),
    "de": frozenset({"fur", "und"}),
}


def _configured_titles(profile: dict) -> tuple[str, ...]:
    templates = profile.get("query_templates") or {}
    criteria = profile.get("criteria") or {}
    titles = _unique((*_strings(templates.get("core_titles")), *_strings(criteria.get("target_titles")),
                      *_strings(templates.get("titles"))))
    return titles or _unique(_strings(criteria.get("role_focus_terms")))


def explicit_local_titles(profile: dict) -> tuple[str, ...]:
    """Get bounded, literal profile search titles without inferring a language or adding any synonyms."""
    templates = profile.get("query_templates") or {}
    raw = templates.get("localized_titles")
    if not isinstance(raw, (tuple, list)):
        return ()
    if templates.get("languages") is not None and infer_search_languages(profile) == ("en",):
        return ()
    titles = []
    for value in raw[:40]:
        if not isinstance(value, str) or not 1 <= len(value) <= 120 or not value.isprintable():
            continue
        title = collapse_whitespace(unicodedata.normalize("NFKC", value))
        if (len(title) <= 120 and sum(c.isalpha() for c in title) >= 2
                and not any(c in title for c in '":!@?=\\%<>') and "//" not in title and "www." not in title.casefold()):
            titles.append(title)
    return _unique(titles)[:_TITLE_LIMIT]


def _repeat_scopes(plan: list[str], priority_scope: str) -> list[int]:
    """Keep the original opening, priority scopes and at least one scoped copy of each phrase."""
    seen: set[str] = set()
    repeats = []
    for index, phrase in enumerate(plan):
        if not phrase.startswith("site:"):
            continue
        key = phrase.partition(" ")[2].casefold()
        if index >= 2 and key in seen and not (priority_scope and phrase.startswith(priority_scope)):
            repeats.append(index)
        seen.add(key)
    return repeats


def _unmapped_plan(profile: dict, english: list[str], limit: int, mode: str, priority_scope: str) -> list[str]:
    """Use declared names verbatim in spare slots, then in place of duplicate site variants."""
    titles = explicit_local_titles(profile)
    if not titles:
        return english
    templates = profile.get("query_templates") or {}
    regions = _strings(templates.get("regions")) or _strings(location_scope(profile)["preferred"])
    market = regions[0] if regions else ""
    repeats = _repeat_scopes(english, priority_scope)
    quota = min(3, limit * 35 // 100, limit - len(english) + len(repeats))
    if quota <= 0:
        return english
    existing = {name.casefold() for name in _configured_titles(profile)}
    local = [phrase_query(title, market, mode, "") for title in titles if title.casefold() not in existing][:quota]
    excess = max(0, len(english) + len(local) - limit)
    skip = set(repeats[-excess:]) if excess else set()
    return [*english[:2], *local, *(q for i, q in enumerate(english[2:], 2) if i not in skip)]


def localized_role_titles(profile: dict, languages: Sequence[str]) -> dict[str, tuple[str, ...]]:
    """Prefer explicit titles, then matching pack synonyms, then conservative translations."""
    targets = _configured_titles(profile)
    locales = tuple(lang for lang in languages if lang in _LOCAL)
    explicit = [(title, _title_languages(title)) for title in explicit_local_titles(profile)]
    target_keys = {normalize_text(title) for title in targets}
    groups = active_pack(profile).title_synonym_groups if locales and targets else ()
    synonyms = _unique(tuple(title for group in groups if target_keys.intersection(map(normalize_text, group))
                             for title in group if normalize_text(title) not in target_keys))
    options = [(title, _title_languages(title)) for title in (*targets, *synonyms)]

    result = {}
    for lang in locales:
        # With one search language, an explicit title whose detected languages are not searched still goes to it.
        titles = [title for title, matched in explicit
                  if lang in matched or (len(locales) == 1 and not matched.intersection(locales))]
        titles.extend(title for title, matched in options if matched == {lang})
        titles.extend(value for title in targets if (value := _translate(title, lang)))
        if titles:
            result[lang] = _unique(titles)[:_TITLE_LIMIT]
    return result


def localized_region_and_mode(
    lang: str, regions: Sequence[str], remote_required: bool,
) -> tuple[tuple[str, ...], str, str]:
    """Translate specific geography and attach search intent and optional remote work mode."""
    mode, intent, europe = SEARCH_TERMS[lang]
    local_regions = _unique(tuple(name for region in regions[:40] for name in _market_names(region, lang)))
    if not local_regions and any(find_terms(region[:160], ("Europe", "EU", "Europa")) for region in regions[:40]):
        local_regions = (europe,)
    if not local_regions:
        local_regions = _unique(tuple(region for region in _strings(regions)
                                      if not find_terms(region, ("remote", "remoto"))
                                      and not any(_market_names(region, code) for code in _LOCAL)))
    return local_regions, mode if remote_required else "", intent


def _localized_pairs(titles: Sequence[str], regions: Sequence[str]) -> Iterator[tuple[str, str]]:
    markets = regions or ("",)
    primary = tuple((title, markets[0]) for title in titles)
    secondary = ((title, region) for region, title in product(markets[1:], titles))
    # Prefer broad-market role coverage while still reaching a second market under a small quota.
    for group in zip_longest(primary[::2], primary[1::2], secondary):
        yield from (pair for pair in group if pair is not None)


# ATS hosts whose customers are mostly European employers: a site: search there rarely finds a posting open to a
# profile outside Europe (a LATAM sweep spent a sixth of its queries on them).
EUROPEAN_ATS_HOSTS = frozenset({FACTORIAL_HOST, *FACTORIAL_MARKET_HOSTS.values(), "jobs.personio.de", "jobs.personio.com"})


def search_ats_hosts(profile: dict) -> tuple[str, ...]:
    """The ATS hosts that ``site:`` queries rotate through: all of them for a European profile."""
    if geo_scope(profile) == "eu":
        return LOCAL_ATS
    return tuple(host for host in LOCAL_ATS if host not in EUROPEAN_ATS_HOSTS)


def market_ats_hosts(hosts: Sequence[str], lang: str) -> tuple[str, ...]:
    """``hosts`` with Factorial's careers domain for the ``lang`` market where one is known ("factorial.es")."""
    market = FACTORIAL_MARKET_HOSTS.get(lang)
    return tuple(market if market and host == FACTORIAL_HOST else host for host in hosts)


def phrase_query(title: str, region: str, mode: str, intent: str) -> str:
    """One quoted-title query; the work mode is left out when the region already says it ("global remote")."""
    if mode and find_terms(region, (mode,)):
        mode = ""
    return collapse_whitespace(f'"{title}" {region} {mode} {intent}')


def _queries(
    pairs: Iterator[tuple[str, str]], mode: str, intent: str, hosts: Sequence[str] = LOCAL_ATS,
) -> Iterator[str]:
    phrases = tuple(phrase_query(title, region, mode, intent) for title, region in pairs)
    # Alternate initial broad and ATS-scoped requests, rotating both titles and hosts.
    for index, phrase in enumerate(phrases):
        yield phrase
        yield f"site:{hosts[index % len(hosts)]} {phrase}"
    for rotation in range(1, len(hosts)):
        for index, phrase in enumerate(phrases):
            yield f"site:{hosts[(index + rotation) % len(hosts)]} {phrase}"


def _expand(
    titles: dict[str, tuple[str, ...]], regions: Sequence[str], remote: bool, hosts: Sequence[str] = LOCAL_ATS,
) -> Iterator[str]:
    pools = []
    for lang, values in titles.items():
        local, mode, intent = localized_region_and_mode(lang, regions, remote)
        pools.append(_queries(_localized_pairs(values, local), mode, intent, market_ats_hosts(hosts, lang)))
    for group in zip_longest(*pools):
        yield from (query for query in group if query)


def _english_share(
    profile: dict, english: list[str], regions: Sequence[str], limit: int, mode: str, priority_scope: str,
) -> list[str]:
    priority = [query for query in english if priority_scope and query.startswith(priority_scope)][:2]
    selected = set(priority + [query for query in english if query not in priority][:max(0, limit - len(priority))])
    base = [query for query in english if query in selected][:limit]
    if len(base) >= limit:
        return base

    # Legacy sweeps without site scopes can have too few broad queries to fill the English share.
    titles = _configured_titles(profile)
    seen = set(english)
    pairs = product(titles, regions or ("",))
    extras = (query for query in _queries(pairs, mode, SEARCH_TERMS["en"][1], search_ats_hosts(profile))
              if query not in seen)
    return [*base, *islice(extras, limit - len(base))]


def _interleave(english: list[str], local: list[str]) -> list[str]:
    total = len(english) + len(local)
    english_pool, local_pool = iter(english), iter(local)
    result = []
    for index in range(total):
        prefer_local = index * len(local) // total != (index + 1) * len(local) // total
        result.append(next(local_pool if prefer_local else english_pool))
    return result


def _localized_specialties(
    languages: Sequence[str], specialties: Sequence[str], regions: Sequence[str], remote: bool,
    explicit_region: str,
) -> Iterator[str]:
    matched_languages = [lang for lang in languages if explicit_region and _market_names(explicit_region, lang)]
    primary_language = next(iter(languages), "") if len(languages) == 1 else ""
    if len(matched_languages) == 1:
        primary_language = matched_languages[0]
    # Spend the small quota on distinct specialties in the explicit market's language first.
    ordered = sorted(languages, key=lambda lang: lang != primary_language)
    for lang in ordered:
        local, mode, intent = localized_region_and_mode(lang, regions, remote)
        market = (explicit_region if lang == primary_language else "") or next(iter(local), "")
        if market:
            yield from (phrase_query(specialty, market, mode, intent) for specialty in specialties)


def interleave_localized_queries(
    profile: dict, english: list[str], limit: int, *, mode: str = "", priority_scope: str = "",
    specialties: Sequence[str] = (), specialty_region: str = "",
) -> list[str]:
    """Reserve roughly 35% of the existing budget for distinct localized queries."""
    languages = infer_search_languages(profile)
    quota = limit * 35 // 100
    if quota <= 0:
        return english
    if len(languages) == 1:
        return _unmapped_plan(profile, english, limit, mode, priority_scope)
    titles = localized_role_titles(profile, languages)
    if not titles and not specialties:
        return english

    scope = location_scope(profile)
    templates = profile.get("query_templates") or {}
    regions = _unique((*scope["preferred"], *scope["eligibility_terms"], *_strings(templates.get("regions"))))[:40]
    policy = (profile.get("criteria") or {}).get("remote_policy") or {}
    remote = mode.casefold() == "remote" or policy.get("required") == "full_remote"
    known = set(english)
    hosts = search_ats_hosts(profile)
    local = list(islice((query for query in _expand(titles, regions, remote, hosts) if query not in known), quota))
    known.update(local)
    specialist_quota = min(2, quota // 3)
    specialists = (query for query in _localized_specialties(languages[1:], specialties, regions, remote, specialty_region)
                   if query not in known)
    # Keep one scope among the local queries, using spare slots before replacing scoped copies.
    additions = list(islice(specialists, specialist_quota))
    scoped = [i for i, query in enumerate(local) if query.startswith("site:") and query.partition(" ")[2] in known]
    spare = min(quota - len(local), len(additions))
    replacements = sorted(islice(reversed(scoped[1:]), len(additions) - spare))
    for index, query in zip(replacements, additions):
        local[index] = query
    local.extend(additions[len(replacements):len(replacements) + spare])
    if not local:
        return english
    base = _english_share(profile, english, regions, limit - len(local), mode or ("remote" if remote else ""), priority_scope)
    plan = _interleave(base, local)
    early = [query for query in additions if query in local]
    if not early:
        return plan
    # The full sweep submits a prefix of this plan. Keep its opening role queries, then search specialties.
    remaining = [query for query in plan if query not in early]
    return [*remaining[:3], *early, *remaining[3:]]
