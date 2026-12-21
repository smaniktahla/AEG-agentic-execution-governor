"""Normalized telemetry store — SQLite, read-optimized, deduplicated.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Dedup strategy: content-level uniqueness constraints (INSERT OR IGNORE) on
observations and quota windows, plus byte-offset file cursors so JSONL
sources are only ever parsed from where the last run stopped. No record is
ingested twice; no historical corpus is re-parsed.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from typing import Optional

from ..types import Availability, Observation, QuotaWindow

_SCHEMA = """
create table if not exists observations(
    id integer primary key autoincrement,
    source text not null,
    field text not null,
    value real not null,
    unit text not null default '',
    observed_at real not null,
    confidence real not null default 0,
    availability text not null default 'measured',
    ingested_at real not null,
    unique(source, field, observed_at, value, unit) on conflict ignore
);
create table if not exists quota_windows(
    id integer primary key autoincrement,
    provider text not null,
    window_id text not null,
    kind text not null default '',
    "limit" real,
    used real,
    reset_at real,
    pool text,
    observed_at real not null,
    ingested_at real not null,
    unique(window_id, observed_at) on conflict ignore
);
create table if not exists file_cursors(
    path text primary key,
    "offset" integer not null default 0,
    mtime real not null default 0
);
create table if not exists ingest_state(
    key text primary key,
    value text not null
);
create index if not exists idx_obs_source_field_time
    on observations(source, field, observed_at);
create index if not exists idx_windows_provider
    on quota_windows(provider, observed_at);
"""


@dataclass(frozen=True)
class FileCursor:
    offset: int
    mtime: float


class TelemetryStore:
    """Single-writer normalized store. Open read-write; sources stay read-only."""

    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
        self.db = sqlite3.connect(db_path)
        self.db.executescript(_SCHEMA)

    def close(self) -> None:
        self.db.close()

    # --- cursors -----------------------------------------------------------

    def get_file_cursor(self, path: str) -> Optional[FileCursor]:
        row = self.db.execute(
            "select \"offset\", mtime from file_cursors where path = ?", (path,)
        ).fetchone()
        return FileCursor(row[0], row[1]) if row else None

    def set_file_cursor(self, path: str, offset: int, mtime: float) -> None:
        self.db.execute(
            'insert into file_cursors(path, "offset", mtime) values(?,?,?)'
            " on conflict(path) do update set \"offset\"=excluded.\"offset\","
            " mtime=excluded.mtime",
            (path, offset, mtime),
        )

    def get_state(self, key: str, default: Optional[str] = None) -> Optional[str]:
        row = self.db.execute(
            "select value from ingest_state where key = ?", (key,)
        ).fetchone()
        return row[0] if row else default

    def set_state(self, key: str, value: str) -> None:
        self.db.execute(
            "insert into ingest_state(key, value) values(?,?)"
            " on conflict(key) do update set value=excluded.value",
            (key, value),
        )

    # --- ingestion ---------------------------------------------------------

    def insert_observations(self, observations: list[Observation],
                            ingested_at: float) -> int:
        rows = [(o.source, o.field, float(o.value), o.unit, float(o.observed_at),
                 float(o.confidence), o.availability.value, ingested_at)
                for o in observations if o.value is not None]
        before = self._count("observations")
        self.db.executemany(
            "insert or ignore into observations(source, field, value, unit,"
            " observed_at, confidence, availability, ingested_at)"
            " values(?,?,?,?,?,?,?,?)", rows)
        return self._count("observations") - before

    def insert_windows(self, windows: list[QuotaWindow],
                       ingested_at: float = 0.0) -> int:
        rows = [(w.provider, w.window_id, w.kind, w.limit, w.used, w.reset_at,
                 w.pool, w.observed_at if hasattr(w, "observed_at") else ingested_at,
                 ingested_at) for w in windows]
        before = self._count("quota_windows")
        self.db.executemany(
            'insert or ignore into quota_windows(provider, window_id, kind,'
            ' "limit", used, reset_at, pool, observed_at, ingested_at)'
            " values(?,?,?,?,?,?,?,?,?)", rows)
        return self._count("quota_windows") - before

    def commit(self) -> None:
        self.db.commit()

    # --- queries -----------------------------------------------------------

    def _count(self, table: str) -> int:
        return self.db.execute(f"select count(*) from {table}").fetchone()[0]

    def latest_windows(self, provider: Optional[str] = None,
                       limit: int = 500) -> list[dict]:
        sql = ('select provider, window_id, kind, "limit", used, reset_at, pool,'
               ' max(observed_at) as latest from quota_windows')
        params: list = []
        where = ""
        if provider:
            where = " where provider = ?"
            params.append(provider)
        sql += where + " group by provider, window_id, kind order by latest desc limit ?"
        params.append(limit)
        rows = self.db.execute(sql, params).fetchall()
        keys = ["provider", "window_id", "kind", "limit", "used", "reset_at",
                "pool", "latest"]
        return [dict(zip(keys, r)) for r in rows]

    def observations_in_window(self, source: Optional[str], field: str,
                               start: float, end: float,
                               limit: int = 100_000) -> list[tuple[float, float]]:
        sql = "select observed_at, value from observations where field = ?"
        params: list = [field]
        if source:
            sql += " and source = ?"
            params.append(source)
        sql += " and observed_at >= ? and observed_at <= ? order by observed_at limit ?"
        params.extend([start, end, limit])
        return self.db.execute(sql, params).fetchall()

    def distinct_sources(self) -> list[str]:
        rows = self.db.execute(
            "select distinct source from observations order by source").fetchall()
        return [r[0] for r in rows]