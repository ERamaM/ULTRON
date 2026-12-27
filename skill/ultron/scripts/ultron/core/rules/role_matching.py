"""Role-family scoring and seniority matching over explicit profile vocabulary."""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from itertools import dropwhile
from typing import Any

from ultron.core.rules import hard_filters_data as rules_data
from ultron.core.rules.lead_titles import recombines_lead_and_field
from ultron.core.rules.term_matching import (
    find_terms,
    names_inverted_phrase,
    names_phrase_spread,
    names_phrase_with_fillers,
    normalize_text,
    noun_stem,
    with_hyphen_space_variants,
)
from ultron.core.rules.text_patterns import (
    contains_any_substring,
    contains_any_term_boundary,
    contains_any_word_boundary,
)
from ultron.core.rules.title_heads import other_family_head
from ultron.core.rules.title_synonyms import (
    expand_role_terms,
    normalize_role_title,
    normalize_title_separators,
    unify_compound_spellings,
)
from ultron.core.vocabulary import EMPTY_PACK, VocabularyPack


@dataclass(frozen=True, slots=True)
class RoleNegatives:
    """Non-family penalty terms (title and body) in effect for one profile.

    The defaults are MARK III's lists. ``role_negatives_for`` drops the terms the
    profile itself targets, so a finance or sales profile is not penalized for its
    own vocabulary. Computed once per profile and passed down explicitly.
    """

    title_terms: frozenset[str] = frozenset(rules_data.ROLE_FAMILY_NEGATIVE_TERMS_WB)
    body_terms: frozenset[str] = frozenset(rules_data.ROLE_NEGATIVE_BODY_TERMS)


DEFAULT_ROLE_NEGATIVES = RoleNegatives()
_ROLE_NEGATIVE_SOURCES = ("role_focus_terms", "target_titles", "role_signal_terms")


def _prefix_stem(term: str) -> str:
    """``term`` without a final "e" (finance -> financ), so suffixed forms match as prefixes."""
    return term[:-1] if term.endswith("e") and len(term) > 4 else term


def role_negatives_for(profile: Mapping[str, Any] | None) -> RoleNegatives:
    """Drop every negative term that starts a word (any case) of the profile's role terms.

    Prefix match (ruling P2-R6): "account" is unlocked by "Accountant"/"accounting". A
    final silent "e" is dropped before matching (English suffixes replace it), so
    "finance" is unlocked by "Financial"/"financing". A multi-word negative must start
    at a word boundary.

    Sources: ``criteria.role_focus_terms``, ``target_titles`` and ``role_signal_terms``.
    """
    criteria = (profile or {}).get("criteria")
    criteria = criteria if isinstance(criteria, Mapping) else {}
    corpus = "\n".join(
        str(term)
        for key in _ROLE_NEGATIVE_SOURCES
        if isinstance(criteria.get(key), (list, tuple))
        for term in criteria[key]
    )
    if not corpus.strip():
        return DEFAULT_ROLE_NEGATIVES

    def _unlocked(term: str) -> bool:
        return re.search(r"\b" + re.escape(_prefix_stem(term)), corpus, re.IGNORECASE) is not None

    def _kept(terms: frozenset[str]) -> frozenset[str]:
        return frozenset(term for term in terms if not _unlocked(term))

    return RoleNegatives(
        title_terms=_kept(DEFAULT_ROLE_NEGATIVES.title_terms),
        body_terms=_kept(DEFAULT_ROLE_NEGATIVES.body_terms),
    )


def _names_signal_term(text: str, term: str) -> bool:
    """Match a whole profile signal, including its regular plural forms."""
    return contains_any_term_boundary(text, (term, f"{term}s", f"{term}es"))


