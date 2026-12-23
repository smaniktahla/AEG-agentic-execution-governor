"""Tests for atq_link — read-only ATQ resolution + pure enrichment (epic E5).

Acceptance mapping:
- T17 (ATQ read-only): TestReadOnlyGuarantees — no sqlite3 import, no write
  verbs, only GET requests in the module source.
- Enrichment purity: never overwrites non-empty fields, never mutates inputs,
  absence is honest (None in ⇒ unchanged copy out).
"""
from __future__ import annotations

import ast
import json
import os
import unittest

from handoff_schema import atq_link


REAL_RECORD = {
    "id": "23d8c364",
    "type": "ralf_engineering",
    "status": "escalated",
    "priority": 5,
    "assigned_to": "human",
    "created_by": "human",
    "context": json.dumps({
        "repo": "smaniktahla/design-specs",
        "title": "Audit AI2 gemma4 dependencies and propose Qwen4 alias migration",
    }),
    "instructions": "Author: Codex\nRequested by Salil.",
}


class TestNormalize(unittest.TestCase):
    def test_real_shape(self):
        rec = atq_link.normalize_atq_record(REAL_RECORD)
        assert rec is not None
        self.assertEqual(rec["atq_id"], "23d8c364")
        self.assertEqual(rec["kind"], "ralf_engineering")
        self.assertEqual(rec["repo"], "smaniktahla/design-specs")
        self.assertIn("Audit AI2", rec["title"])
        self.assertEqual(rec["status"], "escalated")

    def test_context_as_object(self):
        rec = atq_link.normalize_atq_record({
            "id": "abc12345", "type": "ralf_local",
            "context": {"title": "T", "repo": "o/r"},
        })
        assert rec is not None
        self.assertEqual(rec["kind"], "ralf_local")
        self.assertEqual(rec["title"], "T")

    def test_absent_is_none(self):
        for bad in (None, {}, "string", {"id": ""}, {"id": 5}, []):
            self.assertIsNone(atq_link.normalize_atq_record(bad), msg=repr(bad))

    def test_malformed_context_ignored(self):
        rec = atq_link.normalize_atq_record({"id": "aaa", "context": "{not json"})
        self.assertEqual(rec, {"atq_id": "aaa"})  # no fabricated fields


class TestFetch(unittest.TestCase):
    def test_get_only_and_url(self):
        calls = []

        def opener(url, timeout):
            calls.append((url, timeout))
            return json.dumps(REAL_RECORD).encode()

        rec = atq_link.fetch_atq_task("23d8c364", base_url="http://x:9", opener=opener)
        self.assertEqual(calls, [("http://x:9/tasks/23d8c364", 5.0)])
        self.assertEqual(rec["atq_id"], "23d8c364")

    def test_default_url_env_override(self):
        os.environ["ATQ_API_URL"] = "http://env-host:1234/"
        try:
            self.assertEqual(atq_link.atq_api_url(), "http://env-host:1234")
        finally:
            os.environ.pop("ATQ_API_URL", None)
        self.assertEqual(atq_link.atq_api_url(), atq_link.DEFAULT_ATQ_API_URL)

    def test_unreachable_returns_none(self):
        def opener(url, timeout):
            raise OSError("connection refused")
        self.assertIsNone(atq_link.fetch_atq_task("23d8c364", opener=opener))

    def test_bad_json_returns_none(self):
        self.assertIsNone(atq_link.fetch_atq_task("x", opener=lambda u, t: b"{oops"))

    def test_empty_id_returns_none(self):
        self.assertIsNone(atq_link.fetch_atq_task("", opener=lambda u, t: b"{}"))


