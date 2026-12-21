"""Semantics persistence + store migration tests.

Author: Ralf (Hermes/Qwen4-35B-A3B)
"""

import os
import sqlite3
import tempfile
import unittest

from aegforecast.collector.store import TelemetryStore


class TestSemantics(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.path = os.path.join(self.tmp, "t.db")

    def test_record_and_read_semantics(self):
        store = TelemetryStore(self.path)
        try:
            store.record_semantics(3600.0, 900.0)
            sem = store.semantics()
            self.assertEqual(sem["live_window_s"], 3600.0)
            self.assertEqual(sem["observe_cadence_s"], 900.0)
        finally:
            store.close()

    def test_migration_adds_outcome_layers_to_legacy_store(self):
        # Build a store with the LEGACY forecast_outcomes shape (no layered
        # columns), then open it with TelemetryStore: _migrate must add the
        # new columns idempotently and preserve legacy rows.
        db = sqlite3.connect(self.path)
        db.executescript("""
            create table forecasts(
                id integer primary key autoincrement,
                collected_at real not null, provider text not null,
                window_id text not null, kind text not null,
                utilization real, time_to_exhaustion_s real,
                resets_before_exhaustion integer, mode text not null,
                unique(collected_at, provider, window_id) on conflict ignore);
            create table forecast_outcomes(
                id integer primary key autoincrement,
                forecast_id integer not null, compared_at real not null,
                outcome text not null, evidence_at real,
                evidence_detail text not null default '{}', error_s real,
                unique(forecast_id, compared_at) on conflict ignore);
        """)
        db.execute("insert into forecasts(collected_at, provider, window_id,"
                   " kind, mode) values(1, 'codex', 'w1', '5h', 'live')")
        db.execute("insert into forecast_outcomes(forecast_id, compared_at,"
                   " outcome) values(1, 1, 'no_evidence')")
        db.commit()
        db.close()

        store = TelemetryStore(self.path)
        try:
            cols = {c[1] for c in store.db.execute(
                "pragma table_info(forecast_outcomes)").fetchall()}
            for new in ("status", "observed", "assessment", "evidence"):
                self.assertIn(new, cols)
            # legacy row preserved with conservative defaults
            row = store.db.execute(
                "select outcome, status, observed, assessment, evidence"
                " from forecast_outcomes").fetchone()
            self.assertEqual(row[0], "no_evidence")
            self.assertEqual(row[1], "evaluated")
            self.assertEqual(row[3], "undecidable")
            self.assertEqual(row[4], "insufficient")
        finally:
            store.close()

    def test_latest_outcomes_and_transitions_empty_store(self):
        store = TelemetryStore(self.path)
        try:
            self.assertEqual(store.latest_forecast_outcomes(), [])
            self.assertEqual(store.forecast_outcome_transitions(), [])
        finally:
            store.close()


if __name__ == "__main__":
    unittest.main()