"""Miss trace for an ULTRON arm: what its runs did with each relevant job the arm did not export.

For every relevant job in the first-phase pool that the arm missed, each first-phase repetition's
run folder is searched for the job, from the last stage back to the first. The first match gives the
outcome: exported below the cut, discarded (with stage and reason), not evaluated, rejected by the agent,
fetched with an error, capped by ``max_pages`` before its fetch, a candidate that never became a posting,
an exact search result that was not submitted, a title in the queried board's sample with no matching
candidate title on that board, an employer that was queried without a matching job, a recorded attempt on
the same board without a listing report, an employer that the run saw without querying its board, or an
employer the run never saw.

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
from urllib.parse import urlsplit

from arm_arms import split_key
from arm_inputs import ComparisonError
from arm_pool_identity import row_identity
from replay_run import ReplayError, read_run_files

from ultron.core.ats.identity import seed_identity
from ultron.core.ats.registry import extract_seed_from_url, infer_vendor_from_host
from ultron.core.job_identity import canonical_job_identity
from ultron.core.ranker.final_rows import normalize_title_for_dedup
from ultron.storage.board_catalog import LISTINGS_FILE
from ultron.storage.runs import jsonl_lines

TRACE_FILES = ("candidates.jsonl", "not_evaluated.jsonl", "fetch_errors.jsonl", "fetch_capped.jsonl",
               "seed_attempts.jsonl", "board_report.jsonl", "agent_web.jsonl", "agent_proposals.jsonl",
               "seed_proposals_from_feeds.jsonl", "seed_proposals_from_search.jsonl", LISTINGS_FILE)
# Files whose rows name an employer the run saw without querying its board.
SEEN_FILES = ("candidates.jsonl", "agent_web.jsonl", "agent_proposals.jsonl", "seed_proposals_from_feeds.jsonl",
              "seed_proposals_from_search.jsonl")
_SEARCH_LOG = "agent_web_search_log.jsonl"
BY_TITLE = ":by_title"
_OTHER_GREENHOUSE_REGION = "exported_with_other_greenhouse_region"
_NON_WORD = re.compile(r"[\W_]+")
# Words of a location that say only that it is remote, without a place.
_REMOTE_ONLY_WORDS = frozenset({"remote", "fully", "anywhere", "worldwide", "global", "work", "from", "home", "100"})


def _identity(url: str) -> str:
    return canonical_job_identity(url or "").identity_key


def _greenhouse_region(url: str, key: str) -> str:
    if not key.startswith("greenhouse:"):
        return ""
    identity = row_identity({"apply_url": url, "title": ""})
    return identity.key if identity.legacy_key else ""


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


def _search_urls(text: str | None) -> set[str]:
    """Collect canonical URLs from optional search telemetry, retaining good lines after malformed records."""
    found: set[str] = set()
    for line in jsonl_lines(text or ""):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        urls = row.get("returned_allowed_urls") if isinstance(row, dict) else None
        if isinstance(urls, list):
            found.update(canonical_job_identity(url).canonical_url for url in urls if isinstance(url, str) and url)
    return found


def _board_key(url: str) -> str:
    """Derive a board from a known vendor's URL without inferring an owner from its company or custom domain."""
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return ""
    if not infer_vendor_from_host(host or ""):
        return ""
    seed = extract_seed_from_url(url, "")
    return ":".join(seed_identity(seed.ats, seed.board_identifier)) if seed else ""


def _board_titles(rows: list[dict[str, Any]], queried_boards: set[str]) -> dict[str, set[str]]:
    titles_by_board: dict[str, set[str]] = {}
    for row in rows:
        board, titles = row.get("seed_key"), row.get("titles")
        if isinstance(board, str) and board in queried_boards and isinstance(titles, list):
            titles_by_board.setdefault(board, set()).update(
                normalize_title_for_dedup(t) for t in titles if isinstance(t, str)
            )
    return titles_by_board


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
        key = _identity(url)
        keys.add(key)
        if region := _greenhouse_region(url, key):
            keys.add(region)
    return keys


def _keys(rows: list[dict[str, Any]]) -> set[str]:
    return {key for row in rows for key in _row_keys(row)}


def _candidate_board_key(row: dict[str, Any]) -> str:
    if row.get("source_type") == "ats_api":
        vendor, _, board = str(row.get("source_key") or "").partition(":")
        if vendor and board:
            return ":".join(seed_identity(vendor, board))
    return _board_key(_url_of(row))


