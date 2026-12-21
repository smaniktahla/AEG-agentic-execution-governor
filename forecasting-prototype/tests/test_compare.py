"""AEG forecast-vs-actual comparison tests — synthetic stores.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Covers the independent-review corrections:
- period scoping (exhaustion in a newer period never validates the old one)
- layered classification (observed vs assessment vs evidence)
- latest-per-forecast aggregation + transitions
"""

import os
import tempfile
import unittest

from aegforecast.collector.compare import (compare_forecasts, summary,
                                           persist_outcomes,
                                           STATUS_PENDING, STATUS_EVALUATED,
                                           STATUS_SUPERSEDED,
                                           OBSERVED_RESET, OBSERVED_EXHAUSTION,
                                           OBSERVED_NOTHING,
                                           ASSESS_CORRECT, ASSESS_INCORRECT,
                                           ASSESS_UNDECIDABLE,
                                           EVIDENCE_SUFFICIENT, EVIDENCE_INSUFFICIENT)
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

    # ---- period scoping ----------------------------------------------------

    def test_in_period_exhaustion_validates_prediction(self):
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600, reset_at=NOW - 1800)
        # same quota period (reset_at matches), used >= limit
        self._window_row("codex", "w1", 100.0, 100.0, NOW - 1800, NOW - 3000)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertEqual(r["observed"], OBSERVED_EXHAUSTION)
        self.assertEqual(r["assessment"], ASSESS_CORRECT)
        self.assertEqual(r["evidence"], EVIDENCE_SUFFICIENT)
        self.assertAlmostEqual(r["error_s"], 600.0)

    def test_exhaustion_in_newer_period_does_not_validate_old_forecast(self):
        # Forecast for the period ending at NOW-1800. A newer period
        # (reset_at NOW+16200) shows exhaustion — that evidence belongs to
        # the NEW period and must not score against this forecast.
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600, reset_at=NOW - 1800)
        self._window_row("codex", "w2", 100.0, 100.0, NOW + 16200, NOW - 600)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertNotEqual(r["observed"], OBSERVED_EXHAUSTION)
        self.assertEqual(r["observed"], OBSERVED_RESET)  # period ended
        self.assertEqual(r["assessment"], ASSESS_INCORRECT)
        self.assertEqual(r["evidence"], EVIDENCE_SUFFICIENT)
        # error measured against the rollover evidence time, not the new
        # period's exhaustion: (NOW-600) - (NOW-3600) = 3000
        self.assertAlmostEqual(r["error_s"], 3000.0)

    def test_reset_before_exhaustion_prediction_confirmed_by_rollover(self):
        self._forecast(NOW - 3600, "codex", "w1", tte=3600,
                       predicted_at=NOW - 1800, resets_before=True,
                       reset_at=NOW - 1800)
        self._window_row("codex", "w1", 100.0, 5.0, NOW + 16200, NOW - 1700)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertEqual(r["observed"], OBSERVED_RESET)
        self.assertEqual(r["assessment"], ASSESS_CORRECT)
        self.assertEqual(r["error_s"], 0.0)

    def test_unknown_reset_period_unscoped_never_validates(self):
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600, reset_at=None)
        # a later exhaustion row — but the forecast period is unscoped
        self._window_row("codex", "w1", 100.0, 100.0, None, NOW - 100)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertNotEqual(r["observed"], OBSERVED_EXHAUSTION)
        self.assertEqual(r["observed"], OBSERVED_NOTHING)
        self.assertEqual(r["evidence"], EVIDENCE_INSUFFICIENT)
        self.assertEqual(r["assessment"], ASSESS_UNDECIDABLE)
        self.assertEqual(r["status"], STATUS_SUPERSEDED)  # horizon passed

    def test_unknown_capacity_never_counts_as_exhaustion(self):
        self._forecast(NOW - 7200, "claude", "w2", tte=None,
                       predicted_at=None, reset_at=NOW + 3600)
        # UNKNOWN-capacity row (limit/used None) must not be exhaustion
        self._window_row("claude", "w2", None, None, NOW + 3600, NOW - 100)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertNotEqual(r["observed"], OBSERVED_EXHAUSTION)
        self.assertEqual(r["observed"], OBSERVED_NOTHING)

    # ---- status / layering -------------------------------------------------

    def test_pending_when_horizon_in_future(self):
        self._forecast(NOW - 100, "codex", "w1", tte=3600,
                       predicted_at=NOW + 3600, reset_at=NOW + 1800)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertEqual(r["status"], STATUS_PENDING)
        self.assertEqual(r["assessment"], ASSESS_UNDECIDABLE)
        self.assertEqual(r["evidence"], EVIDENCE_INSUFFICIENT)

    def test_horizon_passed_without_evidence_is_undecidable_not_confirmed(self):
        self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                       predicted_at=NOW - 3600, reset_at=NOW - 1800)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertEqual(r["status"], STATUS_EVALUATED)
        self.assertEqual(r["observed"], OBSERVED_NOTHING)
        self.assertEqual(r["assessment"], ASSESS_UNDECIDABLE)
        self.assertEqual(r["evidence"], EVIDENCE_INSUFFICIENT)
        self.assertTrue(any("absence of data is not confirmation" in n
                            for n in r["detail"]["notes"]))

    def test_no_prediction_nothing_to_grade(self):
        self._forecast(NOW - 100, "codex", "w1", reset_at=NOW + 1800)
        r = compare_forecasts(self.store, NOW)[0]
        self.assertEqual(r["assessment"], ASSESS_UNDECIDABLE)

    # ---- aggregation --------------------------------------------------------

    def test_latest_per_forecast_and_transitions(self):
        fid = self._forecast(NOW - 7200, "codex", "w1", tte=3600,
                             predicted_at=NOW - 3600, reset_at=NOW - 1800)
        # run 1: nothing yet
        results1 = compare_forecasts(self.store, NOW - 3600)
        persist_outcomes(self.store, results1, NOW - 3600)
        # run 2: period rolled over -> verdict changes
        self._window_row("codex", "w1", 100.0, 5.0, NOW + 16200, NOW - 1700)
        results2 = compare_forecasts(self.store, NOW)
        persist_outcomes(self.store, results2, NOW)

        latest = self.store.latest_forecast_outcomes()
        self.assertEqual(len(latest), 1)
        self.assertEqual(latest[0]["forecast_id"], fid)
        self.assertEqual(latest[0]["observed"], OBSERVED_RESET)  # final verdict only

        transitions = self.store.forecast_outcome_transitions()
        # initial state + the rollover delta; the unchanged run-1 verdict
        # contributes no extra transition beyond the initial record
        self.assertGreaterEqual(len(transitions), 2)

    def test_summary_counts_latest_verdicts_only(self):
        self._forecast(NOW - 7200, "codex", "w1", predicted_at=NOW - 3600,
                       reset_at=NOW - 1800)
        self._forecast(NOW - 100, "codex", "w3", predicted_at=NOW + 3600,
                       reset_at=NOW + 1800)
        self._window_row("codex", "w1", 100.0, 100.0, NOW - 1800, NOW - 3000)
        results = compare_forecasts(self.store, NOW)
        s = summary(results)
        self.assertEqual(s["total"], 2)
        self.assertEqual(s["counts"]["assessment"][ASSESS_CORRECT], 1)
        self.assertEqual(s["counts"]["status"][STATUS_PENDING], 1)
        self.assertEqual(s["graded"], 1)


if __name__ == "__main__":
    unittest.main()