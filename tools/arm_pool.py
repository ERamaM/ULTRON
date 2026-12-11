"""Pooling and blind labels for the arm comparison: one job id per posting, arms hidden.

Only the scored rows (the top N of every repetition) are pooled. Rows are one job when their canonical
posting identity matches or company, title and location provide an alias. Greenhouse requisitions
use corroborated posting IDs for cross-URL matches. A company, title and location alias cannot join distinct
requisitions on a known ATS board. The session keeps job IDs and labels across ingestions.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from typing import Any

import yaml
from arm_metrics import LABEL_FIELDS
from arm_pool_identity import PoolIdentity, confirmed_greenhouse_groups, prior_ids, row_identity

PENDING = "pending"
LABEL_VALUES = (True, False, None, PENDING)
_ScoredRow = tuple[str, str, int, dict[str, str]]
LABELS_HEADER = (
    "# Blind labels: one entry per pooled job, arms hidden. Replace each 'pending' with true, false or\n"
    "# null (null = cannot tell; left out of the metrics).\n"
    "# relevant: worth applying to for this profile (needs open, eligible and role_fit not false).\n"
    "# open: still accepting applications. eligible: the candidate may apply (location, remote,\n"
    "# authorization). role_fit: the role matches the profile. Several variants = same posting.\n"
)


class LabelError(ValueError):
    """The labels or spot-check file is malformed or contradictory."""


class _Clusters:
    """Union-find over row keys."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def find(self, key: str) -> str:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def union(self, keys: list[str]) -> None:
        roots = sorted({self.find(key) for key in keys})
        for root in roots[1:]:
            self.parent[root] = roots[0]


def _title_clusters(identities: list[PoolIdentity]) -> _Clusters:
    clusters = _Clusters()
    for item in identities:
        clusters.union([item.key, item.alias] if item.alias else [item.key])

    evidence: dict[tuple[str, str], str] = {}
    ambiguous: set[str] = set()
    for item in identities:
        if req := item.requisition:
            root = clusters.find(item.key)
            if evidence.setdefault((root, req.board), req.identity) != req.identity:
                ambiguous.add(root)
    if not ambiguous:
        return clusters

    # An unconfirmed alias could connect either requisition, including through another title or URL.
    # Keep canonical identities in a contested component without choosing one side of that alias.
    confirmed = _Clusters()
    for item in identities:
        keys = [item.key]
        if item.alias and clusters.find(item.key) not in ambiguous:
            keys.append(item.alias)
        confirmed.union(keys)
    return confirmed


def scored_rows(state: dict[str, Any]) -> list[_ScoredRow]:
    """``(arm, rep, index, row)`` for the top N rows of every ingested repetition."""
    top_n = state["top_n"]
    return [(arm, rep, index, row)
            for arm, reps in sorted(state["arms"].items())
            for rep, entry in sorted(reps.items())
            for index, row in enumerate(entry.get("rows", [])[:top_n])]


def _job_id(identity: str) -> str:
    return "j" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]


def _unused_id(identities: list[str], used: set[str]) -> str:
    """A fresh job id for a cluster, never one another current cluster already holds."""
    candidates = [*identities, *(f"{identities[0]}#{n}" for n in range(1, 1000))]
    return next(job for job in map(_job_id, candidates) if job not in used)


def _pick_id(existing: list[str], identities: list[str], used: set[str]) -> tuple[str, list[str]]:
    """The cluster's job id and the ids whose labels no longer apply (empty when nothing changed).

    Several existing ids mean the cluster merged former jobs. An existing id already taken by another
    cluster means a former job split; both halves must be judged again.
    """
    free = [job for job in existing if job not in used]
    job = free[0] if free else _unused_id(identities, used)
    if len(existing) > 1:
        return job, existing
    if existing and job != existing[0]:
        return job, [existing[0], job]
    return job, []


