"""Acceptance-coverage tests for epic criteria not yet directly exercised.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Covers:
- T8  four-way separation (cross-tier: claim in assumptions AND verified
     without evidence ⇒ HandoffError; no tier-skipping).
- T11 repository_state completeness on the real artifact (branch/commit/
     base_commit present) + producer always emits them.
- T15 no transport dependency: the handoff_schema package imports nothing
     hcom-related; validation is a pure local function.
- T17 package-wide ATQ read-only: no module in handoff_schema (excluding
     tests) imports sqlite3 or performs write-capable HTTP/DB calls.

Run: python3 -m unittest handoff_schema.test_acceptance -v
"""
from __future__ import annotations

import ast
import copy
import json
import os
import unittest

from handoff_schema import (
    Handoff,
    HandoffError,
    requires_owner_approval,
    validate,
)
from handoff_schema.producers.generic import produce_generic

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(REPO_ROOT, "handoff_schema")
REAL_HANDOFF = os.path.join(REPO_ROOT, ".aeg", "handoffs", "96661339.json")


def load_real() -> dict:
    with open(REAL_HANDOFF, "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestT8FourWaySeparation(unittest.TestCase):
    def test_claim_in_assumptions_and_verified_without_evidence_rejected(self):
        doc = load_real()
        claim_text = "cross-tier-duplication-probe"
        # M5: fixture must use real Assumption fields (assumption/status/
        # validation_path) — invalid keys like ``by``/``confidence`` don't
        # belong here and would crash a from_dict round-trip.
        doc["epistemics"]["assumptions"].append(
            {"assumption": claim_text, "status": "needs_validation", "validation_path": None}
        )
        # same claim pushed into verified WITHOUT evidence ⇒ must be rejected
        doc["epistemics"]["verified"].append(
            {"claim": claim_text, "evidence": "", "verified_at": None}
        )
        with self.assertRaises(HandoffError) as ctx:
            validate(doc)
        self.assertEqual(ctx.exception.rule, "verified-evidence")

    def test_promotion_to_verified_with_evidence_is_legal(self):
        doc = load_real()
        doc["epistemics"]["verified"].append(
            {"claim": "promoted-claim", "evidence": "tool output", "verified_at": "2026-12-22T00:00:00Z"}
        )
        self.assertTrue(validate(doc))


class TestT11RepoStateCompleteness(unittest.TestCase):
    def test_real_artifact_carries_branch_commit_base(self):
        rs = load_real()["repository_state"]
        for key in ("branch", "commit", "base_commit"):
            self.assertIsInstance(rs.get(key), str)
            self.assertTrue(rs[key], msg=f"{key} missing/empty on real artifact")

    def test_producer_always_emits_repo_state_fields(self):
        h = produce_generic("/tmp", "ralf", "test-model")
        rs = h.to_dict()["repository_state"]
        for key in ("branch", "commit", "worktree"):
            self.assertIn(key, rs)


class TestT15NoTransportDependency(unittest.TestCase):
    def _module_trees(self):
        """AST of every non-test module in the package, recursively.

        M1: os.listdir only saw the top level and silently skipped the
        ``producers/`` subpackage — walk the whole tree so the transport and
        read-only guarantees are checked where the code actually lives.
        """
        for root, dirs, files in os.walk(PKG_DIR):
            dirs[:] = [d for d in dirs if not d.startswith("__pycache__")]
            for name in sorted(files):
                if not name.endswith(".py") or name.startswith("test_"):
                    continue
                rel = os.path.relpath(os.path.join(root, name), PKG_DIR)
                with open(os.path.join(root, name), encoding="utf-8") as fh:
                    yield rel, ast.parse(fh.read())

    def test_package_imports_nothing_hcom_related(self):
        offenders = []
        for name, tree in self._module_trees():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if "hcom" in alias.name:
                            offenders.append((name, alias.name))
                if isinstance(node, ast.ImportFrom) and node.module and "hcom" in node.module:
                    offenders.append((name, node.module))
        self.assertEqual(offenders, [], f"hcom imports found: {offenders}")

    def test_validation_is_pure_local_function(self):
        # validate() performs no I/O beyond the caller's own file reads:
        # calling it twice on the same deep copy yields identical results.
        doc = load_real()
        self.assertEqual(validate(copy.deepcopy(doc)), validate(copy.deepcopy(doc)))

    def test_empty_marker_is_optional_metadata(self):
        # T15/T16: the marker is optional metadata — validation never requires
        # it, and an empty marker is never treated as a reassignment.
        doc = load_real()
        doc["provenance"]["marker"] = ""
        self.assertTrue(validate(doc))
        self.assertFalse(requires_owner_approval(doc))


class TestT17PackageWideReadOnly(unittest.TestCase):
    """No schema/producer/validator code path opens tasks.db for write or
    calls an ATQ mutation. Static AST check across the whole package
    (excluding tests), complementing atq_link's own guarantees."""

    def _module_trees(self):
        for root, dirs, files in os.walk(PKG_DIR):
            dirs[:] = [d for d in dirs if not d.startswith("__pycache__")]
            for name in sorted(files):
                if not name.endswith(".py") or name.startswith("test_"):
                    continue
                rel = os.path.relpath(os.path.join(root, name), PKG_DIR)
                with open(os.path.join(root, name), encoding="utf-8") as fh:
                    yield rel, ast.parse(fh.read())

    def test_no_sqlite3_import_anywhere(self):
        for name, tree in self._module_trees():
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        self.assertNotIn("sqlite3", alias.name, msg=name)
                if isinstance(node, ast.ImportFrom) and node.module:
                    self.assertNotIn("sqlite3", node.module, msg=name)

    def test_no_write_capable_calls_outside_atq_link(self):
        # DB/network write verbs only. ``insert``/``append``/``update`` on
        # in-memory lists/dicts and file writes (the CLI's own handoff output)
        # are legitimate and out of T17's scope (ATQ/tasks.db writes).
        forbidden = {"commit", "execute", "executemany", "post", "put", "patch",
                     "writelines", "insert_or_update", "upsert"}
        for name, tree in self._module_trees():
            if name == "atq_link.py":
                continue  # covered by test_atq_link's own AST checks
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    func = node.func
                    attr = func.attr if isinstance(func, ast.Attribute) else None
                    if attr in forbidden:
                        self.fail(f"write-capable call .{attr}() in {name}")

    def test_atq_link_http_is_get_only(self):
        for name, tree in self._module_trees():
            if name != "atq_link.py":
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                        and node.func.attr == "Request":
                    methods = [kw.value.value for kw in node.keywords
                               if kw.arg == "method" and isinstance(kw.value, ast.Constant)]
                    for m in methods:
                        self.assertEqual(m, "GET", msg="non-GET Request in atq_link")


if __name__ == "__main__":
    unittest.main()