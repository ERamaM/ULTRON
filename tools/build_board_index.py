"""Build ULTRON's compact board index from the public snapshot (``ultron.core.feeds.board_index``).

Usage: ``uv run python tools/build_board_index.py``. Writes ``board-index.parquet`` in the current folder. The daily
workflow ``board-index.yml`` publishes it; a build that lost most of its postings fails instead of replacing a good one.
"""

from __future__ import annotations

import sys
import tempfile

import duckdb

from ultron.core.feeds.board_index import build_sql
from ultron.core.feeds.open_index import SNAPSHOT_URL

TARGET = "board-index.parquet"
MIN_ROWS = 2_000_000


def build(source: str, target: str, *, min_rows: int = MIN_ROWS) -> int:
    """Write the compact index of ``source`` to ``target`` and return its number of postings."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as scratch, duckdb.connect(config={"temp_directory": scratch}) as conn:
        if source.startswith("https://"):
            conn.execute("INSTALL httpfs")
            conn.execute("LOAD httpfs")
            conn.execute("SET http_retries = 8")
        conn.execute(build_sql(source, target))
        [(rows,)] = conn.execute("SELECT count(*) FROM read_parquet(?)", [target]).fetchall()
    if rows < min_rows:
        raise ValueError(f"only {rows} postings: the snapshot looks incomplete")
    return rows


def main() -> int:
    """Build the index in the current folder."""
    print(f"{build(SNAPSHOT_URL, TARGET)} postings")
    return 0


if __name__ == "__main__":
    sys.exit(main())
