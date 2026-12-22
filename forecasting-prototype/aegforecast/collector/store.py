"""Normalized telemetry store — SQLite, read-optimized, deduplicated.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Dedup strategy: content-level uniqueness constraints (INSERT OR IGNORE) on
observations and quota windows, plus byte-offset file cursors so JSONL
sources are only ever parsed from where the last run stopped. No record is
ingested twice; no historical corpus is re-parsed.
"""

from __future__ import annotations

import json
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
create table if not exists forecasts(
    id integer primary key autoincrement,
    collected_at real not null,
    provider text not null,
    window_id text not null,
    kind text not null,
    utilization real,
    time_to_exhaustion_s real,
    resets_before_exhaustion integer,
    mode text not null,
    rate real,
    predicted_exhaustion_at real,
    reset_at real,
    unique(collected_at, provider, window_id) on conflict ignore
);
create table if not exists forecast_outcomes(
    id integer primary key autoincrement,
    forecast_id integer not null,
    compared_at real not null,
    outcome text not null,
    status text not null default 'evaluated',
    observed text not null default 'nothing_observed',
    assessment text not null default 'undecidable',
    evidence text not null default 'insufficient',
    evidence_at real,
    evidence_detail text not null default '{}',
    error_s real,
    unique(forecast_id, compared_at) on conflict ignore
);
create table if not exists governor_decisions(
    id integer primary key autoincrement,
    collected_at real not null,
    action text not null,
    severity integer not null,
    reason text not null,
    details text not null default '{}',
    unique(collected_at, action, reason) on conflict ignore
);
create index if not exists idx_obs_source_field_time
    on observations(source, field, observed_at);
create index if not exists idx_windows_provider
    on quota_windows(provider, observed_at);
create index if not exists idx_forecasts_collected
    on forecasts(collected_at);
create index if not exists idx_windows_provider_window
    on quota_windows(provider, window_id, observed_at);
