import json

from ultron.infra import home
from ultron.toolkit import posting_cache
from ultron.toolkit.inspect import CACHE_DIR, CACHE_FILE, cache_postings, cached_postings


def _cache_path(slug):
    return home.ultron_home() / CACHE_DIR / slug / CACHE_FILE


def test_a_torn_or_foreign_line_does_not_break_the_cache():
    cache_postings("demo", [{"identity_key": "a", "status": "open", "title": "A"}])
    with _cache_path("demo").open("a", encoding="utf-8") as handle:
        handle.write('[1]\n{"no_identity": true}\n{"identity_key": "b", "title": "unterminated')
    cache_postings("demo", [{"identity_key": "c", "status": "open", "title": "C"}])
    assert set(cached_postings("demo")) == {"a", "c"}


def test_missing_cache_reads_as_empty():
    assert cached_postings("nobody") == {}


def test_cache_compacts_to_one_row_per_posting_keeping_the_newest(monkeypatch):
    monkeypatch.setattr(posting_cache, "COMPACT_BYTES", 2_000)
    body = "x" * 100
    for round_ in range(5):
        cache_postings("demo", [{"identity_key": f"id{n}", "status": "open", "body": body, "round": round_}
                                for n in range(8)])
    path = _cache_path("demo")
    assert path.stat().st_size <= 1_000
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert len({row["identity_key"] for row in rows}) == len(rows)
    assert "id7" in {row["identity_key"] for row in rows}
    assert all(row["round"] == 4 for row in cached_postings("demo").values())
