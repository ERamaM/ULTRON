"""Markdown summary of an arm comparison report (mean ± sample std over repetitions)."""

from __future__ import annotations

from typing import Any

REPORT_ROWS = (
    ("Precision", "precision"), ("P@5", "precision_at_5"), ("P@10", "precision_at_10"),
    ("Relevant found", "relevant"), ("Pool recall", "pool_recall"), ("Closed rate", "closed_rate"),
    ("Ineligible rate", "ineligible_rate"), ("Role mismatch rate", "role_mismatch_rate"),
    ("Labelled jobs", "labelled"), ("Duplicate rows", "duplicate_rows"), ("Rows", "rows"),
    ("Tokens", "tokens"), ("Tool calls", "tool_calls"), ("Seconds", "seconds"),
)
ARM_ROWS = (
    ("Relevant (all reps)", "union_relevant"), ("Pool recall (all reps)", "union_pool_recall"),
    ("Only this arm", "only_this_arm_relevant"), ("Reps with 0 relevant", "zero_relevant_repetitions"),
    ("Reproducibility, all jobs (Jaccard)", "reproducibility_jaccard"),
    ("Reproducibility, relevant jobs (Jaccard)", "reproducibility_relevant_jaccard"),
)
NOTES = (
    "Pool recall counts the relevant jobs either arm found, not the whole market.",
    "ULTRON's cost covers its whole run, including postings it processed beyond the top N.",
    "Labels are blind to the arm, but URL hosts can hint at the source (ATS board or aggregator).",
)


def _value(value: Any) -> str:
    return "-" if value is None else f"{value:g}" if isinstance(value, float) else str(value)


def _cell(stat: dict[str, Any]) -> str:
    if stat["mean"] is None:
        return "-"
    spread = f" ± {stat['std']:g}" if stat["std"] is not None else ""
    return f"{stat['mean']:g}{spread} (n={stat['n']})"


def _row(label: str, cells: list[str]) -> str:
    return f"| {label} | " + " | ".join(cells) + " |"


def _header(report: dict[str, Any]) -> list[str]:
    lines = [f"# Arm comparison: {report['session']}", ""]
    if not report["complete"]:
        problems = [*report["problems"], f"{report['pending_jobs']} jobs with pending labels"]
        lines += ["**Partial result:** " + "; ".join(problems), ""]
    spot = report.get("spotcheck") or {}
    pipeline = "; ".join(
        f"{arm} " + ", ".join(f"rep {rep}: {_value(sec)}" for rep, sec in sorted(reps.items()))
        for arm, reps in sorted(report["pipeline_seconds"].items())
    )
    return lines + [
        (f"Top N: {report['top_n']} · pooled jobs: {report['pool']['jobs']} · relevant in pool: "
         f"{report['pool']['relevant']} · ULTRON {report['ultron_version']}"),
        "",
        (f"Spot check: {spot.get('compared', 0)} of {spot.get('size', 0)} compared, disagreement "
         f"{_value(spot.get('disagreement_rate'))}"),
        "",
        f"ULTRON pipeline seconds (create to finalize): {pipeline or '-'}",
        "",
    ]


def report_markdown(report: dict[str, Any]) -> str:
    """A short human summary of ``report``."""
    arms = sorted(report["arms"])
    data = report["arms"]
    lines = [*_header(report), _row("Metric", arms), "|---|" + "---|" * len(arms)]
    lines += [_row(label, [_cell(data[a]["aggregate"][key]) for a in arms]) for label, key in REPORT_ROWS]
    lines += [_row(f"{field.replace('_', ' ').capitalize()} per relevant (pooled)",
                   [_value(data[a]["cost_per_relevant"][field]) for a in arms])
              for field in ("tokens", "tool_calls", "seconds")]
    lines += [_row(label, [_value(data[a][key]) for a in arms]) for label, key in ARM_ROWS]
    lines += ["", *(f"- {note}" for note in NOTES), ""]
    for pair, values in report["between_arms"].items():
        lines.append(f"- {pair}: Jaccard all {_value(values['jaccard_all'])}, "
                     f"relevant {_value(values['jaccard_relevant'])}")
    return "\n".join(lines + _paired_lines(report.get("paired_search") or [])
                     + _usage_lines(report.get("resource_usage") or {})
                     + _second_phase_lines(report.get("second_phase") or {})) + "\n"


def _usage_lines(usage: dict[str, Any]) -> list[str]:
    if not usage:
        return []
    fields = ("uncached_input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens",
              "api_seconds", "capture_seconds")
    labels = ["Arm", "Repetition", "Uncached input", "Cache read", "Cache write", "Output", "API seconds", "Capture seconds"]
    lines = ["", "## Resource usage by repetition", "", "| " + " | ".join(labels) + " |",
             "|" + "---|" * len(labels)]
    for arm, reps in sorted(usage.items()):
        for rep, cost in sorted(reps.items()):
            lines.append(_row(arm, [rep, *(_value(cost.get(field)) for field in fields)]))
    return lines


def _second_phase_lines(phase: dict[str, Any]) -> list[str]:
    """The second-phase table: new relevant jobs and cost per run next to the first phase."""
    arms = phase.get("arms") or {}
    if not arms:
        return []
    lines = ["", "## Second phase", "", f"New relevant jobs in the pool: {phase['new_relevant_in_pool']}", "",
             ("| Arm | New relevant found | New relevant missed | Tokens per run (day 1 / day 2) |"
             " Seconds per run (day 1 / day 2) |"), "|---|---|---|---|---|"]
    for key, row in arms.items():
        lines.append(
            f"| {key} | {row['new_relevant_found']} | {row['new_relevant_missed']} | "
            f"{_value(row['first_phase_tokens_per_run'])} / {_value(row['tokens_per_run'])} | "
            f"{_value(row['first_phase_seconds_per_run'])} / {_value(row['seconds_per_run'])} |"
        )
    return lines


def _paired_lines(comparisons: list[dict[str, Any]]) -> list[str]:
    if not comparisons:
        return []
    lines = ["", "## Paired comparison of relevant jobs in the top N", ""]
    for pair in comparisons:
        lines += [
            f"### {pair['ultron']} vs {pair['baseline']}",
            "",
            (f"**{pair['verdict'].replace('_', ' ').capitalize()}** - mean known difference "
            f"{_value(pair['mean_delta']['mean'])} - exact sign-test p {_value(pair['p_value'])} "
            f"(threshold {pair['threshold']:g})"),
            "",
            (f"ULTRON wins: {pair['ultron_wins']} - baseline wins: {pair['baseline_wins']} - "
             f"ties: {pair['ties']} - pairs sensitive to unknown labels: {pair['label_sensitive_pairs']}"),
            "",
            "| Pair | Known difference | Range with unknown labels |",
            "|---|---|---|",
        ]
        lines.extend(f"| {rep} | {d['known']:+d} | {d['lower']:+d} to {d['upper']:+d} |"
                     for rep, d in pair["repetitions"].items())
        lines.append("")
    return lines