def _index_candidate_titles(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    index: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if title := normalize_title_for_dedup(_title_of(row)):
            index.setdefault(title, []).append(row)
    return index


class RunView:
    """The parts of one run folder the trace needs, indexed by canonical identity."""

    def __init__(self, texts: dict[str, str | None]) -> None:
        rows = {name: _jsonl(texts.get(name)) for name in (*TRACE_FILES, "discarded.jsonl", "finalize_discards.jsonl",
                                                           "ambiguous.jsonl", "kept.jsonl", "evaluations.jsonl",
                                                           "postings.jsonl")}
        results = json.loads(texts.get("results.json") or "{}")
        exported_rows = results.get("rows") or []
        self.exported: dict[str, list[tuple[int, str]]] = {}
        for rank, row in enumerate(exported_rows, start=1):
            url = str(row.get("apply_url") or "")
            key = _identity(url)
            self.exported.setdefault(key, []).append((rank, _greenhouse_region(url, key)))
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
        self.boards = {str(r["seed_key"]) for r in boards if r.get("seed_key") and not r.get("skipped")}
        reported_boards = {str(r["seed_key"]) for r in boards if r.get("seed_key")}
        self.attempted_boards = {
            str(r["seed_key"]) for r in rows["seed_attempts.jsonl"] if r.get("seed_key") and not r.get("skipped")
        } - reported_boards
        self.listed_titles = _board_titles(rows[LISTINGS_FILE], self.boards)
        self.candidates_by_title = _index_candidate_titles(candidates) if self.listed_titles else {}
        submitted = {canonical_job_identity(url).canonical_url for r in rows["agent_web.jsonl"] if (url := _url_of(r))}
        self.not_submitted = _search_urls(texts.get(_SEARCH_LOG)) - submitted
        self.seen = {company_key(_company_of(row)) for name in SEEN_FILES for row in rows[name]} - {""}

    def title_keys(self, company: str, title: str, locations: tuple[str, ...] = ("",)) -> set[str]:
        """Identities this run holds for a job with ``company`` and ``title`` (any URL) at a location compatible
        with one of ``locations`` (the pooled variants' locations)."""
        return {identity for location, identities in self.by_job.get(job_key(company, title), ())
                if any(locations_compatible(location, wanted) for wanted in locations) for identity in identities}

    def _export_status(self, keys: set[str], top_n: int, regions: dict[str, set[str]]) -> str | None:
        ranks: list[int] = []
        different_region = False
        for key in keys:
            expected = regions.get(key)
            for rank, region in self.exported.get(key, ()):
                if expected and region and region not in expected:
                    different_region = True
                else:
                    ranks.append(rank)
        if ranks:
            return "exported_below_top_n" if min(ranks) > top_n else "exported"
        return _OTHER_GREENHOUSE_REGION if different_region else None

    def _stage(self, keys: set[str], top_n: int, regions: dict[str, set[str]] | None = None) -> str | None:
        if (export_status := self._export_status(keys, top_n, regions or {})) is not None:
            return export_status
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

    def _saw_board_title_without_candidate(self, title: str, boards: set[str]) -> bool:
        normalized = normalize_title_for_dedup(title)
        if not normalized:
            return False
        matching_boards = {board for board in boards if normalized in self.listed_titles.get(board, ())}
        if not matching_boards:
            return False
        return not any(
            _candidate_board_key(row) in matching_boards for row in self.candidates_by_title.get(normalized, ())
        )

    def outcome(self, keys: set[str], company: str, top_n: int, title: str = "",
                locations: tuple[str, ...] = ("",), *, urls: tuple[str, ...] = ()) -> str:
        """The furthest stage reached, checking pooled URLs for exact search and board evidence when needed."""
        regions: dict[str, set[str]] = {}
        for url in urls:
            key = _identity(url)
            if region := _greenhouse_region(url, key):
                regions.setdefault(key, set()).add(region)
        stage = self._stage(keys, top_n, regions)
        if stage == _OTHER_GREENHOUSE_REGION:
            scoped_keys = {region for variants in regions.values() for region in variants}
            if (exact_stage := self._stage(scoped_keys, top_n)) is not None:
                return exact_stage
        elif stage is not None:
            return stage
        elif title and (title_stage := self._stage(self.title_keys(company, title, locations) - keys, top_n)) is not None:
            return title_stage + BY_TITLE
        if self.not_submitted and any(canonical_job_identity(url).canonical_url in self.not_submitted for url in urls):
            return "search_result_not_ingested"
        if stage is not None:
            return stage
        boards = {_board_key(url) for url in urls} if self.boards or self.attempted_boards else set()
        if self._saw_board_title_without_candidate(title, boards):
            return "board_title_seen_not_candidate" + BY_TITLE
        if boards & self.boards:
            return "employer_queried_job_missing"
        if boards & self.attempted_boards:
            return "employer_board_attempted_without_listings"
        name = company_key(company)
        if name in self.companies:
            return "employer_queried_job_missing"
        return "employer_seen_board_not_queried" if name in self.seen else "employer_never_queried"


def load_run_view(run_id: str, ultron_home: str | None, *, require_postings: bool = True) -> RunView:
    """The trace view of ``run_id`` under ``ultron_home`` (the home the run was ingested from)."""
    try:
        return RunView(read_run_files(run_id, extra=(*TRACE_FILES, _SEARCH_LOG), ultron_home=ultron_home,
                                      require_postings=require_postings))
    except (ReplayError, ValueError) as exc:
        raise ComparisonError(f"run {run_id} cannot be traced: {exc}") from exc


def trace_arm(
    state: dict[str, Any], arm: str, pooled: dict[str, Any], labels: dict[str, dict[str, Any]],
    views: dict[str, RunView],
) -> dict[str, Any]:
    """Outcomes of relevant jobs in first-phase shortlists that ``arm`` missed.

    ``views`` maps the arm's first-phase repetitions to their run views.
    """
    top_n = state["top_n"]
    first_phase_jobs = {job for (key, _rep, _i), job in pooled["rows"].items() if split_key(key)[1] == 1}
    exported = {job for (key, _rep, _i), job in pooled["rows"].items() if key == arm}
    relevant = {job for job in first_phase_jobs if labels.get(job, {}).get("relevant") is True}
    totals: Counter[str] = Counter()
    jobs = []
    for job in sorted(relevant - exported):
        info = pooled["jobs"][job]
        urls = tuple(v["apply_url"] for v in info["variants"])
        keys = {_identity(url) for url in urls}
        locations = tuple(dict.fromkeys(str(v.get("location") or "") for v in info["variants"])) or ("",)
        outcomes = {rep: view.outcome(keys, info["company"], top_n, info.get("title", ""), locations, urls=urls)
                    for rep, view in sorted(views.items())}
        totals.update(outcomes.values())
        jobs.append({"id": job, "company": info["company"], "title": info["title"], "outcomes": outcomes})
    return {"arm": arm, "relevant_missed": len(jobs), "outcome_counts": dict(totals.most_common()), "jobs": jobs}
