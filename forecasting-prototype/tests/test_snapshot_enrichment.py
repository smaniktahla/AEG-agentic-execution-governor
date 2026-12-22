"""AEG Phase D enrichment tests — rate split, full tagging, schema v3.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Covers the 2026-12-21 enrichment package:
- current/historical consumption rates with spike re-baselining
- confidence/provenance tagging on rates, attribution, context
- cache/reasoning/api_calls in per-agent/per-model attribution
- schema_version recorded consistently (store semantics + snapshot)
- v2 backward compatibility (units_per_second / sample_count)
"""

import os
import tempfile
import unittest

from aegforecast.collector.snapshot import (CURRENT_RATE_WINDOW_S,
                                            HISTORICAL_RATE_WINDOW_S,
                                            SNAPSHOT_SCHEMA_VERSION,
                                            build_snapshot)
from aegforecast.collector.store import TelemetryStore
from aegforecast.types import Availability, Observation, QuotaWindow

NOW = 1_797_650_000.0  # realistic 2026-12-19 epoch


def make_store(tmp: str) -> TelemetryStore:
    return TelemetryStore(os.path.join(tmp, "telemetry.db"))


def insert(store: TelemetryStore, source: str, field: str,
           points: list[tuple[float, float]], confidence: float = 0.9) -> None:
    obs = [Observation(value=v, availability=Availability.MEASURED,
                       confidence=confidence, observed_at=t, source=source,
                       field=field, unit="tokens")
           for t, v in points]
    store.insert_observations(obs, NOW)


