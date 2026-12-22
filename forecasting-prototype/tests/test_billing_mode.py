"""AEG billing_mode schema tests — token_metered vs rolling_window.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Covers the owner schema requirement (2026-12-21): quota windows carry an
explicit billing_mode distinguishing API-key billing (token_metered, no
reset window) from subscription/Pro-plan billing (rolling_window, fixed
5h/7d clock reset). None = source undeclared (honest unknown, never guessed).

Adapter billing logic is exercised through the public per-record entry
point (process_record) so the tests don't depend on file discovery.
"""

import os
import tempfile
import unittest

from aegforecast.adapters import ClaudeJsonlAdapter, CodexJsonlAdapter
from aegforecast.adapters.base import AdapterResult
from aegforecast.collector.snapshot import build_snapshot
from aegforecast.collector.store import TelemetryStore
from aegforecast.types import BillingMode, QuotaWindow

NOW = 1_797_650_000.0  # realistic 2026-12-19 epoch


class TestBillingModeEnum(unittest.TestCase):

    def test_values(self):
        self.assertEqual(BillingMode.TOKEN_METERED.value, "token_metered")
        self.assertEqual(BillingMode.ROLLING_WINDOW.value, "rolling_window")

    def test_str_mixin_compares_to_plain_string(self):
        self.assertEqual(BillingMode.ROLLING_WINDOW, "rolling_window")
        self.assertIsInstance(BillingMode.TOKEN_METERED, str)


class TestQuotaWindowBillingMode(unittest.TestCase):

    def test_defaults_to_none(self):
        # undeclared billing model => honest UNKNOWN, never guessed
        w = QuotaWindow("w1", "codex", "5h")
        self.assertIsNone(w.billing_mode)

    def test_explicit_set(self):
        w = QuotaWindow("w1", "codex", "5h",
                        billing_mode=BillingMode.ROLLING_WINDOW)
        self.assertEqual(w.billing_mode, BillingMode.ROLLING_WINDOW)

    def test_legacy_positional_construction_unaffected(self):
        # 7-arg positional construction (snapshot.py / run.py) must still work
        w = QuotaWindow("w1", "codex", "5h", 100.0, 80.0, NOW + 60, "pool")
        self.assertIsNone(w.billing_mode)
        self.assertEqual(w.limit, 100.0)
        self.assertEqual(w.used, 80.0)


class TestStoreBillingMode(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = TelemetryStore(os.path.join(self.tmp, "telemetry.db"))

    def tearDown(self):
        self.store.close()

    def _rows(self):
        return self.store.latest_windows()

    def test_roundtrip_rolling_window(self):
        w = QuotaWindow("w1", "codex", "5h", 100.0, 80.0, NOW + 3600.0, None,
                        observed_at=NOW - 60,
                        billing_mode=BillingMode.ROLLING_WINDOW)
        self.store.insert_windows([w], NOW)
        self.store.commit()
        rows = self._rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["billing_mode"], "rolling_window")

    def test_roundtrip_token_metered(self):
        w = QuotaWindow("w2", "apikey", "5h", 100.0, 10.0, None,
                        billing_mode=BillingMode.TOKEN_METERED)
        self.store.insert_windows([w], NOW)
        self.store.commit()
        rows = self._rows()
        self.assertEqual(rows[0]["billing_mode"], "token_metered")

    def test_undeclared_billing_mode_stored_as_null(self):
        w = QuotaWindow("w3", "legacy", "5h", 100.0, 50.0, None)  # no billing_mode
        self.store.insert_windows([w], NOW)
        self.store.commit()
        rows = self._rows()
        self.assertIsNone(rows[0]["billing_mode"])

    def test_migration_idempotent_on_reopen(self):
        # insert a window, close, reopen the same file: the additive column
        # migration must not fail and prior data must persist
        w = QuotaWindow("w1", "codex", "5h",
                        billing_mode=BillingMode.ROLLING_WINDOW)
        self.store.insert_windows([w], NOW)
        self.store.commit()
        path = os.path.join(self.tmp, "telemetry.db")
        self.store.close()
        store2 = TelemetryStore(path)
        w2 = QuotaWindow("w2", "apikey", "5h",
                         billing_mode=BillingMode.TOKEN_METERED)
        store2.insert_windows([w2], NOW)
        store2.commit()
        modes = {r["window_id"]: r["billing_mode"] for r in store2.latest_windows()}
        self.assertEqual(modes["w1"], "rolling_window")  # survived reopen
        self.assertEqual(modes["w2"], "token_metered")
        store2.close()