def role_ambiguity_detected(
    role_score: int,
    role_text: str,
    role_ambiguity_terms: Iterable[str] | None = None,
    *,
    vocabulary: VocabularyPack = EMPTY_PACK,
) -> bool:
    """Return whether a borderline role has a configured specialist signal.

    Without profile terms, the active vocabulary pack's ``ambiguity_terms`` apply.
    """

    terms = [str(term).strip().casefold() for term in (role_ambiguity_terms or ()) if str(term).strip()]
    if not terms:
        terms = list(vocabulary.ambiguity_terms)
    low_text = str(role_text or "").casefold()
    return rules_data.ROLE_FAMILY_CLEAR_REJECT_SCORE < role_score < rules_data.ROLE_FAMILY_PASS_SCORE and any(
        _names_signal_term(low_text, term) for term in terms
    )


def _role_focus_words(allowed_terms: Iterable[str] | None) -> set[str]:
    """Return lowercase word tokens for the role-family penalty."""
    if not allowed_terms:
        return set()
    words: set[str] = set()
    for term in allowed_terms:
        words.update(re.findall(r"\w+", str(term or "").lower()))
    return words


def filter_negatives_against_focus(
    negative_terms: Iterable[str],
    focus_terms: Iterable[str],
    *,
    exact: bool = False,
) -> set[str]:
    """Keep negatives unless a complete phrase (or, for explicit exclusions, a full title) conflicts."""
    focus = {" ".join(normalize_text(term).split()) for term in focus_terms}
    if not focus:
        return set(negative_terms)
    if exact:
        return {term for term in negative_terms if " ".join(normalize_text(term).split()) not in focus}
    corpus = "\n".join(focus)
    return {
        term for term in negative_terms
        if not re.search(r"(?<![\w-])" + re.escape(" ".join(normalize_text(term).split())) + r"(?![\w-])", corpus)
    }


def _criteria_terms(criteria: Mapping[str, Any], key: str) -> list[str]:
    values = criteria.get(key)
    return [str(value) for value in values if str(value).strip()] if isinstance(values, (list, tuple)) else []


def names_excluded_title(title: str, criteria: Mapping[str, Any] | None) -> bool:
    """Whether ``title`` names one of the profile's multi-word ``exclusion_terms``, its words in order with at most
    two other words between them (``names_phrase_spread``).

    Session ab-mat1: "Software Development Engineer" matched the role term "development engineer" of a materials
    profile that excludes "software engineer". An exclusion that one of the profile's own ``role_focus_terms`` or
    ``target_titles`` contains never counts.
    """
    if not isinstance(criteria, Mapping):
        return False
    exclusions = [term for term in _criteria_terms(criteria, "exclusion_terms") if len(term.split()) > 1]
    if not exclusions:
        return False
    focus = (*_criteria_terms(criteria, "role_focus_terms"), *_criteria_terms(criteria, "target_titles"))
    return any(names_phrase_spread(title, term) for term in filter_negatives_against_focus(exclusions, focus))


_NUMERIC_GRADE = re.compile(r"l?\d+")
_ROMANCE_ROLE_ENDINGS = ("ero", "era", "dor", "dora", "ista", "ante", "ente", "eur", "euse", "ier", "iere", "ico", "ica")


def is_role_level_word(word: str) -> bool:
    """A level word ("senior", "ii") or a numeric grade ("2", "l4")."""
    return word in rules_data.ROLE_LEVEL_WORDS or bool(_NUMERIC_GRADE.fullmatch(word))


def _edge_level(word: str) -> bool:
    return is_role_level_word(word.removesuffix("."))


def role_title_without_levels(title: str) -> str:
    """Normalize a complete title and remove level prefixes and grades, as in "Sr. Planner II"."""
    words = normalize_role_title(title).split()
    without_prefix = list(dropwhile(_edge_level, words))
    without_suffix = reversed(list(dropwhile(_edge_level, reversed(without_prefix))))
    return " ".join(without_suffix)