class TestEnrichPurity(unittest.TestCase):
    def _doc(self, **task_over):
        task = {"atq_id": "23d8c364", "title": "", "objective": "obj",
                "repo": None, "kind": None}
        task.update(task_over)
        return {"task": task, "other": "keep"}

    def test_fills_empty_fields(self):
        rec = atq_link.normalize_atq_record(REAL_RECORD)
        out = atq_link.enrich_handoff(self._doc(), rec)
        self.assertEqual(out["task"]["title"], rec["title"])
        self.assertEqual(out["task"]["repo"], "smaniktahla/design-specs")
        self.assertEqual(out["task"]["kind"], "ralf_engineering")
        self.assertEqual(out["other"], "keep")

    def test_never_overwrites_nonempty(self):
        rec = atq_link.normalize_atq_record(REAL_RECORD)
        out = atq_link.enrich_handoff(self._doc(title="MY TITLE", repo="mine/repo"), rec)
        self.assertEqual(out["task"]["title"], "MY TITLE")
        self.assertEqual(out["task"]["repo"], "mine/repo")

    def test_input_not_mutated(self):
        rec = atq_link.normalize_atq_record(REAL_RECORD)
        doc = self._doc()
        snapshot = json.dumps(doc, sort_keys=True)
        atq_link.enrich_handoff(doc, rec)
        self.assertEqual(json.dumps(doc, sort_keys=True), snapshot)

    def test_none_record_unchanged_copy(self):
        doc = self._doc()
        out = atq_link.enrich_handoff(doc, None)
        self.assertEqual(out, doc)
        self.assertIsNot(out, doc)

    def test_enrichable_fields(self):
        rec = atq_link.normalize_atq_record(REAL_RECORD)
        self.assertEqual(
            atq_link.enrichable_fields(self._doc(), rec),
            ["title", "repo", "kind"],
        )
        self.assertEqual(atq_link.enrichable_fields(self._doc(title="x"), rec), ["repo", "kind"])
        self.assertEqual(atq_link.enrichable_fields(self._doc(), None), [])

    def test_resolve_and_enrich_without_atq_id(self):
        doc = {"task": {"atq_id": None, "title": ""}, "other": 1}
        out = atq_link.resolve_and_enrich(doc, opener=lambda u, t: b"{}")
        self.assertEqual(out, doc)  # no fetch attempted, unchanged copy

    def test_resolve_and_enrich_unreachable_keeps_values(self):
        doc = self._doc()

        def opener(url, timeout):
            raise OSError("nope")

        out = atq_link.resolve_and_enrich(doc, opener=opener)
        self.assertEqual(out["task"], doc["task"])  # honest fallback, never fabricated


class TestReadOnlyGuarantees(unittest.TestCase):
    """T17: no code path in atq_link writes to ATQ or tasks.db.

    Static check via AST — prose in docstrings may *describe* the invariants,
    so a naive grep would false-positive. We verify the actual code: no sqlite3
    import, no write-capable DB/cursor calls, and every HTTP request is a GET
    with no body.
    """

    @classmethod
    def setUpClass(cls):
        with open(os.path.join(os.path.dirname(atq_link.__file__), "atq_link.py")) as fh:
            cls.src = fh.read()
        cls.tree = ast.parse(cls.src)

    def _calls(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Call):
                yield node

    def test_no_sqlite3_import(self):
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("sqlite3", alias.name)
            if isinstance(node, ast.ImportFrom) and node.module:
                self.assertNotIn("sqlite3", node.module)

    def test_no_write_capable_calls(self):
        # DB-write verbs and file writes; ``update`` is deliberately absent
        # (legitimate dict.update is not a write path; bodies are caught by
        # test_no_data_keyword instead).
        forbidden = {"commit", "execute", "executemany", "insert", "delete",
                     "writelines", "write", "post", "put", "patch", "mkdir",
                     "unlink", "remove", "rename", "rmtree"}
        for call in self._calls():
            func = call.func
            if isinstance(func, ast.Attribute):
                self.assertNotIn(func.attr, forbidden)
            if isinstance(func, ast.Name):
                self.assertNotIn(func.id, forbidden)

    def test_no_data_keyword(self):
        for call in self._calls():
            for kw in call.keywords:
                self.assertNotEqual(kw.arg, "data", "HTTP request carries a body (write)")

    def test_every_request_is_get(self):
        saw_request = False
        for call in self._calls():
            func = call.func
            name = func.attr if isinstance(func, ast.Attribute) else None
            if name in ("urlopen", "urlopen"):
                continue
            if name == "Request":
                saw_request = True
                method = None
                for kw in call.keywords:
                    if kw.arg == "method":
                        method = kw.value
                # No method kwarg ⇒ GET (urllib default); otherwise it must be "GET".
                if method is not None:
                    self.assertIsInstance(method, ast.Constant)
                    self.assertEqual(method.value, "GET")
        self.assertTrue(saw_request, "expected at least one urllib Request call")


if __name__ == "__main__":
    unittest.main()