create index if not exists idx_outcomes_forecast_compared
    on forecast_outcomes(forecast_id, compared_at);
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
        self.db.row_factory = sqlite3.Row  # dict()-able rows; index access still works
        self.db.executescript(_SCHEMA)
        self._migrate()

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
                 w.pool,
                 getattr(w, "observed_at", None) or ingested_at,
                 ingested_at,
                 w.billing_mode.value if w.billing_mode is not None else None)
                for w in windows]
        before = self._count("quota_windows")
        self.db.executemany(
            'insert or ignore into quota_windows(provider, window_id, kind,'
            ' "limit", used, reset_at, pool, observed_at, ingested_at,'
            ' billing_mode)'
            " values(?,?,?,?,?,?,?,?,?,?)", rows)
        return self._count("quota_windows") - before

    def commit(self) -> None:
        self.db.commit()

    def _migrate(self) -> None:
        """Additive column migrations for existing stores (idempotent)."""
        cols = {c[1] for c in self.db.execute("pragma table_info(forecasts)").fetchall()}
        if "rate" not in cols:
            self.db.execute("alter table forecasts add column rate real")
        if "predicted_exhaustion_at" not in cols:
            self.db.execute(
                "alter table forecasts add column predicted_exhaustion_at real")
        if "reset_at" not in cols:
            self.db.execute("alter table forecasts add column reset_at real")
        ocols = {c[1] for c in
                 self.db.execute("pragma table_info(forecast_outcomes)").fetchall()}
        # Layered outcome classification (finding: separate observed outcomes
        # from predictive correctness and evidence sufficiency). Legacy rows
        # keep their `outcome` value; new columns default conservatively and
        # readers fall back to legacy mapping for pre-migration rows.
        if "status" not in ocols:
            self.db.execute(
                "alter table forecast_outcomes add column status text"
                " not null default 'evaluated'")
        if "observed" not in ocols:
            self.db.execute(
                "alter table forecast_outcomes add column observed text"
                " not null default 'nothing_observed'")
        if "assessment" not in ocols:
            self.db.execute(
                "alter table forecast_outcomes add column assessment text"
                " not null default 'undecidable'")
        if "evidence" not in ocols:
            self.db.execute(
                "alter table forecast_outcomes add column evidence text"
                " not null default 'insufficient'")
        wcols = {c[1] for c in
                 self.db.execute("pragma table_info(quota_windows)").fetchall()}
        # billing_mode: explicit billing model per window (owner schema req,
        # 2026-12-21): token_metered (API-key) vs rolling_window (subscription).
        # Legacy rows stay NULL = honest unknown; new windows carry it.
        if "billing_mode" not in wcols:
            self.db.execute(
                "alter table quota_windows add column billing_mode text")

    # --- queries -----------------------------------------------------------

    def _count(self, table: str) -> int:
        return self.db.execute(f"select count(*) from {table}").fetchone()[0]

    def latest_windows(self, provider: Optional[str] = None,
                       limit: int = 500) -> list[dict]:
        sql = ('select provider, window_id, kind, "limit", used, reset_at, pool,'
               ' max(observed_at) as latest, max(billing_mode) as billing_mode'
               ' from quota_windows')
        params: list = []
        where = ""
        if provider:
            where = " where provider = ?"
            params.append(provider)
        sql += where + " group by provider, window_id, kind order by latest desc limit ?"
        params.append(limit)
        rows = self.db.execute(sql, params).fetchall()
        keys = ["provider", "window_id", "kind", "limit", "used", "reset_at",
                "pool", "latest", "billing_mode"]
        return [dict(zip(keys, r)) for r in rows]

    def observations_in_window(self, source: Optional[str], field: str,
                               start: float, end: float,
                               limit: int = 100_000,
                               with_confidence: bool = False) -> list:
        """Observations as (observed_at, value[, confidence]) tuples, ascending.

        ``with_confidence`` is additive: default callers keep the historical
        (t, v) shape; rate tagging opts into the triple.
        """
        sql = "select observed_at, value"
        if with_confidence:
            sql += ", confidence"
        sql += " from observations where field = ?"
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

    # --- health ------------------------------------------------------------

    def record_health(self, now: float, ingested: dict[str, int],
                      errors: list[str]) -> None:
        """Update durable health state: last run, last success, lag sources."""
        self.set_state("last_run_at", str(now))
        if not errors:
            self.set_state("last_success_at", str(now))
        self.set_state("last_ingested_counts", json.dumps(ingested))
        self.set_state("last_error_count", str(len(errors)))
        self.set_state("last_errors", "; ".join(errors))

    def health(self) -> dict:
        def state(key: str) -> Optional[float]:
            raw = self.get_state(key)
            try:
                return float(raw) if raw is not None else None
            except ValueError:
                return None
        last_run = state("last_run_at")
        last_success = state("last_success_at")
        latest_obs = self.db.execute(
            "select max(observed_at) from observations").fetchone()[0]
        return {
            "last_run_at": last_run,
            "last_success_at": last_success,
            "latest_observation_at": latest_obs,
            "ingestion_lag_s": (latest_obs is not None and
                                max(0.0, (last_run or latest_obs) - latest_obs)),
            "error_count": int(self.get_state("last_error_count") or "0"),
            "last_errors": self.get_state("last_errors") or "",
        }

    # --- forecast + decision persistence ------------------------------------

    def insert_forecasts(self, forecasts: list[dict]) -> int:
        rows = [(f["collected_at"], f["provider"], f["window_id"], f["kind"],
                 f["utilization"], f["time_to_exhaustion_s"],
                 int(f["resets_before_exhaustion"]) if f["resets_before_exhaustion"]
                 is not None else None, f["mode"],
                 f.get("rate"), f.get("predicted_exhaustion_at"),
                 f.get("reset_at"))
                for f in forecasts]
        before = self._count("forecasts")
        self.db.executemany(
            "insert or ignore into forecasts(collected_at, provider, window_id,"
            " kind, utilization, time_to_exhaustion_s, resets_before_exhaustion,"
            " mode, rate, predicted_exhaustion_at, reset_at)"
            " values(?,?,?,?,?,?,?,?,?,?,?)",
            rows)
        return self._count("forecasts") - before

    def insert_decisions(self, decisions: list[dict]) -> int:
        rows = [(d["collected_at"], d["action"], int(d["severity"]),
                 d["reason"], json.dumps(d.get("details", {})))
                for d in decisions]
        before = self._count("governor_decisions")
        self.db.executemany(
            "insert or ignore into governor_decisions(collected_at, action,"
            " severity, reason, details) values(?,?,?,?,?)", rows)
        return self._count("governor_decisions") - before

    def latest_forecast_outcomes(self) -> list[dict]:
        """Latest verdict per unique forecast (window function, not Python).

        Historical verdicts accumulate in forecast_outcomes; consumers that
        need a current-state view must use THIS, not a group-by over all rows
        (which would double-count every re-comparison of the same forecast).
        """
        return [dict(r) for r in self.db.execute("""
            select o.forecast_id, o.compared_at, o.status, o.observed,
                   o.assessment, o.evidence, o.outcome, o.evidence_at,
                   o.error_s, f.provider, f.window_id, f.collected_at
              from forecast_outcomes o
              join forecasts f on f.id = o.forecast_id
             where o.id = (select max(o2.id) from forecast_outcomes o2
                            where o2.forecast_id = o.forecast_id)
             order by o.compared_at desc
            """).fetchall()]

    def forecast_outcome_transitions(self, limit: int = 50) -> list[dict]:
        """Verdict changes over time per forecast, oldest first.

        A transition is recorded when a forecast's latest verdict differs
        from its previous one. Rows keep their full history; this just
        surfaces the interesting deltas.
        """
        rows = self.db.execute("""
            select forecast_id, compared_at, status, observed, assessment,
                   evidence, outcome
              from forecast_outcomes order by forecast_id, compared_at
            """).fetchall()
        transitions: list[dict] = []
        last: dict[int, dict] = {}
        for r in rows:
            d = dict(r)
            prev = last.get(d["forecast_id"])
            if prev is None or any(
                    d[k] != prev[k] for k in ("status", "observed", "assessment",
                                              "evidence")):
                transitions.append(d)
            last[d["forecast_id"]] = d
        return transitions[-limit:]

    def semantics(self) -> dict:
        """Canonical telemetry semantics persisted by the collector.

        Consumers (dashboard, ralf-web) MUST read these rather than
        hard-code their own window thresholds, so live/historical/simulated
        boundaries stay consistent across all consumers.
        """
        out = {}
        for key, cast in (("live_window_s", float), ("observe_cadence_s", float),
                          ("schema_version", int)):
            raw = self.get_state(f"semantics.{key}")
            try:
                out[key] = cast(raw) if raw is not None else None
            except ValueError:
                out[key] = None
        return out

    def record_semantics(self, live_window_s: float, observe_cadence_s: float,
                         schema_version: int = 1) -> None:
        self.set_state("semantics.live_window_s", str(live_window_s))
        self.set_state("semantics.observe_cadence_s", str(observe_cadence_s))
        self.set_state("semantics.schema_version", str(schema_version))