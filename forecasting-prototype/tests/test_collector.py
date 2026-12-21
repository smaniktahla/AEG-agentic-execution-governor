"""AEG collector tests — incremental ingestion, dedup, snapshot modes.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Run: python3 -m unittest discover -s tests -v   (from prototype root)
"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from aegforecast.collector import build_snapshot
from aegforecast.collector.run import run_once
from aegforecast.collector.store import TelemetryStore
from aegforecast.types import Availability, ContinuityOp, Observation, QuotaWindow


NOW = 1_797_650_000.0  # realistic 2026-12-19 epoch, after the fixture timestamps


def make_codex_file(path: Path, records: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")


def codex_records(n: int, base: int) -> list[dict]:
    """base offsets token values so appended batches never collide on the
    store's (source, field, observed_at, value, unit) unique key."""
    out = []
    for i in range(n):
        out.append({
            "timestamp": "2026-12-18T17:05:00Z",
            "type": "token_usage_record",
            "payload": {"thread_id": "t1", "model": "gpt-6.2-sol",
                        "usage": {"input_tokens": base + i, "output_tokens": base + 50 + i,
                                  "cached_input_tokens": 0, "cache_write_input_tokens": 0,
                                  "reasoning_output_tokens": 0,
                                  "total_tokens": 2 * base + 50 + 2 * i}},
        })
    return out


class TestIncrementalIngestion(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp) / "codex" / "2026" / "12" / "18"
        self.root.mkdir(parents=True)
        self.file = self.root / "rollout-a.jsonl"
        make_codex_file(self.file, codex_records(5, 100))
        self.config = {
            "store_path": os.path.join(self.tmp, "telemetry.db"),
            "snapshot_path": os.path.join(self.tmp, "snapshot.json"),
            "codex_sessions_root": str(Path(self.tmp) / "codex"),
            "continuity_ops": [
                {"kind": "checkpoint", "estimated_cost": 500},
                {"kind": "recovery", "estimated_cost": 800},
                {"kind": "communicate", "estimated_cost": 300},
                {"kind": "handoff", "estimated_cost": 1200},
            ],
        }

    def test_first_run_ingests_all_records(self):
        snap = run_once(self.config, NOW)
        store = TelemetryStore(self.config["store_path"])
        count = store.db.execute("select count(*) from observations").fetchone()[0]
        store.close()
        # 5 records x 6 fields, but zero-valued cache fields (all records
        # identical) dedupe to 1 row each: 5+5+5 distinct + 3 zeros = 18
        self.assertEqual(count, 18)
        self.assertTrue(any(k.startswith("codex") for k in snap["rates"]))

    def test_second_run_ingests_nothing_new(self):
        run_once(self.config, NOW)
        before = self._obs_count()
        snap = run_once(self.config, NOW)
        after = self._obs_count()
        self.assertEqual(before, after)  # cursor: no re-parse
        self.assertEqual(snap["errors"], "")

    def test_appended_records_ingested_incrementally(self):
        run_once(self.config, NOW)
        before = self._obs_count()
        make_codex_file(self.file, codex_records(5, 100) + codex_records(3, 300))
        run_once(self.config, NOW + 10)
        after = self._obs_count()
        # 3 new records x 3 distinct fields (input/output/total); zero-valued
        # cache fields dedupe against existing rows
        self.assertEqual(after - before, 9)

    def test_dedup_prevents_double_ingest(self):
        run_once(self.config, NOW)
        # force re-ingest of the same records by clearing cursors
        store = TelemetryStore(self.config["store_path"])
        store.db.execute("delete from file_cursors")
        store.commit()
        store.close()
        before = self._obs_count()
        run_once(self.config, NOW)
        after = self._obs_count()
        self.assertEqual(before, after)  # unique constraint absorbs duplicates

    def test_file_rotation_new_path_full_parse_old_cursor_harmless(self):
        run_once(self.config, NOW)
        before = self._obs_count()
        # simulate rotation: move the file aside, start a fresh file with the
        # same records (new path => full parse, old cursor orphaned but harmless)
        rotated = self.file.with_name("rollout-a.jsonl.1")
        self.file.rename(rotated)
        make_codex_file(self.file, codex_records(5, 100))
        run_once(self.config, NOW + 5)
        after = self._obs_count()
        # new path fully parsed; duplicates absorbed by dedup
        self.assertEqual(after, before)
        # a genuinely new record in the rotated-new file still ingests
        make_codex_file(self.file, codex_records(5, 100) + codex_records(2, 700))
        run_once(self.config, NOW + 10)
        self.assertGreater(self._obs_count(), after)

    def _obs_count(self) -> int:
        store = TelemetryStore(self.config["store_path"])
        n = store.db.execute("select count(*) from observations").fetchone()[0]
        store.close()
        return n


class TestSnapshotModes(unittest.TestCase):

    def test_live_historical_unknown_modes(self):
        self.tmp = tempfile.mkdtemp()
        store_path = os.path.join(self.tmp, "t.db")
        store = TelemetryStore(store_path)
        store.insert_observations([
            # fresh (live)
            Observation(source="codex-jsonl:m", field="tokens.input",
                        value=100.0, unit="tokens", observed_at=NOW - 60,
                        confidence=0.9, availability=Availability.MEASURED),
        ], NOW)
        store.insert_windows([QuotaWindow("w1", "codex", "5h", 100.0, 80.0,
                                          NOW + 3600, None)], ingested_at=NOW)
        store.commit()
        snap = build_snapshot(store, NOW,
                               continuity_ops=[ContinuityOp("checkpoint", 500)])
        store.close()
        win = snap["windows"][0]
        self.assertEqual(win["mode"], "live")
        self.assertAlmostEqual(win["utilization"], 0.8)
        self.assertEqual(win["reset_countdown_s"], 3600.0)
        self.assertEqual(snap["reserves"]["total"], 500 * 1.25)
        # unknown capacity window
        store2 = TelemetryStore(store_path)
        store2.insert_windows([QuotaWindow("w-unknown", "claude", "5h", None,
                                           None, NOW + 100, None)], ingested_at=NOW)
        store2.commit()
        snap2 = build_snapshot(store2, NOW)
        store2.close()
        unk = [w for w in snap2["windows"] if w["window_id"] == "w-unknown"][0]
        self.assertIsNone(unk["remaining"])  # UNKNOWN, not zero
        self.assertIsNone(unk["utilization"])

    def test_simulated_source_marked(self):
        self.tmp = tempfile.mkdtemp()
        store = TelemetryStore(os.path.join(self.tmp, "s.db"))
        store.insert_observations([], NOW)  # ensure table exists
        store.db.execute(
            "insert into observations(source, field, value, unit, observed_at,"
            " confidence, availability, ingested_at) values"
            " ('demo-fixture','tokens.input',42.0,'tokens',?,0.5,'measured',?)",
            (NOW - 100, NOW))
        store.commit()
        snap = build_snapshot(store, NOW, simulated_sources={"demo-fixture"})
        store.close()
        self.assertEqual(snap["rates"]["demo-fixture"]["mode"], "simulated")


if __name__ == "__main__":
    unittest.main()