def role_family_nouns(allowed_terms: Iterable[str] | None) -> set[str]:
    """The family noun of each role term: its last word once trailing level words are dropped.

    "Senior Data Analyst" -> "analyst", "clinical nurse" -> "nurse", "design lead" -> "design". A level word
    ("senior") or a qualifier ("clinical", "data") shared with a title does not make it the same family.
    """
    return set(_family_nouns(tuple(str(term or "") for term in allowed_terms or ())))


@lru_cache(maxsize=1_024)
def _family_nouns(terms: tuple[str, ...]) -> frozenset[str]:
    nouns: set[str] = set()
    for term in terms:
        # Each part of a compound term ("Occupational Therapist - Graduate Program", "Engineer, Backend") has its
        # own head.
        for part in re.split(r"\s[-–—|]\s|[,;/()]", term.lower()):
            words = re.findall(r"\w+", part)
            # Romance titles name the role before its field ("ingeniero de software", "analista de datos").
            preposition = next((i for i, word in enumerate(words) if word in rules_data.ROLE_FIELD_PREPOSITIONS), None)
            if preposition:
                words = words[:preposition]
            while len(words) > 1 and is_role_level_word(words[-1]):
                words.pop()
            if words and len(words[-1]) >= 3 and not is_role_level_word(words[-1]):
                nouns.add(words[-1])
            # Spanish, Portuguese and French put the role first ("Diseñador UX", "Desarrolladora Backend").
            first = normalize_text(words[0]) if len(words) > 1 else ""
            if len(first) >= 4 and not is_role_level_word(first) and first.endswith(_ROMANCE_ROLE_ENDINGS):
                nouns.add(words[0])
    return frozenset(nouns)


def _shares_stem(word_stem: str, stem: str) -> bool:
    """Irregular plural or inflected forms (Architekt/Architekten, actuary/actuaries) share all but a short tail.

    Deliberately tolerant: this gate only ever rejects, so a near match keeps the posting for body evidence.
    """
    if len(stem) < 5:
        return False
    common = len(os.path.commonprefix([word_stem, stem]))
    return common >= max(5, len(stem) - 1)


def _title_has_family_noun(title_low: str, nouns: set[str]) -> bool:
    """True when a title word is the family noun or one of its gender, plural or inflected forms.

    Compound German titles ("Softwareentwicklerin") name the noun at the end of the word.
    """
    stems = {noun_stem(noun) for noun in nouns}
    for word in re.findall(r"\w+", normalize_text(title_low)):
        word_stem = noun_stem(word)
        if word_stem in stems or any(
            (len(stem) >= 6 and word_stem.endswith(stem)) or _shares_stem(word_stem, stem) for stem in stems
        ):
            return True
    return False


@lru_cache(maxsize=256)
def _noun_sources(terms: tuple[str, ...]) -> dict[str, tuple[str, ...]]:
    """The role terms that give each family noun. Callers only read it."""
    distinct = list(dict.fromkeys(" ".join(normalize_text(term).split()) for term in terms if term.strip()))
    sources: dict[str, list[str]] = {}
    for term in distinct:
        for noun in role_family_nouns([term]):
            sources.setdefault(noun, []).append(term)
    return {noun: tuple(found) for noun, found in sources.items()}


def shared_role_nouns(terms: Iterable[str]) -> tuple[str, ...]:
    """The nouns that two or more role terms share: "analyst" for a profile of data, product and BI analysts."""
    return tuple(noun for noun, found in _noun_sources(tuple(str(term or "") for term in terms)).items() if len(found) >= 2)


