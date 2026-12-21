"""AEG context/compaction telemetry tests — synthetic agent.log lines.

Author: Ralf (Hermes/Qwen4-35B-A3B)
"""

import os
import tempfile
import unittest

from aegforecast.collector.context_telemetry import AgentLogContextScanner
from aegforecast.collector.store import TelemetryStore
from aegforecast.adapters.base import AdapterResult


NOW = 1_797_650_000.0  # 2026-12-19 epoch (local-time parse varies by TZ;
                      # tests assert on values, not exact epochs)

TELEMETRY_LINE = (
    "2026-12-18 17:05:00,123 INFO agent.conversation_compression: "
    "context compression attempt telemetry: "
    '{"attempt_id":"a1","aux_call_duration_ms":71656,"aux_model":"Qwen4-35B-A3B",'
    '"aux_prompt_tokens":46694,"chunk_count":1,"commit_status":"committed",'
    '"current_estimated_tokens":247733,"effective_threshold":245760,'
    '"failure_class":null,"main_context_limit":327680,"messages_after":95,'
    '"messages_before":250,"method":"llm_summary","prepared_summary":true}'
)
BUDGET_LINE = (
    "2026-12-18 17:06:00,456 INFO [sess] agent.conversation_loop: "
    "Compression budget rearmed after provider-confirmed recovery: "
    "prompt=95,663 < threshold=245,760"
)
DONE_LINE = (
    "2026-12-18 17:07:00,789 INFO agent.conversation_compression: "
    "context compression done: session=local-abc messages=250->95 rough_tokens=~92,444"
)


class TestContextScanner(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.db_path = os.path.join(self.tmp, "t.db")
        self.store = TelemetryStore(self.db_path)
        self.log_path = os.path.join(self.tmp, "agent.log")

    def tearDown(self):
        self.store.close()

    def _write(self, lines):
        with open(self.log_path, "w") as f:
            f.write("\n".join(lines) + "\n")

    def _fields(self):
        rows = self.store.db.execute(
            "select field, value from observations order by rowid").fetchall()
        return rows

    def _scan(self, now):
        result = AdapterResult(collected_at=now)
        scanner = AgentLogContextScanner(self.store, self.log_path)
        n = scanner.scan(result, now)
        self.store.insert_observations(result.observations, now)
        self.store.commit()
        return n

    def test_telemetry_line_extracted(self):
        self._write([TELEMETRY_LINE])
        n = self._scan(NOW)
        self.assertEqual(n, 1)
        fields = dict(self._fields())
        self.assertEqual(fields.get("context.current_tokens"), 247733.0)
        self.assertEqual(fields.get("context.threshold_tokens"), 245760.0)
        self.assertEqual(fields.get("context.main_limit"), 327680.0)
        self.assertAlmostEqual(fields.get("context.utilization"), 247733 / 245760)
        self.assertEqual(fields.get("compaction.messages_before"), 250.0)
        self.assertEqual(fields.get("compaction.messages_after"), 95.0)
        self.assertEqual(fields.get("compaction.commit.committed"), 1.0)
        # failure_class null -> no failure field emitted (unknown, not zero)
        self.assertFalse(any(f.startswith("compaction.failure.")
                             for f, _ in self._fields()))

    def test_budget_and_done_lines(self):
        self._write([BUDGET_LINE, DONE_LINE])
        self._scan(NOW)
        fields = dict(self._fields())
        self.assertEqual(fields.get("context.current_tokens"), 95663.0)
        self.assertEqual(fields.get("context.threshold_tokens"), 245760.0)
        self.assertEqual(fields.get("compaction.messages_dropped"), 155.0)
        self.assertEqual(fields.get("compaction.rough_tokens_after"), 92444.0)

    def test_incremental_no_rescan(self):
        self._write([TELEMETRY_LINE])
        scanner = AgentLogContextScanner(self.store, self.log_path)
        scanner.scan(AdapterResult(collected_at=NOW), NOW)
        first = len(self._fields())
        # second scan without persisting: still 0 new bytes processed
        n = scanner.scan(AdapterResult(collected_at=NOW + 10), NOW + 10)
        self.assertEqual(n, 0)
        # append a line -> only the new record ingested
        with open(self.log_path, "a") as f:
            f.write(BUDGET_LINE + "\n")
        n = scanner.scan(AdapterResult(collected_at=NOW + 20), NOW + 20)
        self.assertEqual(n, 1)

    def test_truncation_resets_cursor(self):
        self._write([TELEMETRY_LINE, BUDGET_LINE, DONE_LINE])
        scanner = AgentLogContextScanner(self.store, self.log_path)
        scanner.scan(AdapterResult(collected_at=NOW), NOW)
        # simulate log rotation: truncate to empty, then rewrite smaller
        with open(self.log_path, "w") as f:
            f.write(TELEMETRY_LINE + "\n")
        result = AdapterResult(collected_at=NOW + 5)
        n = scanner.scan(result, NOW + 5)
        self.assertGreater(n, 0)  # rescanned from 0 after shrink

    def test_malformed_telemetry_skipped(self):
        self._write([TELEMETRY_LINE.replace('"attempt_id":"a1"', '"attempt_id":')])
        scanner = AgentLogContextScanner(self.store, self.log_path)
        result = AdapterResult(collected_at=NOW)
        scanner.scan(result, NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertTrue(result.errors_or_empty())

    # ---- model epoch tracking (transition detection) -----------------------

    def test_model_epoch_emitted_and_transition_detected(self):
        from aegforecast.collector.context_telemetry import model_epoch
        line_a = TELEMETRY_LINE.replace('"aux_model":"Qwen4-35B-A3B"',
                                        '"main_model":"Model-A","aux_model":"Model-A"')
        line_b = TELEMETRY_LINE.replace('"aux_model":"Qwen4-35B-A3B"',
                                        '"main_model":"Model-B","aux_model":"Model-B"')
        self._write([line_a])
        self._scan(NOW)
        fields = dict(self._fields())
        self.assertEqual(fields.get("context.main_model_epoch"),
                         float(model_epoch("Model-A")))
        self.assertNotIn("context.model_transition", fields)

        with open(self.log_path, "a") as f:
            f.write(line_b + "\n")
        self._scan(NOW + 10)
        fields = dict(self._fields())
        self.assertEqual(fields.get("context.main_model_epoch"),
                         float(model_epoch("Model-B")))
        self.assertEqual(fields.get("context.model_transition"), 1.0)

    def test_model_epoch_deterministic(self):
        from aegforecast.collector.context_telemetry import model_epoch
        self.assertEqual(model_epoch("Qwen4-35B-A3B"), model_epoch("Qwen4-35B-A3B"))
        self.assertNotEqual(model_epoch("Model-A"), model_epoch("Model-B"))


if __name__ == "__main__":
    unittest.main()