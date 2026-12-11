"""Display formatting for disclosed vacancy compensation."""

from __future__ import annotations

from ultron.salary.disclosure import extract_salaries_from_text

SALARY_SCAN_CHARS = 20_000

_PERIOD_LABEL = {"annual": "year", "monthly": "month", "daily": "day", "hourly": "hour"}


def format_amount(value: float) -> str:
    """Format an amount with thousands separators and at most two decimals, trailing zeros dropped."""
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def format_salary_disclosure(body_text: str) -> str:
    """Format the first usable disclosure in its stated period."""
    hits = extract_salaries_from_text((body_text or "")[:SALARY_SCAN_CHARS])
    if not hits:
        return ""
    hit = hits[0]
    low, high = hit.get("low"), hit.get("high")
    if low is None and high is None:
        return ""
    bound = low if low is not None else high
    amounts = format_amount(bound)
    if low is not None and high is not None and low != high:
        amounts += "\u2013" + format_amount(high)
    return f"{hit['currency']} {amounts} / {_PERIOD_LABEL[hit['period']]}"


_MAX_EVALUATION_DISCLOSURES = 4
_DISCLOSURE_FIELDS = ("currency", "period", "low", "high", "markets", "compensation_type", "gross_or_net", "snippet")


def evaluation_salary_evidence(body: str) -> dict:
    """Return bounded, source-backed pay bands in the stated period for an evaluation item."""
    truncated = len(body) > SALARY_SCAN_CHARS
    text = body[:SALARY_SCAN_CHARS]
    if truncated:
        # Keep completed lines and sentences. A partial range can parse as a valid single salary.
        boundary = max(text.rfind(delimiter) for delimiter in ("\n", ". ", "! ", "? "))
        text = text[: boundary + 1]
    hits = extract_salaries_from_text(text)
    evidence = {}
    if hits:
        evidence["salary_disclosures"] = [
            {field: hit[field] for field in _DISCLOSURE_FIELDS if hit.get(field) is not None}
            for hit in hits[:_MAX_EVALUATION_DISCLOSURES]
        ]
    if len(hits) > _MAX_EVALUATION_DISCLOSURES or truncated:
        evidence["salary_disclosures_omitted"] = True
    return evidence