def title_names_role_family(title: str, terms: Iterable[str]) -> bool:
    """True when the title holds a family noun of the profile's role terms (see ``role_family_nouns``).

    When one noun is shared by two or more terms (the profile's family: "analyst" in a data-analyst profile), a
    noun that only one term gives ("engineer" of "analytics engineer") counts only with one of that term's
    qualifiers ("Analytics Engineer", not "Customer Engineer"). Without a shared noun every noun counts alone.
    """
    sources = _noun_sources(tuple(str(term or "") for term in terms))
    has_family = any(len(found) >= 2 for found in sources.values())
    title_words = set(re.findall(r"\w+", normalize_text(title)))

    def counts_alone(noun: str) -> bool:
        if not has_family or len(sources[noun]) >= 2:
            return True
        qualifiers = {
            word for word in re.findall(r"\w+", sources[noun][0])
            if word != noun and len(word) >= 3 and not is_role_level_word(word)
            and word not in rules_data.ROLE_FIELD_PREPOSITIONS
        }
        return not qualifiers or bool(qualifiers & title_words)

    nouns = {noun for noun in sources if counts_alone(noun)}
    return bool(nouns) and _title_has_family_noun(title, nouns)


def recombines_role_terms(title: str, role_terms: Iterable[str]) -> bool:
    """Whether ``title`` joins a qualifier of one role term to the family noun of another, or the lead of one to
    the field of another (``recombines_lead_and_field``).

    "Backend Engineer" for the terms "backend developer" and "software engineer": "backend" qualifies one term
    and "engineer" heads another. A title with only the noun ("Sales Engineer") or only a qualifier
    ("Backend Lead") does not count. Level words and short words are never qualifiers.
    """
    role_terms = list(role_terms)
    if recombines_lead_and_field(title, role_terms):
        return True
    terms = [str(term or "").lower() for term in role_terms]
    nouns = role_family_nouns(terms)
    if not nouns or not _title_has_family_noun(title, nouns):
        return False
    noun_stems = {noun_stem(noun) for noun in nouns}
    title_words = re.findall(r"\w+", normalize_text(title))
    title_noun_stems = {noun_stem(word) for word in title_words} & noun_stems
    # The qualifier must come from a term with another noun: "Software Engineer" only drops a word of "software
    # engineer data" (campaign E14: it admitted every Software Engineer posting of Stripe, Roblox, Mozilla...).
    qualifiers = {
        word for term in terms
        if not title_noun_stems.intersection(noun_stem(w) for w in re.findall(r"\w+", normalize_text(term)))
        for word in re.findall(r"\w+", normalize_text(term))
        if len(word) >= 3 and not is_role_level_word(word) and word not in rules_data.ROLE_FIELD_PREPOSITIONS
        and noun_stem(word) not in noun_stems
    }
    return bool(qualifiers.intersection(title_words))


def reordered_title_hits(title: str, role_terms: Iterable[str], signal_terms: Iterable[str] | None = None) -> list[str]:
    """Multi-word role terms a title writes in another word order: with one filler word inside ("Backend Software
    Engineer", "Backend Node Developer" for a profile signalling "node.js") or inverted ("Software Engineer,
    Backend", "Teacher of Physics"). Fillers are the generic ``ROLE_TERM_FILLER_WORDS`` and the words of the
    profile's signal terms.
    """
    fillers = set(rules_data.ROLE_TERM_FILLER_WORDS)
    fillers.update(
        word for term in signal_terms or () for word in re.findall(r"\w+", normalize_text(str(term)))
        if len(word) >= 2 and not is_role_level_word(word)
    )
    normalized = normalize_role_title(title)
    segmented = unify_compound_spellings(normalize_text(title))
    return [
        term for term in sorted(role_terms)
        if names_phrase_with_fillers(normalized, term, fillers)
        or names_inverted_phrase(segmented, term, rules_data.ROLE_LEVEL_WORDS)
    ]


def _is_unleveled_target(title: str, unleveled_targets: list[str]) -> bool:
    """The title holds an unleveled target title and names no other level ("Senior ML Engineer" does)."""
    matched = find_terms(title, unleveled_targets)
    if not matched:
        return False
    target_words = {word for term in matched for word in re.findall(r"\w+", normalize_text(term))}
    return not any(
        is_role_level_word(word) for word in re.findall(r"\w+", normalize_text(title)) if word not in target_words
    )


