"""Agent evaluation records: ``evaluate record`` and ``evaluate pending``.

Both require the ``filter`` stage to be done (``StageOrderError("evaluate", "filter")``
otherwise); ``evaluate`` itself has no declared prerequisite in ``runs.STAGE_REQUIRES``.
"""

from __future__ import annotations

import json
import re
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from pydantic import ValidationError

from ultron.core.decision.evaluation_evidence import evaluation_prompt_terms, posting_decision_evidence
from ultron.core.extractors.notice import approval, review_token
from ultron.core.models import JobEvaluation
from ultron.core.rules.geography import build_geo_body_excerpt
from ultron.core.rules.region_countries import scope_place_terms, widest_covered_region
from ultron.core.rules.term_matching import normalize_text
from ultron.infra.file_lock import open_file_lock
from ultron.salary.display import evaluation_salary_evidence
from ultron.storage import runs

EXCERPT_CHARS = 1500
GEO_EXCERPT_CHARS = 800
# A location listing more places than this is shown as a count, the profile's places in it and a short sample: a job
# feed lists every country it accepts (about 200 for "anywhere"), twice per item (location and remote text).
MAX_LISTED_PLACES = 12
SAMPLE_PLACES = 5
# What an evaluation item shows for a place field that only repeats the location (Himalayas lists, ab-fin6).
SAME_AS_LOCATION = "(same as location)"


class RecordError(ValueError):
    """Invalid evaluation input; ``payload`` is the JSON error detail."""

    def __init__(self, payload: dict):
        super().__init__(json.dumps(payload, ensure_ascii=False))
        self.payload = payload


def _filtered_run(run_id: str) -> dict:
    run = runs.load_run(run_id)
    if "filter" not in run["stages_done"]:
        raise runs.StageOrderError("evaluate", "filter")
    return run


def _document_decision(entry: dict, row: dict, evaluation: JobEvaluation, number: int) -> dict:
    if evaluation.verdict == "discard" and not evaluation.keep:
        return {}
    if evaluation.verdict == "keep" and evaluation.keep and evaluation.open_status_ok:
        proof = approval(entry, row.get("document_evidence"), today=datetime.now(UTC).date())
        if proof:
            return {"document_approval": proof}
    raise RecordError({
        "line": number, "identity_key": entry["identity_key"],
        "reason": "Discard or provide document_evidence quoting a future application deadline and how to apply.",
    })


def record_evaluations(run_id: str, path: Path) -> dict:
    """Store agent evaluation verdicts for ambiguous postings in a run.

    A missing file, or one with no evaluation line, raises ``RecordError``: nothing is recorded silently.
    """
    run = _filtered_run(run_id)
    out_dir = runs.run_dir(run_id)
    queue = runs.read_jsonl(out_dir / "ambiguous.jsonl")
    ambiguous = {r["identity_key"] for r in queue}
    documents = {r["identity_key"]: r for r in queue if r.get("document_review")}
    valid = ambiguous | {r["identity_key"] for r in runs.read_jsonl(out_dir / "kept.jsonl")}

    source = Path(path)
    if not source.is_file():
        raise RecordError({"line": 0, "reason": f"evaluation file not found: {source.name}"})
    parsed: list[tuple[str, dict]] = []
    for number, line in enumerate(runs.jsonl_lines(source.read_text(encoding="utf-8")), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise RecordError({"line": number, "reason": f"invalid JSON: {exc}"}) from None
        if not isinstance(row, dict) or not isinstance(row.get("identity_key"), str):
            raise RecordError({"line": number, "reason": "expected an object with a string identity_key"})
        key = row["identity_key"]
        if key not in valid:
            raise RecordError({
                "line": number, "identity_key": key,
                "reason": "identity_key is not in this run's ambiguous or kept postings",
            })
        expected = (review_token(run_id, documents[key]) if key in documents
                    else run.get("changed_reviews", {}).get(key))
        if expected and row.get("review_token") != expected:
            raise RecordError({"line": number, "identity_key": key,
                               "reason": "Evidence changed. Copy review_token from a fresh evaluate pending item."})
        try:
            evaluation = JobEvaluation.model_validate(row.get("evaluation"))
        except ValidationError as exc:
            reason = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
            raise RecordError({"line": number, "identity_key": key, "reason": reason}) from None
        evaluation.evaluation_source = "agent"
        record = {"identity_key": key, "evaluation": evaluation.model_dump(mode="json")}
        if key in documents:
            record.update(_document_decision(documents[key], row, evaluation, number))
        parsed.append((key, record))
    if not parsed:
        # An empty file is almost always a write that failed: recording nothing must not look like success.
        raise RecordError({"line": 0, "reason": "the evaluation file holds no evaluations"})

    with closing(open_file_lock(out_dir / ".evaluations.lock", exclusive=True)):
        merged = {r["identity_key"]: r for r in runs.read_jsonl(out_dir / "evaluations.jsonl")}
        for key, record in parsed:
            merged.pop(key, None)  # re-insert so file order follows the last write
            merged[key] = record
        runs.write_jsonl(out_dir / "evaluations.jsonl", merged.values())
        runs.mark_stage(run_id, "evaluate")

    return {
        "recorded": len(parsed),
        "pending": len(valid - merged.keys()),
        "pending_ambiguous": len(ambiguous - merged.keys()),
    }


def _in_scope(place: str, terms: tuple[str, ...], pattern: re.Pattern[str] | None) -> bool:
    folded = " ".join(normalize_text(place).split())
    return bool(pattern and pattern.search(folded)) or any(f" {folded} " in f" {term} " for term in terms)


def compact_place_list(text: str, scope_terms: tuple[str, ...]) -> str:
    """``text``, or for a list of more than ``MAX_LISTED_PLACES`` comma-separated places a short summary.

    The summary keeps the count, every listed place in the profile's scope (``scope_place_terms``: "Spain" for
    "Remote Spain", every European country for "Remote EU") and the first ``SAMPLE_PLACES`` places:
    "198 places incl. Spain (e.g. Albania, Andorra, ...)", naming the widest region the list mostly covers ("151
    places covering most of EMEA incl. Spain ..."); such a list that names none of the scope's places says so. When
    the scope's countries cannot be told ("Remote LATAM"), the list is kept whole.
    """
    places = [part.strip() for part in str(text or "").split(",") if part.strip()]
    if len(places) <= MAX_LISTED_PLACES:
        return text
    terms = scope_place_terms(scope_terms)
    if terms is None:
        return text
    alternatives = "|".join(re.escape(term) for term in sorted(terms, key=len, reverse=True))
    pattern = re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)") if terms else None
    found = [place for place in places if _in_scope(place, terms, pattern)]
    sample = ", ".join(places[:SAMPLE_PLACES])
    incl = f" incl. {', '.join(dict.fromkeys(found))}" if found else ""
    region = widest_covered_region(places)
    covering = f" covering most of {region}" if region else ""
    if region and terms and not found:
        incl = ", none in the profile's scope"
    return f"{len(places)} places{covering}{incl} (e.g. {sample}, ...)"


