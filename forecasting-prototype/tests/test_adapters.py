"""AEG telemetry adapter tests — synthetic fixtures, deterministic.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Run: python3 -m unittest discover -s tests -v   (from prototype root)

Covers: capability gating (read-only), unknown-not-zero invariants,
per-source parsing (Codex JSONL, Claude Code JSONL, Hermes state.db),
determinism, and honest error reporting for missing sources.
"""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from aegforecast.adapters import (
    ClaudeJsonlAdapter, CodexJsonlAdapter, HermesStateAdapter,
)
from aegforecast import advise, shared_pool_remaining, window_remaining, Advise


NOW = 1_000_000.0


def write_jsonl(root: Path, relpath: str, records: list[dict]) -> str:
    path = root / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n")
    return str(path)


class TestCodexAdapter(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        records = [
            {"timestamp": "2026-12-18T17:05:00Z", "type": "session_meta",
             "payload": {"session_id": "s1", "model_provider": "openai"}},
            {"timestamp": "2026-12-18T17:05:01Z", "type": "token_usage_record",
             "payload": {"thread_id": "t1", "model": "gpt-6.2-sol",
                         "usage": {"input_tokens": 18156, "cached_input_tokens": 13780,
                                   "cache_write_input_tokens": 0, "output_tokens": 145,
                                   "reasoning_output_tokens": 0, "total_tokens": 18301}}},
            {"timestamp": "2026-12-18T17:05:02Z", "type": "event_msg",
             "payload": {"type": "token_count",
                         "info": {"total_token_usage": {"total_tokens": 18301},
                                  "model_context_window": 258400},
                         "rate_limits": {"limit_id": "codex",
                                         "primary": {"used_percent": 82.0,
                                                     "window_minutes": 300,
                                                     "resets_at": 1797482940}}}},
            {"not_json": True},  # malformed line must be skipped, not crash
        ]
        write_jsonl(Path(self.tmp), "2026/12/18/rollout-s1.jsonl", records)
        self.adapter = CodexJsonlAdapter(self.tmp)
        self.result = self.adapter.collect(NOW)

    def test_capability_declaration_is_read_only(self):
        caps = self.adapter.capabilities
        self.assertTrue(caps.supports("observation:tokens.input"))
        self.assertTrue(caps.supports("observation:quota.used_percent"))
        self.assertFalse(caps.supports("control:serialize"))
        self.assertFalse(caps.supports("control:kill_session"))
        self.assertEqual(caps.control_actions, frozenset())

    def test_usage_observations_parsed(self):
        fields = {o.field: o.value for o in self.result.observations
                  if o.source == "codex-jsonl:gpt-6.2-sol"}
        self.assertEqual(fields["tokens.input"], 18156.0)
        self.assertEqual(fields["tokens.cache_read"], 13780.0)
        self.assertEqual(fields["tokens.output"], 145.0)
        self.assertEqual(fields["tokens.total"], 18301.0)

    def test_rate_limit_window_parsed(self):
        self.assertEqual(len(self.result.windows), 1)
        w = self.result.windows[0]
        self.assertEqual(w.window_id, "codex-codex")
        self.assertEqual(w.provider, "codex")
        self.assertEqual(w.kind, "5h")  # 300-minute window
        self.assertEqual(w.limit, 100.0)
        self.assertEqual(w.used, 82.0)
        self.assertEqual(w.reset_at, 1797482940.0)

    def test_no_errors_and_deterministic(self):
        self.assertTrue(self.result.errors_or_empty())
        again = CodexJsonlAdapter(self.tmp).collect(NOW)
        self.assertEqual(self.result.observations, again.observations)
        self.assertEqual(self.result.windows, again.windows)

    def test_missing_source_reports_error_not_zeros(self):
        empty = CodexJsonlAdapter(tempfile.mkdtemp()).collect(NOW)
        self.assertEqual(len(empty.observations), 0)
        self.assertFalse(empty.errors_or_empty())


class TestClaudeAdapter(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        records = [
            {"type": "assistant", "timestamp": "2026-12-18T17:05:00Z",
             "message": {"role": "assistant",
                         "usage": {"input_tokens": 2,
                                   "cache_creation_input_tokens": 547139,
                                   "cache_read_input_tokens": 0,
                                   "output_tokens": 424,
                                   "output_tokens_details": {"thinking_tokens": 212}}}},
            {"type": "assistant",
             "message": {"role": "assistant",  # no timestamp -> falls back to collected_at
                         "usage": {"input_tokens": 10, "output_tokens": 5}}},
            {"quotaLimits": {"status": "rejected", "resetsAt": 1796446800,
                             "rateLimitType": "five_hour"}},
            {"apiErrorParams": {"rate_limit_info": {
                "status": "rejected", "resetsAt": 1796446800,
                "rateLimitType": "seven_day", "overageStatus": "rejected",
                "overageDisabledReason": "out_of_credits", "isUsingOverage": False}}},
        ]
        write_jsonl(Path(self.tmp), "proj/session-abc.jsonl", records)
        self.adapter = ClaudeJsonlAdapter(self.tmp)
        self.result = self.adapter.collect(NOW)

    def test_usage_observations(self):
        fields = {}
        for o in self.result.observations:
            fields.setdefault(o.field, []).append(o.value)
        self.assertIn(424.0, fields["tokens.output"])
        self.assertIn(212.0, fields["tokens.reasoning"])
        self.assertIn(547139.0, fields["tokens.cache_write"])

    def test_quota_window_capacity_unknown_not_zero(self):
        windows = [w for w in self.result.windows if w.provider == "claude"]
        self.assertTrue(windows)
        for w in windows:
            self.assertIsNone(w.limit)
            self.assertIsNone(w.used)
            self.assertIsNone(window_remaining(w, NOW))  # UNKNOWN, not 0
        kinds = {w.kind for w in windows}
        self.assertEqual(kinds, {"5h", "7d"})

    def test_advisory_reports_unknown_capacity_without_fabricating(self):
        recs = advise(self.result.windows, [], {}, NOW, reserve=100.0)
        self.assertEqual([r.action for r in recs], [Advise.ALERT_EXHAUSTION])
        self.assertIn("unknown capacity", recs[0].reason)

    def test_shared_pool_excludes_unknown_members(self):
        known = type(self.result.windows[0])(  # reuse dataclass type
            window_id="known", provider="claude", kind="5h",
            limit=100.0, used=40.0, pool="claude:5h")
        unknown = self.result.windows[0]
        self.assertEqual(shared_pool_remaining([known, unknown], "claude:5h", NOW), 60.0)
        self.assertIsNone(shared_pool_remaining([unknown], "claude:5h", NOW))


class TestHermesAdapter(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp, "state.db")
        db = sqlite3.connect(self.db_path)
        db.execute("create table session_model_usage (session_id text, model text,"
                   " billing_provider text, api_call_count integer, input_tokens integer,"
                   " output_tokens integer, cache_read_tokens integer,"
                   " cache_write_tokens integer, reasoning_tokens integer)")
        db.execute("create table messages (rowid integer primary key, session_id text,"
                   " role text, token_count)")
        db.executemany("insert into session_model_usage values (?,?,?,?,?,?,?,?,?)", [
            ("sess-1", "Qwen4-35B-A3B", "custom", 2, 9825, 354, 9975, 0, 0),
            ("sess-1", "gemma4", "custom", 1, 28, 11, 254, 0, 0),  # aux model row
        ])
        db.executemany("insert into messages values (?,?,?,?)", [
            (1, "sess-1", "assistant", 500),
            (2, "sess-1", "assistant", 300),
            (3, "sess-1", "user", None),      # missing -> skipped, not zero
            (4, "sess-2", "assistant", '{"tokens": 100}'),  # non-scalar JSON -> skipped
        ])
        db.commit()
        db.close()
        self.adapter = HermesStateAdapter(self.db_path)
        self.result = self.adapter.collect(NOW)

    def test_per_model_usage_observations(self):
        by_model = {}
        for o in self.result.observations:
            if o.field == "tokens.input":
                by_model[o.source] = o.value
        self.assertEqual(by_model["hermes-state:Qwen4-35B-A3B"], 9825.0)
        self.assertEqual(by_model["hermes-state:gemma4"], 28.0)  # aux attribution

    def test_message_totals_aggregate_and_skip_missing(self):
        totals = {o.source: o.value for o in self.result.observations
                  if o.field == "tokens.total"}
        self.assertEqual(totals["hermes-state:assistant"], 800.0)  # 500+300
        self.assertNotIn("hermes-state:user", totals)  # None skipped, not zero

    def test_read_only_enforcement(self):
        uri = f"file:{self.db_path}?mode=ro"
        with self.assertRaises(sqlite3.OperationalError):
            ro = sqlite3.connect(uri, uri=True)
            ro.execute("insert into messages values (99,'x','assistant',1)")

    def test_deterministic(self):
        again = HermesStateAdapter(self.db_path).collect(NOW)
        self.assertEqual(self.result.observations, again.observations)


if __name__ == "__main__":
    unittest.main()