def _above_manager_levels(level_terms: tuple[str, ...]) -> tuple[str, ...]:
    """The levels above manager (``ABOVE_MANAGER_LEVEL_TERMS``) for a profile whose level words name a management
    level ("manager", "head"); none for any other profile, so an engineer profile asking for "lead" still reads a
    director as another job."""
    named = {normalize_text(term) for term in level_terms}
    return rules_data.ABOVE_MANAGER_LEVEL_TERMS if named & rules_data.MANAGEMENT_LEVEL_TERMS else ()


def is_senior_title(
    title: str,
    allowed_terms: Iterable[str] | None = None,
    *,
    level_terms: Iterable[str] | None = None,
    excluded_level_terms: Iterable[str] | None = None,
    target_titles: Iterable[str] = (),
) -> bool:
    """Match configured levels, retaining senior defaults when unspecified.

    Role focus exempts explicitly targeted management titles from disallowed terms. A title holding one of the
    profile's ``target_titles`` that names no level ("Finance Business Partner") has the level the user asked
    for; excluded and junior levels still fail. A profile whose ``level_terms`` name a management level also
    reads director, VP and head titles as senior (``_above_manager_levels``).
    """
    title_low = title.lower()
    if level_terms is not None:
        level_terms = with_hyphen_space_variants(level_terms)
        # An abbreviation reads with or without its period: "sr." also names "Sr Data Engineer".
        level_terms = (*level_terms, *(term.rstrip(".") for term in level_terms if term.endswith(".")))
        above_manager = _above_manager_levels(level_terms)
        level_terms = (*level_terms, *above_manager)
        named_levels = {normalize_text(term) for term in level_terms}
    else:
        named_levels = set()

    def names_level(text: str) -> bool:
        if level_terms is not None:
            return bool(find_terms(text, level_terms))
        low = text.lower()
        return contains_any_substring(low, rules_data.SENIOR_REQUIRED_TERMS) or contains_any_word_boundary(
            low, rules_data.HIGH_SENIORITY_IC_TERMS)

    unleveled_targets = [target for target in target_titles if target and not names_level(target)]
    if not names_level(title) and not _is_unleveled_target(title, unleveled_targets):
        return False

    focus = tuple(allowed_terms or ())
    effective_wb_disallowed = filter_negatives_against_focus(rules_data.DISALLOWED_TITLE_TERMS_WB, focus)
    # A level the profile asks for ("manager", or the levels above it) is never a disallowed title word.
    effective_wb_disallowed = {term for term in effective_wb_disallowed if term not in named_levels}
    effective_substr_disallowed = filter_negatives_against_focus(rules_data.DISALLOWED_TITLE_TERMS_SUBSTR, focus)

    if effective_wb_disallowed and contains_any_word_boundary(title_low, effective_wb_disallowed):
        return False
    if effective_substr_disallowed and contains_any_substring(title_low, effective_substr_disallowed):
        return False
    excluded = (
        find_terms(title, excluded_level_terms)
        if excluded_level_terms
        else contains_any_word_boundary(title_low, rules_data.JUNIOR_TITLE_TERMS_WB)
    )
    return not excluded


def _normalized_role_terms(
    allowed_terms: Iterable[str] | None, vocabulary: VocabularyPack = EMPTY_PACK
) -> set[str]:
    if not allowed_terms:
        return set(vocabulary.role_terms)
    terms = {str(term).strip().lower() for term in allowed_terms if str(term).strip()}
    if not terms:
        return set(vocabulary.role_terms)
    return terms


@lru_cache(maxsize=256)
def _effective_negatives(negative_terms: tuple[str, ...], focus: tuple[str, ...]) -> frozenset[str]:
    return frozenset(filter_negatives_against_focus(negative_terms, focus))


