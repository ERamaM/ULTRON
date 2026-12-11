"""Redacted Markdown and JSON artifact renderers for finished runs."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path
from urllib.parse import urlsplit

from ultron.core.feeds.attribution import OPEN_GOVERNMENT_LICENCE, licence_url
from ultron.core.models import DiscardRecord, FinalRow, RunSummary

TABLE_HEADER = "| title | company | apply_url | location | remote_policy | eligibility | eligibility_evidence | fit_signals | freshness | match_score | match_band | matched | missing | uncertain | published | updated | first seen | source |"
TABLE_SEP = "|" + "---|" * 18
UNVERIFIED_EMPLOYER_LABEL = "Unverified employer"


def escape_markdown_cell(value: str) -> str:
    """``value`` redacted and escaped for one Markdown table cell or list item (no links, HTML or control chars)."""
    from ultron.core.privacy import redact

    # Clean before redacting: an invisible character can split a token so the redaction misses it.
    text = str(value).replace("\r", "").replace("\n", " ").replace("\t", " ")
    text = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf"})
    text = str(redact(text))
    text = text.replace("\\", "\\\\").replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")
    return text.replace("<", "&lt;").replace(">", "&gt;").strip()


# Characters that would end a Markdown link target or a table cell, percent-encoded inside the link.
_LINK_ESCAPES = str.maketrans({"(": "%28", ")": "%29", "|": "%7C", "<": "%3C", ">": "%3E", "\\": "%5C"})


def markdown_link_target(url: object) -> str:
    """``url`` redacted and ready for a Markdown link target when it is an ``http(s)`` URL with a host, else ``""``.

    Sensitive query values (``token``, ``api_key``...) are redacted with the export boundary's policy, as in the
    application-link column and ``results.json``.
    """
    from ultron.core.privacy import redact

    text = str(redact(str(url or "").strip()))
    if not text or any(ch.isspace() or unicodedata.category(ch) in {"Cc", "Cf"} for ch in text):
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    return text.translate(_LINK_ESCAPES)


def source_cell(row: FinalRow) -> str:
    """Where the posting came from, escaped for a Markdown cell; a credited job source links its listing.

    The source's name links to its listing page (``[Remotive](https://remotive.com/...)``) whenever the row has a
    valid ``http(s)`` listing URL, even when it is also the application link, so every renderer shows the credit
    as a link. Other values are plain escaped text.
    """
    label = escape_markdown_cell(row.source_label)
    target = markdown_link_target(row.listing_url)
    source = f"[{label}]({target})" if label and target else label
    licence = licence_url(row.listing_url)
    credit = f"Licensed under the [{OPEN_GOVERNMENT_LICENCE}]({licence})" if licence else ""
    warning = UNVERIFIED_EMPLOYER_LABEL if row.unverified_employer else ""
    return " / ".join(part for part in (source, credit, warning) if part)


def render_results_markdown(rows: list[FinalRow]) -> str:
    """Render final roles as a redacted Markdown table."""
    lines = [TABLE_HEADER, TABLE_SEP]
    for row in rows:
        fit = ", ".join(row.fit_signals[:3])
        lines.append(
            "| "
            + " | ".join(
                [
                    escape_markdown_cell(row.title),
                    escape_markdown_cell(row.company),
                    escape_markdown_cell(row.apply_url),
                    escape_markdown_cell(row.location),
                    escape_markdown_cell(row.remote_policy),
                    escape_markdown_cell(row.eligibility),
                    escape_markdown_cell(row.eligibility_evidence),
                    escape_markdown_cell(fit),
                    escape_markdown_cell(row.freshness),
                    escape_markdown_cell("" if row.match_score is None else str(row.match_score)),
                    escape_markdown_cell(row.match_band or "unknown"),
                    escape_markdown_cell(", ".join(row.matched_requirements)),
                    escape_markdown_cell(", ".join(row.missing_requirements)),
                    escape_markdown_cell(", ".join(row.uncertain_requirements)),
                    escape_markdown_cell(row.published_at or ""),
                    escape_markdown_cell(row.updated_at or ""),
                    escape_markdown_cell(row.first_seen or ""),
                    source_cell(row),
                ]
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def render_summary_markdown(summary: RunSummary, discards: list[DiscardRecord]) -> str:
    """Render run metrics and discard diagnostics as Markdown."""
    ats_metrics = summary.ats_seed_metrics or {}
    search_metrics = summary.search_query_metrics or {}
    llm_diagnostics = summary.llm_diagnostics or {}
    discovery_metrics = (summary.seed_source_counts or {}).get("discovery_totals", {})
    lines = [
        "## Run Summary",
        "",
        f"1. ATS pages opened vs roles kept: {summary.ats_pages_opened} / {summary.roles_kept}",
        f"   Guardrail saves: {summary.guardrail_saves} | Unsure→keep: {summary.unsure_to_keep_count}"
        f" | Hard-filter overrides: {summary.hard_filter_overrides}",
    ]
    if discovery_metrics:
        lines.append(
            "   Discovery units: "
            f"{discovery_metrics.get('processed', 0)}/{discovery_metrics.get('total', 0)} processed"
            f" | with hits={discovery_metrics.get('with_hits', 0)}"
            f" | coverage={discovery_metrics.get('coverage_pct', 0.0)}%"
            f" | candidates={discovery_metrics.get('hits', 0)}"
        )
    if ats_metrics:
        lines.append(
            "   ATS seeds: "
            f"{ats_metrics.get('seeds_processed', 0)}/{ats_metrics.get('seeds_total', 0)} processed"
            f" | with hits={ats_metrics.get('seeds_with_hits', 0)}"
            f" | coverage={ats_metrics.get('seed_coverage_pct', 0.0)}%"
            f" | failed={ats_metrics.get('seeds_failed', 0)}"
        )
    if search_metrics:
        lines.append(
            "   Search queries: "
            f"{search_metrics.get('queries_processed', 0)}/{search_metrics.get('queries_total', 0)} processed"
            f" | with hits={search_metrics.get('queries_with_hits', 0)}"
            f" | coverage={search_metrics.get('query_coverage_pct', 0.0)}%"
            f" | zero-hit streak={search_metrics.get('zero_hit_query_streak_max', 0)}"
        )
        lines.append(
            "   Recall metrics: "
            f"search_fallback_triggered={summary.search_fallback_triggered}"
            f" | search_fallback_hits={summary.search_fallback_hits}"
            f" | soft_filtered_count={summary.soft_filtered_count}"
        )
    if llm_diagnostics:
        fallback = llm_diagnostics.get("heuristic_fallback", {})
        gate = llm_diagnostics.get("gate", {})
        if gate:
            lines.append(
                "   Agent gate: "
                f"threshold={gate.get('threshold', 0)}"
                f" | sent keep={gate.get('sent_heuristic_keep', 0)}"
                f" | unsure={gate.get('sent_heuristic_unsure', 0)}"
                f" | discard={gate.get('sent_heuristic_discard', 0)}"
                f" | below threshold={gate.get('skipped_below_threshold', 0)}"
                f" | clear keep={gate.get('skipped_clear_keep', 0)}"
            )
        lines.append(
            "   Agent diagnostics: "
            f"parse={llm_diagnostics.get('parse_failures', 0)}"
            f" | timeout={llm_diagnostics.get('timeout_failures', 0)}"
            f" | context={llm_diagnostics.get('context_overflow_failures', 0)}"
            f" | connection={llm_diagnostics.get('connection_failures', 0)}"
            f" | other={llm_diagnostics.get('other_failures', 0)}"
        )
        lines.append(
            "   Heuristic fallback by cause: "
            f"parse={fallback.get('parse', 0)}"
            f" | timeout={fallback.get('timeout', 0)}"
            f" | context={fallback.get('context_overflow', 0)}"
            f" | connection={fallback.get('connection', 0)}"
            f" | other={fallback.get('other', 0)}"
        )
    lines.extend(
        [
            "2. Discard reasons with counts:",
        ]
    )
    for reason, count in sorted(summary.discard_counts.items()):
        lines.append(f"- {escape_markdown_cell(reason)}: {count}")
    lines.append("3. Full query log:")
    for row in summary.full_query_log:
        lines.append(
            f"- {escape_markdown_cell(str(row.get('query_id', '')))}: {escape_markdown_cell(str(row.get('query', '')))} "
            f"(hits={row.get('hits', 0)})"
        )

    if discards:
        lines.append("")
        lines.append("## Discard Samples")
        for discard in discards[:30]:
            lines.append(f"- {escape_markdown_cell(discard.reason)}: {escape_markdown_cell(discard.apply_url)}")
    return "\n".join(lines) + "\n"


def _result_row(row: FinalRow) -> dict:
    data = row.model_dump()
    if link := licence_url(row.listing_url):
        data.update(source_licence=OPEN_GOVERNMENT_LICENCE, source_licence_url=link)
    return data


def write_outputs(
    output_dir: str,
    run_id: str,
    rows: list[FinalRow],
    summary: RunSummary,
    discards: list[DiscardRecord],
) -> tuple[str, str, str]:
    """Write redacted run outputs and return ``(results_md, results_json, summary_md)`` paths."""
    # Exports are an explicit diagnostics boundary: redact recursively before
    # serializing any provider payload or future secret-bearing field.
    from ultron.core.privacy import redact

    run_dir = Path(output_dir) / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    results_md = run_dir / "results.md"
    results_json = run_dir / "results.json"
    summary_md = run_dir / "run_summary.md"

    results_md.write_text(render_results_markdown(rows), encoding="utf-8")
    results_json.write_text(
        json.dumps(
            {
                "run_id": run_id,
                "rows": [redact(_result_row(row)) for row in rows],
                "summary": redact(summary.model_dump(mode="json")),
                "discards": [redact(d.model_dump()) for d in discards],
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    summary_md.write_text(render_summary_markdown(summary, discards), encoding="utf-8")
    return str(results_md), str(results_json), str(summary_md)
