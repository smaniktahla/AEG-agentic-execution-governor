"""Tests for reassign — gated reassignment handoffs (epic E5).

Acceptance mapping:
- T20 (reassignment gated): make_reassignment output validates under rule 11,
  carries an unresolved owner-gate blocker, and a hand-crafted reassignment
  *without* the gate is rejected by validate().
- Marker grammar: conforms to ENGINEERING_TEST_REQUEST request=<id> from=<agent>
  next=<agent>; the marker is a signal, never authorization (rule 8 still pins
  expands_authority=false even on reassignment handoffs).
"""
from __future__ import annotations

import unittest

from handoff_schema import (
    Handoff,
    HandoffError,
    agent_of,
    make_marker,
    make_reassignment,
    parse_marker,
    reassignment_gating_errors,
    reassignment_is_authorized,
    requires_owner_approval,
    validate,
)
from handoff_schema.producers.generic import produce_generic


def _previous() -> Handoff:
    prev = produce_generic(
        "/tmp/nonexistent-repo-for-tests",
        "ralf", "qwen4-35b-a3b",
        atq_id="23d8c364",
        title="Previous task",
        objective="Previous objective",
        progress={"done": ["d1"], "in_progress": ["i1"], "pending": ["p1"]},
        epistemics={"verified": [{"claim": "c", "evidence": "e", "verified_at": "2026-12-22T00:00:00Z"}]},
        open_questions=["q1"],
        acceptance_criteria=["ac1"],
        blockers=[{"reason": "blocked earlier", "gate": "external", "resolved": False}],
        resume={"entry_point": "read X", "first_actions": ["a1"]},
        # T11 requires branch + commit + base_commit; a nonexistent repo yields
        # empty state, so supply an honest explicit repository_state instead of
        # relying on the live capture (which is empty here).
        repository_state={
            "branch": "main",
            "commit": "a1b2c3d",
            "base_commit": "a0b1c2d",
            "worktree": "clean",
            "uncommitted_paths": [],
            "pr": None,
        },
    )
    prev.handoff_id = "a1b2c3d4"
    return prev


class TestMarker(unittest.TestCase):
    def test_roundtrip(self):
        marker = make_marker("a1b2c3d4", "hermes", "claude")
        self.assertEqual(
            marker,
            "ENGINEERING_TEST_REQUEST request=a1b2c3d4 from=hermes next=claude",
        )
        parsed = parse_marker(marker)
        self.assertEqual(parsed, {"request": "a1b2c3d4", "from": "hermes", "next": "claude"})

    def test_malformed_is_none(self):
        for bad in ("", "ENGINEERING_TEST_REQUEST", "request=x from=y next=z",
                    "ENGINEERING_TEST_REQUEST request=x from=y", None, 42):
            self.assertIsNone(parse_marker(bad), msg=repr(bad))

    def test_agent_of(self):
        self.assertEqual(agent_of("ralf:qwen4-35b-a3b"), "ralf")
        self.assertEqual(agent_of("no-colon"), "")
        self.assertEqual(agent_of(None), "")


