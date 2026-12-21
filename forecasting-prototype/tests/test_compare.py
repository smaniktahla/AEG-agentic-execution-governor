"""AEG forecast-vs-actual comparison tests — synthetic stores.

Author: Ralf (Hermes/Qwen4-35B-A3B)
"""

import os
import tempfile
import unittest

from aegforecast.collector.compare import (compare_forecasts, summary,
                                           persist_outcomes, RESET_CONFIRMED,
                                           EXHAUSTION_CONFIRMED, PENDING,
                                           NO_EVIDENCE, MISSED)
from aegforecast.collector.store import TelemetryStore

NOW = 1_797_650_000.0


class TestCompare(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = TelemetryStore(os.path.join(self.tmp, "t.db"))

    def tearDown(self):
        self.store.close()

    def _forecast(self, collected_at, provider, window_id, tte=None,
                   predicted_at=None, resets_before=None, util=None,
                   reset_at=None):
        self.store.db.execute(
            "insert into forecasts(collected_at, provider, window_id, kind,"
            " utilization, time_to_exhaustion_s, resets_before_exhaustion,"
            " mode, rate, predicted_exhaustion_at, reset_at)"
            " values(?,?,?,?,?,?,?,?,?,?,?)",
            (collected_at, provider, window_id, "5h", util, tte,
             resets_before, "live", 1.0, predicted_at, reset_at))
        return self.store.db.execute(
            "select max(id) from forecasts").fetchone()[0]

    def _window_row(self, provider, window_id, limit, used, reset_at, observed_at):
        self.store.db.execute(
            'insert into quota_windows(provider, window_id, kind, "limit",'
            ' used, reset_at, pool, observed_at, ingested_at)'
            " values(?,?,?,?,?,?,?,?,?)",
            (provider, window_id, "5h", limit, used, reset_at, None,
             observed_at, observed_at))

    def test_pending_when_horizon_in_future(self):
        self._forecast(NOW - 100, "codex", "w1", tte=3600,
                       predicted_at=NOW + 3600)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["outcome"], PENDING)

    def test_reset_confirmed_when_window_rolled_over(self):
        # forecast at T-3600 with reset_at=T-1800 (window period end);
        # a later observation stamps a NEWER reset_at => the window rolled.
        self._forecast(NOW - 3600, "codex", "w1", tte=3600,
                       predicted_at=NOW - 1800, resets_before=True,
                       reset_at=NOW - 1800)
        self._window_row("codex", "w1", 100.0, 5.0, NOW + 16200, NOW - 1700)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(results[0]["outcome"], RESET_CONFIRMED)
        self.assertEqual(results[0]["error_s"], 0.0)  # reset-before rule was right

    def test_reset_without_reset_before_flag_has_error(self):
        self._forecast(NOW - 3600, "codex", "w1", tte=3600,
                       predicted_at=NOW - 1800, resets_before=False,
                       reset_at=NOW - 1800)
        self._window_row("codex", "w1", 100.0, 5.0, NOW + 16200, NOW - 1700)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(results[0]["outcome"], RESET_CONFIRMED)
        # window reset 100s before the predicted exhaustion time
        self.assertAlmostEqual(results[0]["error_s"], 100.0)

    def test_exhaustion_confirmed_with_error(self):
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600)
        # actual exhaustion evidence at NOW-3000 (600s after prediction)
        self._window_row("codex", "w1", 100.0, 100.0, None, NOW - 3000)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(results[0]["outcome"], EXHAUSTION_CONFIRMED)
        self.assertAlmostEqual(results[0]["error_s"], 600.0)

    def test_missed_when_horizon_passed_no_data(self):
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(results[0]["outcome"], MISSED)

    def test_no_evidence_when_future_horizon_and_no_later_rows(self):
        self._forecast(NOW - 100, "codex", "w1", tte=None, predicted_at=None)
        results = compare_forecasts(self.store, NOW)
        self.assertEqual(results[0]["outcome"], NO_EVIDENCE)

    def test_unknown_capacity_never_counts_as_exhaustion(self):
        self._forecast(NOW - 7200, "claude", "w2", tte=None,
                       predicted_at=None)
        # UNKNOWN-capacity row (limit/used None) must not be exhaustion
        self._window_row("claude", "w2", None, None, NOW + 3600, NOW - 100)
        results = compare_forecasts(self.store, NOW)
        self.assertNotEqual(results[0]["outcome"], EXHAUSTION_CONFIRMED)

    def test_summary_and_persistence(self):
        self._forecast(NOW - 7200, "codex", "w1", predicted_at=NOW - 3600)
        self._window_row("codex", "w1", 100.0, 100.0, None, NOW - 3000)
        self._forecast(NOW - 10, "codex", "w3", predicted_at=NOW + 3600)
        results = compare_forecasts(self.store, NOW)
        s = summary(results)
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["evaluated"], 1)
        self.assertEqual(s["counts"].get(EXHAUSTION_CONFIRMED), 1)
        n = persist_outcomes(self.store, results, NOW)
        self.assertEqual(n, 2)
        # idempotent: same compared_at adds nothing
        n2 = persist_outcomes(self.store, results, NOW)
        self.assertEqual(n2, 0)


if __name__ == "__main__":
    unittest.main()