def score_role_family(
    title: str,
    body_text: str,
    allowed_terms: Iterable[str] | None = None,
    strong_signal_terms: Iterable[str] | None = None,
    data_scientist_signal_terms: Iterable[str] | None = None,
    *,
    vocabulary: VocabularyPack = EMPTY_PACK,
    negatives: RoleNegatives = DEFAULT_ROLE_NEGATIVES,
) -> tuple[int, list[str]]:
    """Score role fit and return the explanatory signal names.

    ``allowed_terms`` changes the role vocabulary; the returned score is a
    heuristic signal for ranking, not a final keep/discard decision.
    """
    raw_terms = tuple(allowed_terms or ())
    if allowed_terms:
        allowed_terms = expand_role_terms(allowed_terms, extra_groups=vocabulary.title_synonym_groups)
    t = (title or "").lower()
    b = (body_text or "").lower()
    score = 0
    signals: list[str] = []
    role_terms = _normalized_role_terms(allowed_terms, vocabulary)
    custom_role_terms = bool(allowed_terms) and role_terms != set(vocabulary.role_terms)
    if custom_role_terms and not vocabulary.role_terms:
        title_exact_hits = find_terms(normalize_role_title(t), sorted({normalize_role_title(term) for term in role_terms}))
    else:
        normalized_title = normalize_role_title(t)
        title_exact_hits = [term for term in role_terms if normalize_role_title(term) in normalized_title]
    if custom_role_terms and not title_exact_hits:
        title_exact_hits = reordered_title_hits(t, role_terms, strong_signal_terms)
    custom_exact_title_match = custom_role_terms and bool(title_exact_hits)

    # Built-in penalties yield when a complete negative phrase is part of the role focus.
    focus = tuple(allowed_terms or ()) if custom_role_terms else ()
    effective_management = _effective_negatives(tuple(rules_data.ROLE_FAMILY_MANAGEMENT_TERMS_WB), focus)
    effective_lead_substr = _effective_negatives(tuple(rules_data.DISALLOWED_TITLE_TERMS_SUBSTR), focus)
    effective_non_tech = _effective_negatives(tuple(negatives.title_terms), focus)
    effective_negative_body = _effective_negatives(tuple(negatives.body_terms), focus)

    if (vocabulary.role_terms or not custom_exact_title_match) and contains_any_word_boundary(
        t, rules_data.JUNIOR_TITLE_TERMS_WB
    ):
        score -= 3
        signals.append("junior_title")

    if effective_management and contains_any_word_boundary(t, effective_management) and not custom_exact_title_match:
        score -= 6
        signals.append("management_title")

    if effective_lead_substr and contains_any_substring(t, effective_lead_substr) and not custom_exact_title_match:
        score -= 4
        signals.append("lead_manager_title")

    if effective_non_tech and contains_any_word_boundary(t, effective_non_tech) and not custom_exact_title_match:
        score -= 5
        signals.append("non_tech_title")

    if title_exact_hits:
        best = max(title_exact_hits, key=len)
        if "data scientist" in best:
            score += 2
            signals.append("title:data_scientist")
        else:
            score += 4
            signals.append(f"title:{best[:30]}")

    effective_strong_signals = {
        str(term).strip().casefold() for term in (strong_signal_terms or allowed_terms or ()) if str(term).strip()
    }
    # Without a vocabulary pack, body signals only count for a title that names the profile's family noun
    # (from role_focus_terms / target_titles): signal terms alone never pass an off-family title. When no family
    # noun can be derived from the profile ("QA", "L4"), the rule does not apply and the earlier, looser check
    # (a bridge title or any role word of four letters or more) is kept.
    family_nouns = role_family_nouns((*raw_terms, *(allowed_terms or ())))
    if family_nouns:
        title_names_family = title_names_role_family(normalize_role_title(t), (*raw_terms, *(allowed_terms or ())))
    else:
        focus_tokens = _role_focus_words(allowed_terms)
        title_names_family = any(term in t for term in rules_data.ROLE_BRIDGE_TITLE_TERMS) or any(
            len(word) >= 4 and word in focus_tokens for word in re.findall(r"\w+", t)
        )
    has_role_noun = bool(score >= 0 and custom_role_terms and not vocabulary.role_terms and title_names_family)
    title_strong_hit = any(_names_signal_term(t, term) for term in effective_strong_signals)
    # Body and terms share the title's compound spellings (expanded role terms already use them).
    normalized_body = unify_compound_spellings(normalize_title_separators(b))
    raw_body_hits = [
        term for term in effective_strong_signals
        if _names_signal_term(normalized_body, unify_compound_spellings(normalize_title_separators(term)))
    ]
    allow_custom_body = has_role_noun and (title_strong_hit or len(raw_body_hits) >= 2)
    body_strong_hits = (
        []
        if custom_role_terms and not custom_exact_title_match and not allow_custom_body
        else raw_body_hits
    )
    if body_strong_hits:
        score += min(4, 1 + len(body_strong_hits))
        signals.append("body:ai_ml_signals")

    # Without a pack, a bridge title ("Software Engineer, Analytics Platform") outside the profile's family earns
    # no bonus from a signal term: only a title with the family noun or an exact role term does.
    packless_off_family = (
        custom_role_terms and not vocabulary.role_terms and not custom_exact_title_match and not has_role_noun
    )
    bridge_title = [term for term in rules_data.ROLE_BRIDGE_TITLE_TERMS if term in t and not packless_off_family]
    if bridge_title and (body_strong_hits or title_strong_hit):
        score += 2
        signals.append("bridge_title+ai")

    if "data scientist" in t:
        effective_ds_signals = {
            str(term).strip().casefold() for term in (data_scientist_signal_terms or ()) if str(term).strip()
        }
        if effective_ds_signals and contains_any_substring(b, effective_ds_signals):
            score += 2
            signals.append("ds_ml_body")
        elif contains_any_substring(b, vocabulary.non_family_signals):
            # Only penalize analytics-only signals when there are NO ML signals
            # in the body; genuine ML DS roles often mention dashboards too.
            score -= 4
            signals.append("ds_analytics_only")

    # Whole words only: "seo" must not match the office list's "Seoul" (campaign C21).
    if effective_negative_body and contains_any_word_boundary(b, effective_negative_body):
        if not custom_exact_title_match:
            score -= 3
            signals.append("negative_body")

    if not any(term in t for term in vocabulary.title_anchor_terms) and body_strong_hits:
        signals.append("title_ambiguous_body_positive")

    # A title headed by another family's role ("Account Executive - CFO Solutions") passes on no profile word that
    # only modifies it (``core.rules.title_heads``), for a profile whose terms name a family noun.
    title_word_hit = bool(title_exact_hits) or title_strong_hit
    if score > 0 and family_nouns and title_word_hit and (
            head := other_family_head(title, (*raw_terms, *vocabulary.role_terms))):
        return 0, [f"other_family_head:{head}", *signals[:5]]
    return score, signals[:6]


def is_allowed_family(
    title: str,
    body_text: str,
    allowed_terms: Iterable[str] | None = None,
    strong_signal_terms: Iterable[str] | None = None,
    data_scientist_signal_terms: Iterable[str] | None = None,
    *,
    vocabulary: VocabularyPack = EMPTY_PACK,
    negatives: RoleNegatives = DEFAULT_ROLE_NEGATIVES,
) -> bool:
    """Return True if title or body aligns with allowed role-family terms."""
    score, _signals = score_role_family(
        title,
        body_text,
        allowed_terms=allowed_terms,
        strong_signal_terms=strong_signal_terms,
        data_scientist_signal_terms=data_scientist_signal_terms,
        vocabulary=vocabulary,
        negatives=negatives,
    )
    return score >= rules_data.ROLE_FAMILY_PASS_SCORE
