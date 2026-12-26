"""Acceptance tests for the §7 item 3 handoff validator.

Covers the B-criteria from design/handoff-schema-epic.md that are mechanically
checkable against the reference validator. The valid base case is the REAL handoff
artifact (.aeg/handoffs/96661339.json), not a synthetic fixture; negative cases are
produced by mutating that real document.

Run: python3 -m unittest handoff_schema.test_validate -v
"""
from __future__ import annotations

import copy
import json
import os
import unittest

from handoff_schema import (
    Handoff,
    HandoffError,
    canonical_json,
    validate,
    validate_set,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_HANDOFF = os.path.join(REPO_ROOT, ".aeg", "handoffs", "96661339.json")


def load_real() -> dict:
    with open(REAL_HANDOFF, "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestValidBase(unittest.TestCase):
    def test_t1_real_handoff_validates(self):
        # T1 / T21: the real handoff artifact validates.
        self.assertTrue(validate(load_real()))

    def test_t3_determinism(self):
        # T3: identical input ⇒ identical result, byte-stable across runs.
        doc = load_real()
        r1 = validate(copy.deepcopy(doc))
        r2 = validate(copy.deepcopy(doc))
        self.assertEqual(r1, r2)
        self.assertTrue(r1)


class TestVersionGate(unittest.TestCase):
    def test_t2_unsupported_versions_rejected(self):
        # T2: only "1.0" is supported.
        for bad in ("0.9", "2.0", "", None, 1):
            doc = load_real()
            doc["schema_version"] = bad
            with self.assertRaises(HandoffError) as ctx:
                validate(doc)
            self.assertEqual(ctx.exception.rule, "version")


class TestIdFormats(unittest.TestCase):
    def test_t4_handoff_id_format(self):
        # T4: handoff_id must be ^[0-9a-f]{8}$.
        for bad in ("zz", "123456789", "g1b2c3d4", "", None):
            doc = load_real()
            doc["handoff_id"] = bad
            with self.assertRaises(HandoffError) as ctx:
                validate(doc)
            self.assertEqual(ctx.exception.rule, "handoff-id")

    def test_t5_created_by_format(self):
        # T5: created_by must be <agent>:<model>.
        for bad in ("Ralf", "ralf", "ralf:", ":qwen", "Ralf:Qwen4"):
            doc = load_real()
            doc["created_by"] = bad
            with self.assertRaises(HandoffError) as ctx:
                validate(doc)
            self.assertEqual(ctx.exception.rule, "created-by")


class TestEpistemics(unittest.TestCase):
    def test_t6_verified_requires_evidence(self):
        # T6: verified entry needs evidence + verified_at.
        doc = load_real()
        doc["epistemics"]["verified"].append({"claim": "x", "evidence": "", "verified_at": None})
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "verified-evidence")

    def test_t7_claimed_must_be_unverified(self):
        # T7: claimed entry must have verified_at == null.
        doc = load_real()
        doc["epistemics"]["claimed"].append(
            {"claim": "x", "by": "ralf:qwen4-35b-a3b", "confidence": "high", "verified_at": "2026-12-22T00:00:00Z"}
        )
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "claimed-unverified")

    def test_t8_decision_shape(self):
        # T8/T9: decision requires decision + by.
        doc = load_real()
        doc["epistemics"]["decisions"].append({"decision": "", "by": "", "rationale": "x", "at": "2026-12-22T00:00:00Z"})
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "decision-shape")

    def test_t10_honest_empty_lists_ok(self):
        # T10: empty epistemic lists are legal (honest absence, no zero-fill).
        doc = load_real()
        for key in ("verified", "claimed", "decisions", "assumptions"):
            doc["epistemics"][key] = []
        self.assertTrue(validate(doc))


class TestRepoState(unittest.TestCase):
    def test_t11_dirty_worktree_requires_paths(self):
        # T11: dirty worktree must list uncommitted paths.
        doc = load_real()
        doc["repository_state"]["worktree"] = "dirty"
        doc["repository_state"]["uncommitted_paths"] = []
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "dirty-worktree")

    def test_t11_clean_worktree_ok(self):
        doc = load_real()
        doc["repository_state"]["worktree"] = "clean"
        doc["repository_state"]["uncommitted_paths"] = []
        self.assertTrue(validate(doc))


class TestAuthorityGating(unittest.TestCase):
    def test_t19_expands_authority_pinned_false(self):
        # T19: handoffs must never expand authority.
        doc = load_real()
        doc["authority"]["expands_authority"] = True
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "authority-pin")


class TestBlockerGate(unittest.TestCase):
    def test_blocker_gate_enum(self):
        doc = load_real()
        doc["blockers"].append({"reason": "x", "gate": "system", "resolved": False})
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "blocker-gate")


class TestRequiredKeys(unittest.TestCase):
    def test_t2b_missing_required_key_rejected(self):
        # Rule 2: every required top-level key must be present.
        doc = load_real()
        del doc["resume"]
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "required-keys")
        self.assertIn("resume", ctx.exception.detail)

    def test_t2c_object_key_wrong_type_rejected(self):
        # Rule 2: object-valued keys must actually be objects.
        doc = load_real()
        doc["task"] = "not-an-object"
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "type")


class TestDuplicateHandoffId(unittest.TestCase):
    def test_t10b_duplicate_handoff_id_in_set_rejected(self):
        # Rule 10: no two documents in a set may share a handoff_id.
        a = load_real()
        b = load_real()  # same handoff_id (96661339)
        with self.assertRaises(HandoffError) as ctx:
            validate_set([a, b])
        self.assertEqual(ctx.exception.rule, "duplicate-handoff-id")

    def test_t10c_distinct_handoff_ids_ok(self):
        a = load_real()
        b = load_real()
        b["handoff_id"] = "11111111"  # distinct, still valid format
        self.assertTrue(validate_set([a, b]))


class TestSchemaRoundTrip(unittest.TestCase):
    def test_from_dict_to_dict_lossless(self):
        d = load_real()
        h = Handoff.from_dict(d)
        self.assertEqual(h.to_dict(), d)

    def test_canonical_json_deterministic(self):
        h = Handoff.from_dict(load_real())
        again = Handoff.from_dict(h.to_dict())
        self.assertEqual(canonical_json(h.to_dict()), canonical_json(again.to_dict()))


if __name__ == "__main__":
    unittest.main()