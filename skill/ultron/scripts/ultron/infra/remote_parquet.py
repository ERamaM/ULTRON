"""Read selected columns and rows of a public Parquet file over HTTP, without downloading the whole file.

DuckDB asks only for the byte ranges a query needs. It is imported on first use, and its HTTP extension is kept under
``ULTRON_HOME`` so nothing is written to the user's own DuckDB folder.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Self

THREADS = 8


class RemoteParquetError(Exception):
    """The file could not be read: no DuckDB, no network, a changed schema or a spent time allowance."""


class RemoteParquet:
    """One read-only session on a Parquet file, bounded by ``timeout`` seconds in total."""

    def __init__(self, source: str, extension_dir: Path, *, timeout: float) -> None:
        self.source, self._extension_dir, self._timeout = source, extension_dir, timeout
        self._timed_out = False

    def __enter__(self) -> Self:
        try:
            import duckdb
        except ImportError as exc:
            raise RemoteParquetError("duckdb_missing") from exc
        self._errors = duckdb.Error
        if self._timeout <= 0:
            raise RemoteParquetError("timeout")
        self._extension_dir.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(config={"extension_directory": str(self._extension_dir), "threads": THREADS})
        self._timer = threading.Timer(self._timeout, self._interrupt)
        self._timer.daemon = True
        self._timer.start()
        try:
            if self.source.startswith("https://"):
                self._execute("INSTALL httpfs")
                self._execute("LOAD httpfs")
                self._execute("SET enable_http_metadata_cache = true")
        except RemoteParquetError:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._timer.cancel()
        self._conn.close()

    def _interrupt(self) -> None:
        self._timed_out = True
        self._conn.interrupt()

    def _execute(self, sql: str, params: list[Any] | None = None):
        if self._timed_out:
            raise RemoteParquetError("timeout")
        try:
            return self._conn.execute(sql, params or [])
        except self._errors as exc:
            raise RemoteParquetError("timeout" if self._timed_out else type(exc).__name__) from exc

    def rows(self, columns: tuple[str, ...], where: str, params: list[Any]) -> list[dict[str, Any]]:
        """The ``columns`` of the rows where ``where`` holds, plus ``row``: the position in the file.

        ``columns`` and ``where`` are fixed SQL written by the caller; every outside value goes in ``params``.
        """
        # ``where`` and the columns never carry outside text: values are bound as parameters.
        sql = (f"SELECT file_row_number AS row, {', '.join(columns)} "
               f"FROM read_parquet(?, file_row_number = true) WHERE {where}")
        cursor = self._execute(sql, [self.source, *params])
        names = [item[0] for item in cursor.description]
        try:
            return [dict(zip(names, values, strict=True)) for values in cursor.fetchall()]
        except self._errors as exc:
            raise RemoteParquetError("timeout" if self._timed_out else type(exc).__name__) from exc
