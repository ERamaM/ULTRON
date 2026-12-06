"""Checkpoint of a running ``fetch`` stage, so a fetch cut short resumes instead of starting over.

Every final outcome (a parsed posting, or an error that a new request would not change) is appended to
``fetch_progress.jsonl`` as soon as it is known. A fetch that starts with that file in the run folder reuses those
outcomes by job identity and sends requests only for the rest; a fetch that completes removes the file.
Campaign C18: an agent session ended during fetch, and the restarted fetch sent every page again. The run's vendor
budget already held the first attempt's requests, so 349 postings were skipped as ``vendor_budget_exhausted``.
"""

from __future__ import annotations

import json
from pathlib import Path

from ultron.storage import runs

PROGRESS_FILE = "fetch_progress.jsonl"
# Outcomes that depend on this attempt's budgets or breakers, not on the page: a resumed fetch tries them again.
RETRY_ERRORS = ("skipped_", "vendor_blocked", "host_blocked", "vendor_budget_exhausted", "host_budget_exhausted",
                "request_budget_exhausted")
# HTTP answers that belong to the page. Any other failed request (a timeout, 429 or 5xx) may pass on a new attempt.
FINAL_HTTP_STATUSES = frozenset({404, 410})


def progress_path(out_dir: Path) -> Path:
    """The checkpoint file of the fetch stage in ``out_dir``."""
    return out_dir / PROGRESS_FILE


def load_progress(out_dir: Path) -> dict[str, dict]:
    """Outcomes recorded by an earlier fetch of this run, by identity key: ``{"posting": ...}`` or ``{"error": ...}``.

    A line cut off when the process stopped mid-write is ignored, as is any line that is not an outcome.
    """
    path = progress_path(out_dir)
    if not path.is_file():
        return {}
    done: dict[str, dict] = {}
    for line in runs.jsonl_lines(path.read_text(encoding="utf-8")):
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict) and isinstance(row.get("identity_key"), str) and (
            isinstance(row.get("posting"), dict) or isinstance(row.get("error"), dict)
        ):
            done[row["identity_key"]] = row
    return done


def is_final_error(error: dict) -> bool:
    """Whether a fetch error belongs to the page (kept on resume) rather than to this attempt's budgets."""
    reason = str(error.get("error") or "")
    if reason.startswith("http_error"):
        return error.get("status") in FINAL_HTTP_STATUSES
    return not reason.startswith(RETRY_ERRORS)


def record_posting(out_dir: Path, identity: str, posting: dict) -> None:
    """Checkpoint a parsed posting."""
    runs.append_jsonl(progress_path(out_dir), [{"identity_key": identity, "posting": posting}])


def record_error(out_dir: Path, identity: str, error: dict) -> None:
    """Checkpoint an error, unless a new attempt could end differently."""
    if is_final_error(error):
        runs.append_jsonl(progress_path(out_dir), [{"identity_key": identity, "error": error}])


def clear_progress(out_dir: Path) -> None:
    """Remove the checkpoint once the stage has written its results."""
    progress_path(out_dir).unlink(missing_ok=True)