class TestMakeReassignment(unittest.TestCase):
    def test_validates_and_gates(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4",
            reason="Capacity: ralf session ended",
        )
        doc = new.to_dict()
        self.assertTrue(validate(doc))  # includes rule 11
        self.assertEqual(doc["supersedes"], "a1b2c3d4")
        self.assertEqual(doc["created_by"], "claude:opus-4")
        self.assertEqual(doc["status"], "active")
        # owner gate present and unresolved
        gates = [b for b in doc["blockers"] if b["gate"] == "owner"]
        self.assertEqual(len(gates), 1)
        self.assertFalse(gates[0]["resolved"])
        self.assertEqual(gates[0]["reason"], "Capacity: ralf session ended")
        # previous blockers carried forward (deduped against the gate reason)
        reasons = [b["reason"] for b in doc["blockers"]]
        self.assertIn("blocked earlier", reasons)
        self.assertEqual(len(reasons), len(set(reasons)))
        # authority pinned false even on reassignment
        self.assertFalse(doc["authority"]["expands_authority"])
        # marker grammar + signal-not-authorization
        self.assertTrue(requires_owner_approval(doc))
        self.assertEqual(doc["provenance"]["marker"],
                         f"ENGINEERING_TEST_REQUEST request={doc['handoff_id']} from=ralf next=claude")
        self.assertEqual(reassignment_gating_errors(doc), [])

    def test_carries_state_by_default(self):
        new = make_reassignment(
            _previous(), next_agent="codex", next_model="gpt-6", reason="handoff",
        )
        doc = new.to_dict()
        self.assertEqual(doc["task"]["atq_id"], "23d8c364")
        self.assertEqual(doc["task"]["title"], "Previous task")
        self.assertEqual(doc["progress"]["done"], ["d1"])
        self.assertEqual(doc["open_questions"], ["q1"])
        self.assertEqual(doc["acceptance_criteria"], ["ac1"])
        self.assertEqual(doc["resume"]["entry_point"], "read X")
        self.assertEqual(doc["epistemics"]["verified"][0]["claim"], "c")

    def test_fresh_state(self):
        new = make_reassignment(
            _previous(), next_agent="codex", next_model="gpt-6", reason="handoff",
            carry_previous_state=False,
        )
        doc = new.to_dict()
        self.assertEqual(doc["progress"]["done"], [])
        self.assertEqual(doc["open_questions"], [])
        self.assertEqual(doc["task"]["title"], "Previous task")  # task identity kept
        gates = [b for b in doc["blockers"] if b["gate"] == "owner"]
        self.assertEqual(len(gates), 1)

    def test_explicit_overrides_win(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4", reason="r",
            title="New title", kind="ralf_engineering",
        )
        doc = new.to_dict()
        self.assertEqual(doc["task"]["title"], "New title")
        self.assertEqual(doc["task"]["kind"], "ralf_engineering")

    def test_reason_required(self):
        with self.assertRaises(ValueError):
            make_reassignment(_previous(), next_agent="claude", next_model="m", reason="")

    def test_deterministic_id_and_marker(self):
        a = make_reassignment(_previous(), next_agent="claude", next_model="m",
                              reason="r", handoff_id="deadbeef")
        b = make_reassignment(_previous(), next_agent="claude", next_model="m",
                              reason="r", handoff_id="deadbeef",
                              created_at="2026-12-23T00:00:00Z")
        self.assertEqual(a.to_dict()["provenance"]["marker"], b.to_dict()["provenance"]["marker"])
        self.assertEqual(a.to_dict()["handoff_id"], "deadbeef")


class TestGateEnforcement(unittest.TestCase):
    """T20: a reassignment handoff cannot be consumed as authorization until
    the owner resolves the gate — and an ungated one fails validation."""

    def _ungated_doc(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4", reason="r",
        )
        doc = new.to_dict()
        doc["blockers"] = [b for b in doc["blockers"] if not (b["gate"] == "owner" and not b["resolved"])]
        return doc

    def test_ungated_reassignment_rejected(self):
        doc = self._ungated_doc()
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "reassignment-gate")
        self.assertIn("$.blockers", str(ctx.exception))

    def test_gating_errors_report(self):
        doc = self._ungated_doc()
        errors = reassignment_gating_errors(doc)
        self.assertEqual(len(errors), 1)
        self.assertIn("reassignment-gate", errors[0])

    def test_owner_resolved_gate_passes(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4", reason="r",
        )
        doc = new.to_dict()
        for b in doc["blockers"]:
            if b["gate"] == "owner":
                b["resolved"] = True
        self.assertTrue(validate(doc))
        self.assertEqual(reassignment_gating_errors(doc), [])
        self.assertTrue(reassignment_is_authorized(doc))

    def test_unresolved_gate_not_authorized(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4", reason="r",
        )
        doc = new.to_dict()  # producer issues the gate with resolved: False
        self.assertFalse(reassignment_is_authorized(doc))

    def test_non_reassignment_always_authorized(self):
        new = make_reassignment(
            _previous(), next_agent="ralf", next_model="qwen4-35b-a3b", reason="r",
        )
        self.assertTrue(reassignment_is_authorized(new.to_dict()))

    def test_non_reassignment_not_gated(self):
        new = make_reassignment(
            _previous(), next_agent="ralf", next_model="qwen4-35b-a3b", reason="r",
        )
        doc = new.to_dict()  # next == from ⇒ same agent, not a reassignment
        doc["blockers"] = []
        self.assertFalse(requires_owner_approval(doc))
        self.assertTrue(validate(doc))  # no owner gate required

    def test_marker_never_grants_authority(self):
        new = make_reassignment(
            _previous(), next_agent="claude", next_model="opus-4", reason="r",
        )
        doc = new.to_dict()
        doc["authority"]["expands_authority"] = True  # attempt via reassignment
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "authority-pin")


if __name__ == "__main__":
    unittest.main()