class TestRateSplit(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = make_store(self.tmp)

    def test_steady_series_current_matches_historical(self):
        # +100 tokens per 60s for 10 points: steady regime
        pts = [(NOW - 540 + i * 60, 100.0 * i) for i in range(10)]
        insert(self.store, "steady:mod1", "tokens.input", pts)
        snap = build_snapshot(self.store, NOW)
        r = snap["rates"]["steady:mod1"]
        expected = 100.0 / 60.0
        self.assertAlmostEqual(r["current"]["units_per_second"], expected, delta=1e-3)
        self.assertAlmostEqual(r["historical"]["units_per_second"], expected, delta=1e-3)
        self.assertFalse(r["current"]["spike_detected"])
        self.assertEqual(r["mode"], "live")

    def test_spike_rebaselines_current_not_historical(self):
        # 9 steady deltas of 100/60s, then a burst: last point adds 5100
        # tokens over the final 60s (5000 burst + 100 steady trend)
        pts = [(NOW - 540 + i * 60, 100.0 * i) for i in range(9)]
        pts.append((NOW, 9 * 100.0 + 5000.0))
        insert(self.store, "bursty:mod1", "tokens.input", pts)
        snap = build_snapshot(self.store, NOW)
        r = snap["rates"]["bursty:mod1"]
        # current re-baselines onto the burst regime...
        self.assertAlmostEqual(r["current"]["units_per_second"], 5100.0 / 60.0,
                               delta=1e-3)
        self.assertTrue(r["current"]["spike_detected"])
        # ...while the 24h first-to-last average stays robust to it
        span = pts[-1][0] - pts[0][0]
        expected_hist = (pts[-1][1] - pts[0][1]) / span
        self.assertAlmostEqual(r["historical"]["units_per_second"],
                               expected_hist, delta=1e-3)
        self.assertNotAlmostEqual(r["current"]["units_per_second"],
                                  r["historical"]["units_per_second"], delta=1.0)

    def test_rate_block_carves_full_tagging(self):
        pts = [(NOW - 120, 10.0), (NOW - 60, 20.0), (NOW, 40.0)]
        insert(self.store, "tagged:mod1", "tokens.input", pts, confidence=0.8)
        snap = build_snapshot(self.store, NOW)
        r = snap["rates"]["tagged:mod1"]
        for key in ("units_per_second", "sample_count", "historical", "current",
                    "confidence", "provenance", "first_observed_at",
                    "last_observed_at", "freshness_s", "mode"):
            self.assertIn(key, r)
        self.assertEqual(r["provenance"], "tagged:mod1")
        self.assertGreater(r["confidence"], 0.0)
        self.assertLessEqual(r["confidence"], 1.0)
        self.assertEqual(r["current"]["window_s"], CURRENT_RATE_WINDOW_S)
        self.assertEqual(r["historical"]["window_s"], HISTORICAL_RATE_WINDOW_S)

    def test_v2_compat_fields_present(self):
        # v2 consumers (dashboard) read units_per_second/sample_count at top level
        pts = [(NOW - 120, 10.0), (NOW - 60, 20.0), (NOW, 40.0)]
        insert(self.store, "compat:mod1", "tokens.input", pts)
        snap = build_snapshot(self.store, NOW)
        r = snap["rates"]["compat:mod1"]
        self.assertIn("units_per_second", r)
        self.assertIn("sample_count", r)
        self.assertEqual(r["sample_count"], 3)

    def test_single_point_rates_are_none_not_zero(self):
        insert(self.store, "lonely:mod1", "tokens.input", [(NOW, 42.0)])
        snap = build_snapshot(self.store, NOW)
        r = snap["rates"]["lonely:mod1"]
        self.assertIsNone(r["units_per_second"])
        self.assertIsNone(r["current"]["units_per_second"])
        self.assertEqual(r["mode"], "live")  # fresh, just no rate yet

    def test_provider_rate_is_median_across_sources(self):
        # two sources under one provider prefix; median wins
        insert(self.store, "prov:s1", "tokens.input",
               [(NOW - 120, 0.0), (NOW - 60, 10.0), (NOW, 20.0)])   # ~100/60
        insert(self.store, "prov:s2", "tokens.input",
               [(NOW - 120, 0.0), (NOW - 60, 600.0), (NOW, 1200.0)])  # ~1000/60
        from aegforecast.collector.snapshot import _robust_provider_rate
        info = _robust_provider_rate(self.store, "prov", NOW)
        self.assertAlmostEqual(info["rate"], 10.0, delta=1e-3)  # median of the two
        self.assertIsNotNone(info["source"])


class TestWindowRateBasis(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = make_store(self.tmp)
        self.store.insert_windows([
            QuotaWindow("w1", "codex", "5h", 10000.0, 2500.0, NOW + 3600.0, None,
                        observed_at=NOW - 60),
        ], NOW)
        insert(self.store, "codex-jsonl:gpt-x", "tokens.input",
               [(NOW - 300, 0.0), (NOW - 150, 50.0), (NOW, 100.0)])

    def test_window_reports_robust_rate_basis(self):
        snap = build_snapshot(self.store, NOW)
        w = snap["windows"][0]
        self.assertEqual(w["rate_basis"], "current_robust")
        self.assertEqual(w["rate_source"], "codex-jsonl:gpt-x")
        self.assertFalse(w["rate_spike_detected"])
        self.assertGreater(w["rate_confidence"], 0.0)
        # exhaustion projected from the robust current rate (~1/3 tok/s)
        expected_tte = 7500.0 / (50.0 / 150.0)
        self.assertAlmostEqual(w["time_to_exhaustion_s"], expected_tte, delta=1.0)


class TestAttributionRichness(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = make_store(self.tmp)
        pts = [(NOW - 120, 100.0), (NOW, 300.0)]
        for field, total_field in (("tokens.input", "tokens_in"),
                                    ("tokens.output", "tokens_out"),
                                    ("tokens.cache_read", "cache_read"),
                                    ("tokens.cache_write", "cache_write"),
                                    ("tokens.reasoning", "reasoning"),
                                    ("tokens.api_calls", "api_calls")):
            insert(self.store, "agentA:modelX", field,
                   [(t, v * (5 if field == "tokens.cache_read" else 1))
                    for t, v in pts])
        self.store.commit()

    def test_all_token_fields_attributed(self):
        snap = build_snapshot(self.store, NOW)
        stats = snap["attribution"]["agentA"]["modelX"]
        self.assertEqual(stats["tokens_in"], 400.0)
        self.assertEqual(stats["tokens_out"], 400.0)
        self.assertEqual(stats["cache_read"], 2000.0)
        self.assertEqual(stats["cache_write"], 400.0)
        self.assertEqual(stats["reasoning"], 400.0)
        self.assertEqual(stats["api_calls"], 400.0)  # same scale as inserted
        expected_total = 400 + 400 + 2000 + 400 + 400  # tokens_total excludes api_calls
        self.assertEqual(stats["tokens_total"], expected_total)
        self.assertEqual(stats["provenance"], "agentA:modelX")
        self.assertGreater(stats["confidence"], 0.0)
        self.assertEqual(stats["mode"], "live")


class TestContextAndSchemaVersion(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = make_store(self.tmp)
        insert(self.store, "hermes-agent-log:sess1", "context.current_tokens",
               [(NOW - 30, 50000.0)], confidence=0.9)
        self.store.commit()

    def test_context_values_carry_confidence_provenance(self):
        snap = build_snapshot(self.store, NOW)
        entry = snap["context"]["active"]["context.current_tokens"]["by_source"][
            "hermes-agent-log:sess1"]
        self.assertEqual(entry["value"], 50000.0)
        self.assertEqual(entry["provenance"], "hermes-agent-log:sess1")
        self.assertGreater(entry["confidence"], 0.0)

    def test_schema_version_consistent_between_snapshot_and_store(self):
        snap = build_snapshot(self.store, NOW)
        self.assertEqual(snap["schema_version"], SNAPSHOT_SCHEMA_VERSION)
        self.assertEqual(snap["schema_version"], 3)
        # record_semantics must persist the SAME version consumers see
        from aegforecast.collector.snapshot import SNAPSHOT_SCHEMA_VERSION as v
        self.store.record_semantics(3600.0, 900.0, schema_version=v)
        self.assertEqual(self.store.semantics()["schema_version"], v)
        self.assertEqual(self.store.get_state("semantics.schema_version"), "3")


if __name__ == "__main__":
    unittest.main()