def assign_ids(state: dict[str, Any]) -> dict[str, Any]:
    """Cluster the scored rows and give each cluster a job id, reusing ids already in ``state``.

    Updates the identity-key-to-job-ID cache in state. Returns the jobs, scored row IDs and old label groups
    affected by merges or splits. Separately identifies merges corroborated by a Greenhouse requisition.
    """
    rows = [(item, row_identity(item[3])) for item in scored_rows(state)]
    row_identities = [identity for _, identity in rows]
    clusters = _title_clusters(row_identities)
    confirmed = confirmed_greenhouse_groups(row_identities)
    for keys in confirmed.values():
        clusters.union(list(keys))
    confirmed_roots = {clusters.find(anchor) for anchor in confirmed}

    members: dict[str, list[tuple[_ScoredRow, PoolIdentity]]] = {}
    for item, identity in rows:
        members.setdefault(clusters.find(identity.key), []).append((item, identity))
    known = state.setdefault("job_ids", {})
    previous = {root: {job for _, identity in group for job in prior_ids(identity, known)}
                for root, group in members.items()}
    old_counts = Counter(job for ids in previous.values() for job in ids)
    jobs: dict[str, dict[str, Any]] = {}
    row_ids: dict[tuple[str, str, int], str] = {}
    relabel: list[list[str]] = []
    confirmed_merges: dict[str, list[str]] = {}
    used: set[str] = set()
    for root, group in members.items():
        identities = sorted({identity.key for _, identity in group})
        existing = sorted(previous[root])
        job, stale = _pick_id(existing, identities, used)
        if stale:
            relabel.append(stale)
            if root in confirmed_roots and len(existing) > 1 and all(old_counts[old] == 1 for old in existing):
                confirmed_merges[job] = existing
        used.add(job)
        known.update(dict.fromkeys(identities, job))
        first = group[0][0][3]
        variants = sorted({(row["apply_url"], row.get("location", "")) for (*_, row), _ in group})
        jobs[job] = {"title": first["title"], "company": first.get("company", ""),
                     "variants": [{"apply_url": url, "location": loc} for url, loc in variants]}
        row_ids.update({(arm, rep, index): job for (arm, rep, index, _), _ in group})
    return {"jobs": jobs, "rows": row_ids, "relabel": relabel, "confirmed_merges": confirmed_merges}


def blind_order(job_id: str, salt: str) -> str:
    """A stable shuffle key, so entries never appear in arm or rank order."""
    return hashlib.sha256(f"{salt}:{job_id}".encode()).hexdigest()


def _check_value(job_id: str, field: str, value: Any) -> None:
    if not (value is None or isinstance(value, bool) or value == PENDING):
        raise LabelError(f"{job_id}: {field} must be true, false, null or pending")


def _check_consistent(job_id: str, label: dict[str, Any]) -> None:
    if label["relevant"] is True and any(label[field] is False for field in ("open", "eligible", "role_fit")):
        raise LabelError(f"{job_id}: relevant is true but open, eligible or role_fit is false")


