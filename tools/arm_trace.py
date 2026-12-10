"""Miss trace for an ULTRON arm: what its runs did with each relevant job the arm did not export.

For every relevant pooled job that no first-phase repetition of the arm put in its top N, each repetition's
run folder is searched for the job, from the last stage back to the first. The first match gives the
outcome: exported below the cut, discarded (with stage and reason), not evaluated, rejected by the agent,
fetched with an error, capped by ``max_pages`` before its fetch, a candidate that never became a posting, an
employer that was queried without listing the job, an employer that the run saw (a search hit, a feed posting
or a proposal naming it) whose board was never queried, or an employer the run never saw.

A job is matched by the canonical identity of its pooled URLs and also by its company and title, because a run
often holds a job under another URL (a feed page instead of the employer's board). Companies match only as whole
names (accents, case and punctuation folded), never as substrings: "Wire" is not "Flywire". A company-and-title
match also needs a compatible location, as ``arm_pool`` aliases need the same one: the same place words in any
order, a missing location on either side, or a bare "Remote" against another remote location (the same remote
posting written more or less precisely). Another office's posting of the same role is not the missed job. An
outcome found only through company and title ends in ``:by_title``.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from typing import Any

from arm_inputs import ComparisonError
from replay_run import ReplayError, read_run_files

from ultron.core.job_identity import canonical_job_identity
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.storage.runs import jsonl_lines

TRACE_FILES = ("candidates.jsonl", "not_evaluated.jsonl", "fetch_errors.jsonl", "fetch_capped.jsonl",
               "seed_attempts.jsonl", "board_report.jsonl", "agent_web.jsonl", "agent_proposals.jsonl",
               "seed_proposals_from_feeds.jsonl", "seed_proposals_from_search.jsonl")
# Files whose rows name an employer the run saw without querying its board.
SEEN_FILES = ("candidates.jsonl", "agent_web.jsonl", "agent_proposals.jsonl", "seed_proposals_from_feeds.jsonl",
              "seed_proposals_from_search.jsonl")
BY_TITLE = ":by_title"
_NON_WORD = re.compile(r"[\W_]+")
# Words of a location that say only that it is remote, without a place.
_REMOTE_ONLY_WORDS = frozenset({"remote", "fully", "anywhere", "worldwide", "global", "work", "from", "home", "100"})


def _identity(url: str) -> str:
    return canonical_job_identity(url or "").identity_key


def company_key(text: Any) -> str:
    """A whole company name with accents, case and punctuation folded (``""`` when empty)."""
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch)).casefold()
    return " ".join(_NON_WORD.sub(" ", folded).split())


def job_key(company: Any, title: Any) -> str:
    """The company-and-title key of a job (``""`` when either part is missing)."""
    name, role = company_key(company), normalize_title_for_dedup(str(title or ""))
    return f"{name}|{role}" if name and role else ""


def location_words(location: Any) -> frozenset[str]:
    """The folded words of a location, order-free ("Remote - Spain" and "Spain (Remote)" are the same)."""
    return frozenset(company_key(location).split())


def locations_compatible(first: Any, second: Any) -> bool:
    """Whether two locations can belong to one posting: the same words, one missing, or a bare remote location
    against another remote location."""
    a, b = location_words(first), location_words(second)
    if not a or not b or a == b:
        return True
    return "remote" in a and "remote" in b and (a <= _REMOTE_ONLY_WORDS or b <= _REMOTE_ONLY_WORDS)


def _jsonl(text: str | None) -> list[dict[str, Any]]:
    rows = []
    for line in jsonl_lines(text or ""):
        if line.strip():
            row = json.loads(line)
            if isinstance(row, dict):
                rows.append(row)
    return rows


def _nested(row: dict[str, Any], name: str) -> dict[str, Any]:
    value = row.get(name)
    return value if isinstance(value, dict) else {}


def _url_of(row: dict[str, Any]) -> str:
    job, candidate = _nested(row, "job"), _nested(row, "candidate")
    return str(row.get("apply_url") or job.get("apply_url") or row.get("normalized_url") or row.get("url")
               or candidate.get("normalized_url") or "")


def _company_of(row: dict[str, Any]) -> str:
    job, candidate = _nested(row, "job"), _nested(row, "candidate")
    return str(row.get("company") or job.get("company") or row.get("ats_company") or candidate.get("ats_company")
               or row.get("company_hint") or "")


def _title_of(row: dict[str, Any]) -> str:
    job, candidate = _nested(row, "job"), _nested(row, "candidate")
    return str(row.get("title") or job.get("title") or row.get("ats_title") or row.get("hit_title")
               or candidate.get("ats_title") or "")


def _location_of(row: dict[str, Any]) -> str:
    job, candidate = _nested(row, "job"), _nested(row, "candidate")
    return str(row.get("location") or job.get("location") or row.get("ats_location") or candidate.get("ats_location")
               or "")


def _row_keys(row: dict[str, Any]) -> set[str]:
    keys = set()
    if row.get("identity_key"):
        keys.add(str(row["identity_key"]))
    if url := _url_of(row):
        keys.add(_identity(url))
    return keys


def _keys(rows: list[dict[str, Any]]) -> set[str]:
    return {key for row in rows for key in _row_keys(row)}


class RunView:
    """The parts of one run folder the trace needs, indexed by canonical identity."""

    def __init__(self, texts: dict[str, str | None]) -> None:
        rows = {name: _jsonl(texts.get(name)) for name in (*TRACE_FILES, "discarded.jsonl", "finalize_discards.jsonl",
                                                           "ambiguous.jsonl", "kept.jsonl", "evaluations.jsonl",
                                                           "postings.jsonl")}
        results = json.loads(texts.get("results.json") or "{}")
        exported_rows = results.get("rows") or []
        self.exported = {_identity(str(r.get("apply_url") or "")): rank
                         for rank, r in enumerate(exported_rows, start=1)}
        self.discards: dict[str, str] = {}
        for name in ("discarded.jsonl", "finalize_discards.jsonl"):
            for row in rows[name]:
                label = f"discarded:{row.get('stage') or 'unknown'}:{row.get('reason') or 'unknown'}"
                for key in _row_keys(row):
                    self.discards[key] = label
        self.not_evaluated = _keys(rows["not_evaluated.jsonl"])
        self.queued = _keys(rows["ambiguous.jsonl"] + rows["kept.jsonl"])
        self.rejected = {str(r.get("identity_key")) for r in rows["evaluations.jsonl"]
                         if not (r.get("evaluation") or {}).get("keep")}
        self.fetch_failed = _keys(rows["fetch_errors.jsonl"])
        self.fetch_capped = _keys(rows["fetch_capped.jsonl"])
        self.postings = _keys(rows["postings.jsonl"])
        candidates = rows["candidates.jsonl"]
        self.candidates = _keys(candidates)
        # Locations and identities of each company-and-title key, from every row that names both.
        self.by_job: dict[str, list[tuple[str, set[str]]]] = {}
        named = (*exported_rows, *candidates, *rows["postings.jsonl"], *rows["ambiguous.jsonl"],
                 *rows["discarded.jsonl"], *rows["finalize_discards.jsonl"])
        for row in named:
            if key := job_key(_company_of(row), _title_of(row)):
                self.by_job.setdefault(key, []).append((_location_of(row), _row_keys(row)))
        # Employers whose board ``discover ats`` actually queried: the board report, else the ATS candidates.
        boards = rows["board_report.jsonl"]
        queried = boards or [c for c in candidates if c.get("source_type") == "ats_api"]
        self.companies = {company_key(_company_of(row)) for row in queried if not row.get("skipped")} - {""}
        self.seen = {company_key(_company_of(row)) for name in SEEN_FILES for row in rows[name]} - {""}

    def title_keys(self, company: str, title: str, locations: tuple[str, ...] = ("",)) -> set[str]:
        """Identities this run holds for a job with ``company`` and ``title`` (any URL) at a location compatible
        with one of ``locations`` (the pooled variants' locations)."""
        return {identity for location, identities in self.by_job.get(job_key(company, title), ())
                if any(locations_compatible(location, wanted) for wanted in locations) for identity in identities}

    def _stage(self, keys: set[str], top_n: int) -> str | None:
        if any(key in self.exported for key in keys):
            return "exported_below_top_n" if min(self.exported[k] for k in keys if k in self.exported) > top_n \
                else "exported"
        for key in sorted(keys):
            if key in self.discards:
                return self.discards[key]
        checks = (
            (self.not_evaluated, "not_evaluated"), (self.rejected, "evaluated_rejected"),
            (self.queued, "not_evaluated"), (self.postings, "posting_not_queued"),
            (self.fetch_failed, "fetch_failed"), (self.fetch_capped, "fetch_capped"),
            (self.candidates, "candidate_not_fetched"),
        )
        for found, label in checks:
            if keys & found:
                return label
        return None

    def outcome(self, keys: set[str], company: str, top_n: int, title: str = "",
                locations: tuple[str, ...] = ("",)) -> str:
        """The furthest stage the job reached in this run, by URL identity first, then by company, title and a
        compatible location (``locations`` are the pooled variants' locations)."""
        if (stage := self._stage(keys, top_n)) is not None:
            return stage
        if title and (stage := self._stage(self.title_keys(company, title, locations) - keys, top_n)) is not None:
            return stage + BY_TITLE
        name = company_key(company)
        if name in self.companies:
            return "employer_queried_job_missing"
        return "employer_seen_board_not_queried" if name in self.seen else "employer_never_queried"


def load_run_view(run_id: str, ultron_home: str | None, *, require_postings: bool = True) -> RunView:
    """The trace view of ``run_id`` under ``ultron_home`` (the home the run was ingested from)."""
    try:
        return RunView(read_run_files(run_id, extra=TRACE_FILES, ultron_home=ultron_home,
                                      require_postings=require_postings))
    except (ReplayError, ValueError) as exc:
        raise ComparisonError(f"run {run_id} cannot be traced: {exc}") from exc


def trace_arm(
    state: dict[str, Any], arm: str, pooled: dict[str, Any], labels: dict[str, dict[str, Any]],
    views: dict[str, RunView],
) -> dict[str, Any]:
    """Outcomes of every relevant pooled job ``arm`` missed, per repetition of ``arm``.

    ``views`` maps the arm's repetitions to their run views; the arm's top-N rows come from ``pooled``.
    """
    top_n = state["top_n"]
    exported = {job for (key, _rep, _i), job in pooled["rows"].items() if key == arm}
    relevant = {job for job, label in labels.items() if label.get("relevant") is True and job in pooled["jobs"]}
    totals: Counter[str] = Counter()
    jobs = []
    for job in sorted(relevant - exported):
        info = pooled["jobs"][job]
        keys = {_identity(v["apply_url"]) for v in info["variants"]}
        locations = tuple(dict.fromkeys(str(v.get("location") or "") for v in info["variants"])) or ("",)
        outcomes = {rep: view.outcome(keys, info["company"], top_n, info.get("title", ""), locations)
                    for rep, view in sorted(views.items())}
        totals.update(outcomes.values())
        jobs.append({"id": job, "company": info["company"], "title": info["title"], "outcomes": outcomes})
    return {"arm": arm, "relevant_missed": len(jobs), "outcome_counts": dict(totals.most_common()), "jobs": jobs}
