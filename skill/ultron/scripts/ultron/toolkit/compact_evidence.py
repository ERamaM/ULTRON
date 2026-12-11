"""Project ranked dossiers into a compact, source-grounded agent view."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from ultron.core.extractors.text import BODY_SCAN_LIMIT, evidence_sentences
from ultron.core.ranker.lexical import role_evidence_terms
from ultron.core.rules.eligibility_evidence import eligibility_quotes
from ultron.core.rules.term_matching import find_terms

ROLE_HEAD = 360
ROLE_TAIL = 150
ROLE_DETAIL = 900
QUOTE_LIMIT = 260
QUOTE_DETAIL = 650
HEAD_COUNT = 10
SEPARATOR = " | "


def _short_role(stock: str, sentences: list[str], signals: tuple[str, ...], limit: int) -> str:
    remaining_terms = set(find_terms(stock, signals))
    if len(stock) <= limit or not remaining_terms:
        return stock if len(stock) <= limit else stock[:limit].rsplit(" ", 1)[0]
    candidates = [(line, set(find_terms(line, remaining_terms))) for line in sentences if len(line) <= limit]
    output: list[str] = []
    while remaining_terms and limit > 0:
        choices = [(line, terms & remaining_terms) for line, terms in candidates if len(line) <= limit]
        relevant = [(line, terms) for line, terms in choices if terms]
        if not relevant:
            break
        line, matched = max(relevant, key=lambda pair: (len(pair[1]) / len(pair[0]), len(pair[1])))
        output.append(line)
        remaining_terms -= matched
        limit -= len(line) + len(SEPARATOR)
    return SEPARATOR.join(output) if output else stock[:limit].rsplit(" ", 1)[0]


def project_evidence(payload: dict, cache: Iterable[dict], profile: dict, *, detail: bool = False) -> dict:
    """Shorten only displayed evidence, using a full body for the exact open posting when available."""
    bodies = {(row["identity_key"], row["url"]): row.get("job", {}).get("body_text", "")
              for row in cache if row.get("status") == "open" and row.get("url")}
    signals = role_evidence_terms(profile)
    rendered = []
    for position, row in enumerate(payload["dossiers"], start=1):
        dossier = row.copy()
        body = bodies.get((row.get("id"), row["url"]), "") if row.get("status") == "open" else ""
        sentences = evidence_sentences(body)
        role_limit = ROLE_DETAIL if detail else (ROLE_HEAD if position <= HEAD_COUNT else ROLE_TAIL)
        if stock := row.get("role_excerpt"):
            dossier["role_excerpt"] = _short_role(stock, sentences, signals, role_limit)
        quotes, omitted = eligibility_quotes(sentences, QUOTE_DETAIL if detail else QUOTE_LIMIT)
        if quotes:
            dossier["eligibility_quotes"] = quotes
        if omitted or len(body) > BODY_SCAN_LIMIT:
            dossier["eligibility_quotes_omitted"] = True
        rendered.append(dossier)
    return {**payload, "dossiers": rendered, "evidence_mode": "compact"}


def select_evidence_response(
    payload: dict, cache: Iterable[dict], profile: dict, *, compact: bool, detail: bool = False,
    select_response: Callable[[dict], dict] | None = None,
) -> dict:
    """Apply the transport selector while preserving every candidate the stock view could deliver."""
    selected = select_response(payload) if select_response else payload
    if not compact:
        return selected
    ordered_ids = [(row.get("id"), row["url"]) for row in selected["dossiers"]]
    by_identity = {(row.get("id"), row["url"]): row for row in payload["dossiers"]}
    if any(key not in by_identity for key in ordered_ids):
        return selected
    target = {**payload, "dossiers": [by_identity[key] for key in ordered_ids]}
    for key in ("returned", "dossiers_omitted", "truncated"):
        if key in selected:
            target[key] = selected[key]
    projected = project_evidence(target, cache, profile, detail=detail)
    delivered = select_response(projected) if select_response else projected
    delivered_ids = [(row.get("id"), row["url"]) for row in delivered["dossiers"]]
    return delivered if delivered_ids == ordered_ids else selected
