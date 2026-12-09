"""Unattended mode: one deterministic pass with no web search and no agent evaluations."""

from __future__ import annotations

from ultron.stages.finalize import finalize
from ultron.stages.sweep import run_deterministic_stages
from ultron.storage import runs


def run_unattended(
    profile_slug: str, preset: str, overrides: dict | None = None, *, saved_search_id: str | None = None,
) -> dict:
    """new -> the sweep's deterministic stages -> finalize; ambiguous postings stay ``unsure``."""
    run_id = runs.new_run(profile_slug, preset, overrides, saved_search_id=saved_search_id)
    runs.mark_stage(run_id, "new")
    stages = run_deterministic_stages(run_id)
    result = finalize(run_id)
    return {"run_id": run_id, "stages": stages, **result}