class TestSnapshotBillingMode(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = TelemetryStore(os.path.join(self.tmp, "telemetry.db"))

    def test_snapshot_carries_billing_mode(self):
        self.store.insert_windows([
            QuotaWindow("w1", "codex", "5h", 100.0, 80.0, NOW + 3600.0, None,
                        observed_at=NOW - 60,
                        billing_mode=BillingMode.ROLLING_WINDOW),
            QuotaWindow("w2", "legacy", "5h", None, None, None),  # undeclared
        ], NOW)
        # a rate observation so build_snapshot has something to chew on
        self.store.insert_observations([], NOW)
        self.store.commit()
        snap = build_snapshot(self.store, NOW)
        by_id = {w["window_id"]: w for w in snap["windows"]}
        self.assertEqual(by_id["w1"]["billing_mode"], "rolling_window")
        self.assertIsNone(by_id["w2"]["billing_mode"])  # honest null, not zero


class TestAdaptersDeclareRollingWindow(unittest.TestCase):
    """Subscription quota windows (Codex rate_limits, Claude quotaLimits)
    are rolling_window by nature — API-key metering is the other mode and
    has no quota-window source yet."""

    def test_codex_rate_limit_window_is_rolling(self):
        result = AdapterResult(collected_at=NOW)
        adapter = CodexJsonlAdapter("unused-root")
        adapter.process_record(
            {"type": "event_msg",
             "payload": {"type": "token_count", "info": {},
                         "rate_limits": {"limit_id": "codex",
                                         "primary": {"used_percent": 40.0,
                                                     "window_minutes": 300,
                                                     "resets_at": 1797482940}}}},
            NOW, result)
        self.assertEqual(len(result.windows), 1)
        for w in result.windows:
            self.assertEqual(w.billing_mode, BillingMode.ROLLING_WINDOW)

    def test_codex_reset_only_window_is_rolling(self):
        # usage unknown but reset present => still a rolling subscription window
        result = AdapterResult(collected_at=NOW)
        adapter = CodexJsonlAdapter("unused-root")
        adapter.process_record(
            {"type": "event_msg",
             "payload": {"type": "token_count", "info": {},
                         "rate_limits": {"limit_id": "codex",
                                         "primary": {"window_minutes": 300,
                                                     "resets_at": 1797482940}}}},
            NOW, result)
        self.assertEqual(len(result.windows), 1)
        w = result.windows[0]
        self.assertIsNone(w.limit)  # honest UNKNOWN capacity, not zero
        self.assertEqual(w.billing_mode, BillingMode.ROLLING_WINDOW)

    def test_claude_quota_limit_window_is_rolling(self):
        result = AdapterResult(collected_at=NOW)
        adapter = ClaudeJsonlAdapter("unused-root")
        adapter.process_record(
            {"quotaLimits": {"status": "rejected", "resetsAt": 1796446800,
                             "rateLimitType": "five_hour"}},
            NOW, result)
        self.assertEqual(len(result.windows), 1)
        w = result.windows[0]
        self.assertIsNone(w.limit)  # usage not present in these records
        self.assertEqual(w.billing_mode, BillingMode.ROLLING_WINDOW)


if __name__ == "__main__":
    unittest.main()