def _compatible_labels(previous: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not previous:
        return None
    merged: dict[str, Any] = {}
    for field in LABEL_FIELDS:
        values = {label.get(field, PENDING) for label in previous}
        known = {value for value in values if isinstance(value, bool)}
        if len(known) > 1:
            return None
        merged[field] = next(iter(known), None if None in values else PENDING)
    try:
        _check_consistent("merged", merged)
    except LabelError:
        return None
    return merged


def reconcile_labels(
    pooled: dict[str, Any], existing: dict[str, dict[str, Any]],
    superseded: dict[str, list[dict[str, Any]]],
) -> tuple[list[list[str]], dict[str, list[dict[str, Any]]]]:
    """Archive changed labels and reuse agreement only for independently confirmed merges."""
    archive = {job: list(history) for job, history in superseded.items()}
    confirmed = {frozenset(ids): job for job, ids in pooled["confirmed_merges"].items()}
    original = existing.copy()
    relabel = []
    for group in pooled["relabel"]:
        previous = []
        for job in group:
            existing.pop(job, None)
            if job in original:
                label = original[job]
                previous.append(label)
                history = archive.setdefault(job, [])
                if label not in history:
                    history.append(label)
        merged_id = confirmed.get(frozenset(group))
        if merged_id and (merged_label := _compatible_labels(previous)) is not None:
            existing[merged_id] = merged_label
        else:
            relabel.append(group)
    return relabel, archive


def _label_rows(text: str, session: str) -> list[Any]:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise LabelError(f"invalid YAML{where}") from None
    if not isinstance(data, dict) or not isinstance(data.get("jobs"), list):
        raise LabelError("expected a mapping with a 'jobs' list")
    if data.get("session") != session:
        raise LabelError(f"the file belongs to session {data.get('session')!r}, not {session!r}")
    return data["jobs"]


def _parse_label_rows(rows: list[Any], fields: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    labels: dict[str, dict[str, Any]] = {}
    for job in rows:
        if not isinstance(job, dict) or not isinstance(job.get("id"), str):
            raise LabelError("every job needs an id")
        if job["id"] in labels:
            raise LabelError(f"{job['id']}: listed twice")
        for field in fields:
            _check_value(job["id"], field, job.get(field, PENDING))
        labels[job["id"]] = {field: job.get(field, PENDING) for field in fields}
    if fields == LABEL_FIELDS:
        for job_id, label in labels.items():
            _check_consistent(job_id, label)
    return labels


def parse_labels(text: str, session: str, fields: tuple[str, ...] = LABEL_FIELDS) -> dict[str, dict[str, Any]]:
    """Validated labels by job id from a labels or spot-check file of ``session``."""
    return _parse_label_rows(_label_rows(text, session), fields)


def _variant_keys(job: dict[str, Any]) -> set[str]:
    variants = job.get("variants", [])
    if not isinstance(variants, list) or any(
        not isinstance(variant, dict) or not isinstance(variant.get("apply_url"), str)
        or not variant["apply_url"] for variant in variants
    ):
        raise LabelError("job variants must be a list of application URLs")
    return {row_identity({"apply_url": variant["apply_url"], "title": ""}).key for variant in variants}


def parse_spotcheck(
    text: str, session: str, jobs: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Return comparable judgments and IDs whose sampled requisition evidence no longer matches the pool."""
    rows = _label_rows(text, session)
    labels = _parse_label_rows(rows, ("relevant",))
    stale = sorted(
        row["id"] for row in rows
        if row["id"] not in jobs or not _variant_keys(row) <= _variant_keys(jobs[row["id"]])
    )
    for job in stale:
        del labels[job]
    return labels, stale


def scoring_labels(labels: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """``labels`` with ``pending`` read as unknown (``None``)."""
    return {job: {field: (None if value == PENDING else value) for field, value in label.items()}
            for job, label in labels.items()}


def pending_jobs(labels: dict[str, dict[str, Any]], jobs: dict[str, Any]) -> list[str]:
    """Pooled jobs missing from ``labels`` or with any field still ``pending``."""
    return sorted(job for job in jobs if job not in labels or PENDING in labels[job].values())


def labels_yaml(session: str, jobs: dict[str, dict[str, Any]], existing: dict[str, dict[str, Any]]) -> str:
    """The blind labels file: every pooled job once, shuffled, known labels kept."""
    entries = []
    for job_id in sorted(jobs, key=lambda item: blind_order(item, session)):
        known = existing.get(job_id, {})
        entries.append({"id": job_id, **jobs[job_id], **{f: known.get(f, PENDING) for f in LABEL_FIELDS}})
    body = yaml.safe_dump({"session": session, "jobs": entries}, allow_unicode=True, sort_keys=False)
    return LABELS_HEADER + body


def spotcheck_yaml(session: str, jobs: dict[str, dict[str, Any]], size: int) -> str:
    """A reproducible blind sample of ``size`` pooled jobs for the user to label ``relevant``."""
    sample = sorted(jobs, key=lambda item: blind_order(item, f"spot:{session}"))[:size]
    entries = [{"id": job_id, **jobs[job_id], "relevant": PENDING} for job_id in sample]
    header = "# Spot check: set relevant to true, false or null for each job without looking at labels.yaml.\n"
    return header + yaml.safe_dump({"session": session, "jobs": entries}, allow_unicode=True, sort_keys=False)


def agreement(labels: dict[str, dict[str, Any]], spot: dict[str, dict[str, Any]], threshold: float) -> dict[str, Any]:
    """Agreement on ``relevant`` between the labels and the user's spot check."""
    judged = {job: value["relevant"] for job, value in spot.items() if value["relevant"] in (True, False)}
    compared = {job: v for job, v in judged.items() if labels.get(job, {}).get("relevant") in (True, False)}
    disagree = sorted(job for job, value in compared.items() if labels[job]["relevant"] is not value)
    rate = round(len(disagree) / len(compared), 4) if compared else None
    # A sampled job is pending until both the user and the main labels have judged it.
    pending = sum(1 for job, value in spot.items()
                  if value["relevant"] == PENDING or labels.get(job, {}).get("relevant", PENDING) == PENDING)
    return {"compared": len(compared), "pending": pending, "disagreements": disagree,
            "disagreement_rate": rate, "relabel": rate is not None and rate > threshold}
