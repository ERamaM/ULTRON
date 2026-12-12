"""Checkpoint of a running ``fetch`` stage, so a fetch cut short resumes instead of starting over.

Every final outcome (a parsed posting, or an error that a new request would not change) is appended to
``fetch_progress.jsonl`` as soon as it is known. A fetch that starts with that file in the run folder reuses those
outcomes by job identity and sends requests only for the rest; a fetch that completes removes the file.
Campaign C18: an agent session ended during fetch, and the restarted fetch sent every page again. The run's vendor
budget already held the first attempt's requests, so 349 postings were skipped as ``vendor_budget_exhausted``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from ultron.core.discovery.employer_links import EMPLOYER_INDEX
from ultron.core.models import CandidateUrl
from ultron.storage import runs

PROGRESS_FILE = "fetch_progress.jsonl"
# Errors that belong to the page itself and that a new request would repeat. Every other error (budget skips,
# breakers, DNS failures, timeouts, 429 or 5xx) is left out of the checkpoint, so a resumed fetch tries it again.
FINAL_ERRORS = ("expired_or_closed", "js_shell", "redirected_to_home_page", "extract_failed")
# Failed requests that answered with a status are final only when the page is gone.
STATUS_ERRORS = ("http_error", "inaccessible")
FINAL_HTTP_STATUSES = frozenset({404, 410})


def checkpoint_key(candidate: CandidateUrl, identity: str) -> str:
    """Bind derived links and feed listings to their evidence when a different source can replace them."""
    if candidate.source_type == EMPLOYER_INDEX or candidate.source_type.startswith("feed:"):
        signature = hashlib.sha256(candidate.model_dump_json().encode()).hexdigest()
        return f"{identity}:{signature}"
    return identity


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
    raw = path.read_bytes()
    if raw and not raw.endswith(b"\n"):
        # Drop the line cut off mid-write (it may end inside a multibyte character), so it neither breaks decoding
        # nor takes the next outcome onto the same line.
        raw = raw[: raw.rfind(b"\n") + 1]
        path.write_bytes(raw)
    done: dict[str, dict] = {}
    for line in runs.jsonl_lines(raw.decode("utf-8", errors="replace")):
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
    """Whether a fetch error belongs to the page (kept on resume) rather than to this attempt or the network."""
    reason = str(error.get("error") or "")
    if reason.startswith(STATUS_ERRORS):
        return error.get("status") in FINAL_HTTP_STATUSES
    if reason.startswith("url_rejected"):
        return "dns" not in reason
    return reason.startswith(FINAL_ERRORS)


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