def _place_field(job: dict, field: str, homes: tuple[str, ...]) -> str:
    """A place field of ``job`` for an evaluation item, shown once: a copy of the location says so."""
    text = job.get(field) or ""
    if field != "location" and text and text.strip() == str(job.get("location") or "").strip():
        return SAME_AS_LOCATION
    return compact_place_list(text, homes)


def _scope_terms(profile: dict) -> tuple[str, ...]:
    scope = (profile.get("criteria") or {}).get("location_scope") or {}
    if not isinstance(scope, dict):
        return ()
    return tuple(str(term) for key in ("preferred", "eligibility_terms") for term in (scope.get(key) or ()))


def pending_batch(run_id: str, limit: int = 10) -> dict:
    """Return up to ``limit`` unevaluated ambiguous postings for ``run_id``."""
    run = _filtered_run(run_id)
    out_dir = runs.run_dir(run_id)
    done = {r["identity_key"] for r in runs.read_jsonl(out_dir / "evaluations.jsonl")}
    rows = runs.read_jsonl(out_dir / "ambiguous.jsonl") + runs.read_jsonl(out_dir / "kept.jsonl")
    todo = [r for r in rows if r["identity_key"] not in done]
    # R15: heuristic "unsure" rows first, then rescued heuristic discards (they stay discarded unless evaluated),
    # then the keeps, and the semantic rescues of role-family discards last (stable sort keeps file order, which is
    # best score first for the semantic rescues, within each group).
    # The additional employer reviews cannot push earlier items out of a fixed agent budget.
    todo.sort(key=lambda r: (r.get("requested_review", False), "semantic_rescue" in r,
                             (r.get("heuristic") or {}).get("verdict") != "unsure", "rescued_discard" not in r))
    items = []
    profile = run.get("profile_snapshot") or {}
    homes = _scope_terms(profile)
    prompt_terms = evaluation_prompt_terms(profile)
    for row in todo[: max(limit, 0)]:
        job, heuristic = row["job"], row["heuristic"]
        body = job.get("body_text") or ""
        excerpt = body[:EXCERPT_CHARS]
        item = {
            "identity_key": row["identity_key"],
            "title": job.get("title", ""),
            "company": job.get("company", ""),
            "location": _place_field(job, "location", homes),
            "remote_text": _place_field(job, "remote_text", homes),
            "applicant_locations": _place_field(job, "applicant_locations", homes)[:1000],
            "heuristic": {"verdict": heuristic.get("verdict"), "discard_reason": heuristic.get("discard_reason")},
            "body_excerpt": excerpt,
            "geo_excerpt": build_geo_body_excerpt(body, max_chars=GEO_EXCERPT_CHARS),
        }
        if token := run.get("changed_reviews", {}).get(row["identity_key"]):
            item["review_token"] = token
            if row.get("location_copies"):
                item["other_listed_locations"] = [place[:200] for place in row["location_copies"]]
        evidence = posting_decision_evidence(body, excerpt, prompt_terms) | evaluation_salary_evidence(body)
        if evidence:
            item["decision_evidence"] = evidence
        if row.get("document_review"):
            item["document_review"] = True
            item["review_token"] = review_token(run_id, row)
            item["body_excerpt"] = body
        if row.get("role_review"):
            item["role_review"] = True
        if "semantic_rescue" in row:
            item["semantic_rescue"] = str((row["semantic_rescue"] or {}).get("why") or "")
        items.append(item)
    return {"pending": len(todo), "returned": len(items), "items": items}
