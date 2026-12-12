"""Freeze ATS candidates and replay production Quick discovery without network access."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
from datetime import UTC, date, datetime
from math import log2
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import httpx
import yaml

from ultron.core.ats.clients.base import AtsPosting
from ultron.core.discovery.url_filter import normalize_url
from ultron.core.job_identity import canonical_job_identity
from ultron.core.models import AtsBoardSeed
from ultron.core.ranker.lexical import LexicalRanker
from ultron.stages import http_factory
from ultron.stages.discover import clean_posting, seed_key
from ultron.stages.fetch import PostingFetch
from ultron.toolkit import gather, inspect, search

SLUG = "quick-replay"


def _encode(data: dict) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(data: dict) -> str:
    return hashlib.sha256(_encode(data).encode()).hexdigest()


def freeze(boards: list[dict], *, as_of: str | None = None) -> dict:
    """Freeze normalized postings by ATS ID or production posting identity, with source counts."""
    frozen = []
    counts = {}
    seen_boards = set()
    by_url = {}
    for board in boards:
        seed = AtsBoardSeed.model_validate(board["seed"])
        key = seed_key(seed)
        if key in seen_boards:
            raise ValueError(f"duplicate board: {key}")
        seen_boards.add(key)
        postings = {}
        for row in board["rows"]:
            posting = row["posting"]
            url = normalize_url(posting["apply_url"])
            parsed = urlsplit(url)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError(f"invalid posting URL in {key}")
            external_id = str(row.get("source_id") or "")
            identity = f"{key}:{external_id}" if external_id else canonical_job_identity(url).identity_key
            previous = by_url.setdefault(url, identity)
            if previous != identity:
                raise ValueError(f"distinct source IDs share one URL in {key}")
            postings.setdefault(identity, {"identity": identity, "posting": {**posting, "apply_url": url}})
        counts[key] = {"received": len(board["rows"]), "retained": len(postings)}
        frozen.append({"seed": seed.model_dump(mode="json"), "rows": list(postings.values())})
    day = date.fromisoformat(as_of) if as_of else datetime.now(UTC).date()
    snapshot = {"boards": frozen, "counts": counts, "as_of": day.isoformat()}
    return {**snapshot, "sha256": _digest(snapshot)}


def _no_network(_request: httpx.Request) -> httpx.Response:
    raise AssertionError("offline replay attempted a network request")


def _no_dns(_host: str, _port: int) -> list[str]:
    raise AssertionError("offline replay attempted DNS resolution")


def _missing_body(candidate, _client, _allowed_domains, **_options) -> PostingFetch:
    return PostingFetch(error={"url": candidate.normalized_url, "error": "inaccessible: body not in snapshot"},
                        sent=False)


def _run(profile: dict, snapshot: dict, *, limit: int, query: str, detail: bool) -> dict:
    seeds = []
    by_board = {}
    for board in snapshot["boards"]:
        seed = AtsBoardSeed.model_validate(board["seed"])
        seeds.append(seed)
        by_board[seed_key(seed)] = [clean_posting(AtsPosting(**row["posting"])) for row in board["rows"]]

    def list_board(seed: AtsBoardSeed, _client, _timeout: int, *, pagination=None) -> list[AtsPosting]:
        return by_board[seed_key(seed)]

    as_of = date.fromisoformat(snapshot["as_of"])
    with tempfile.TemporaryDirectory(prefix="ultron-quick-replay-") as work:
        profiles = Path(work) / "profiles"
        profiles.mkdir()
        (profiles / f"{SLUG}.yaml").write_text(yaml.safe_dump({"slug": SLUG, **profile}, allow_unicode=True), encoding="utf-8")
        with (
            patch.dict(os.environ, {"ULTRON_HOME": work, "ULTRON_SEARXNG_AUTO_START": "0"}),
            patch.object(search, "search_seeds", lambda _run: (seeds, 0, len(seeds))),
            patch.object(search, "SOURCES", []),
            patch.object(search, "local_feeds", list),
            patch.object(search, "list_board", list_board),
            patch.object(inspect, "list_board", list_board),
            patch.object(inspect, "fetch_posting", _missing_body),
            patch.object(gather, "LexicalRanker", lambda p, *, query: LexicalRanker(p, query=query, today=as_of)),
            patch.dict(http_factory.TEST_OVERRIDES,
                       {"transport": httpx.MockTransport(_no_network), "resolver": _no_dns}),
        ):
            return gather.gather_candidates(SLUG, query, web_provider="none", new_only=True, limit=limit, detail=detail)


def replay(profile: dict, snapshot: dict, labels: dict, *, limit: int = 60,
           query: str = "", detail: bool = False) -> dict:
    """Score ranked discovery against labels held outside the search path."""
    frozen = {key: snapshot[key] for key in ("boards", "counts", "as_of")}
    if _digest(frozen) != snapshot["sha256"]:
        raise ValueError("snapshot checksum mismatch")
    ids = {row["identity"] for board in snapshot["boards"] for row in board["rows"]}
    if not labels.keys() <= ids or any(not isinstance(mark, bool | type(None)) for mark in labels.values()):
        raise ValueError("labels must map frozen identities to true, false or null")
    gathered = _run(profile, snapshot, limit=limit, query=query, detail=detail)
    by_url = {row["posting"]["apply_url"]: row["identity"] for board in snapshot["boards"] for row in board["rows"]}
    ranked = [by_url[row["url"]] for row in gathered["dossiers"]]
    relevant = {identity for identity, mark in labels.items() if mark is True}
    top = ranked[:10]
    hits = relevant.intersection(top)
    dcg = sum(1 / log2(i + 2) for i, identity in enumerate(top) if identity in relevant)
    unjudged = sum(labels.get(identity) is None for identity in ids)
    # Unknown rows can all be relevant in the ideal ordering, even outside the returned batch.
    ideal = sum(1 / log2(i + 2) for i in range(min(10, len(relevant) + unjudged)))
    return {"snapshot_sha256": snapshot["sha256"], "ranked": ranked, "positive_labels": len(relevant),
            "relevant_returned": len(relevant.intersection(ranked)),
            "relevant_top10": len(hits), "precision_at_10_lower_bound": len(hits) / 10,
            "ndcg_at_10_lower_bound": dcg / ideal if ideal else None,
            "unjudged_returned": sum(labels.get(identity) is None for identity in ranked),
            "sources": gathered["sources"], "inspected": gathered["inspected"]}


def main() -> None:
    """Read one JSON document from stdin and emit a frozen snapshot or an offline score."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["freeze", "replay"])
    args = parser.parse_args()
    # Snapshots are UTF-8 JSON; the locale code page (cp1252 on a Windows pipe) would garble or crash on them.
    payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    if args.operation == "freeze":
        report = freeze(payload["boards"], as_of=payload.get("as_of"))
    else:
        report = replay(payload["profile"], payload["snapshot"], payload["labels"],
                        limit=payload.get("limit", 60), query=payload.get("query", ""), detail=payload.get("detail", False))
    sys.stdout.flush()
    sys.stdout.buffer.write((_encode(report) + "\n").encode("utf-8"))
    sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
