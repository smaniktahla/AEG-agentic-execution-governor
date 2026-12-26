"""CLI surface tests for the handoff_schema command-line tools (M5).

Author: Ralf (Hermes/Qwen4-35B-A3B)

Covers the ``main()`` entry points of validate / render / produce / reassign /
consume — exit codes, clean error handling (no tracebacks on missing files or
malformed JSON), and the end-to-end produce→validate→consume round trip.

Run: python3 -m unittest handoff_schema.test_cli -v
"""
from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_HANDOFF = os.path.join(REPO_ROOT, ".aeg", "handoffs", "96661339.json")


def _run_main(mod_name: str, argv: list) -> tuple:
    """Invoke a module's main() in-process, capturing stdout + exit code."""
    import importlib
    mod = importlib.import_module(mod_name)
    buf = io.StringIO()
    with redirect_stdout(buf):
        code = mod.main(argv)
    return code, buf.getvalue()


def _write_json(path: str, doc) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)


class TestValidateCLI(unittest.TestCase):
    def test_valid_file_exits_zero(self):
        code, out = _run_main("handoff_schema.validate", [REAL_HANDOFF])
        self.assertEqual(code, 0)
        self.assertIn("OK", out)

    def test_quiet_mode_prints_only_pass(self):
        code, out = _run_main("handoff_schema.validate", [REAL_HANDOFF, "--quiet"])
        self.assertEqual(code, 0)
        self.assertEqual(out.strip(), "PASS")

    def test_invalid_doc_exits_one(self):
        with tempfile.TemporaryDirectory() as td:
            bad = os.path.join(td, "bad.json")
            _write_json(bad, {"schema_version": "9.9"})
            code, out = _run_main("handoff_schema.validate", [bad])
            self.assertEqual(code, 1)
            self.assertIn("FAIL", out)

    def test_missing_file_exits_one_cleanly(self):
        # M6: no traceback, honest message, exit 1
        code, out = _run_main("handoff_schema.validate", ["/nonexistent/handoff.json"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out)
        self.assertNotIn("Traceback", out)

    def test_malformed_json_exits_one_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            bad = os.path.join(td, "broken.json")
            with open(bad, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            code, out = _run_main("handoff_schema.validate", [bad])
            self.assertEqual(code, 1)
            self.assertIn("ERROR", out)
            self.assertNotIn("Traceback", out)


class TestRenderCLI(unittest.TestCase):
    def test_renders_real_handoff_to_stdout(self):
        code, out = _run_main("handoff_schema.render", [REAL_HANDOFF])
        self.assertEqual(code, 0)
        self.assertIn("# Handoff", out)
        self.assertIn("96661339", out)

    def test_output_file_mode(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "rendered.md")
            code, out = _run_main("handoff_schema.render",
                                  [REAL_HANDOFF, "-o", out_path])
            self.assertEqual(code, 0)
            self.assertIn("wrote", out)
            with open(out_path, encoding="utf-8") as fh:
                self.assertIn("96661339", fh.read())

    def test_missing_file_exits_one_cleanly(self):
        code, out = _run_main("handoff_schema.render", ["/nonexistent/handoff.json"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out)
        self.assertNotIn("Traceback", out)


class TestProduceCLI(unittest.TestCase):
    def test_produce_writes_valid_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            os.makedirs(repo)
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True,
                           capture_output=True)
            # A commit is required: T11 demands branch+commit, and an unborn
            # HEAD yields neither (honest rejection, not zero-fill).
            with open(os.path.join(repo, "f.txt"), "w") as fh:
                fh.write("v1")
            subprocess.run(["git", "-C", repo, "add", "."], check=True,
                           capture_output=True)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
            subprocess.run(["git", "-C", repo, "commit", "-qm", "init"], check=True,
                           capture_output=True, env=env)
            out_path = os.path.join(td, "handoff.json")
            code, out = _run_main("handoff_schema.produce",
                                  ["--repo", repo, "--out", out_path,
                                   "--title", "cli-probe", "--agent", "ralf",
                                   "--model", "test-model"])
            self.assertEqual(code, 0, out)
            self.assertIn("OK", out)
            doc = json.load(open(out_path, encoding="utf-8"))
            self.assertEqual(doc["task"]["title"], "cli-probe")
            # produced doc must validate
            from handoff_schema.validate import validate
            self.assertTrue(validate(doc))

    def test_produce_unborn_head_rejected_cleanly(self):
        # A repo with no commits has no branch/commit → T11 rejects. The CLI
        # must fail cleanly (exit 1, no traceback), never zero-fill.
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            os.makedirs(repo)
            subprocess.run(["git", "init", "-q", repo], check=True,
                           capture_output=True)
            out_path = os.path.join(td, "handoff.json")
            code, out = _run_main("handoff_schema.produce",
                                  ["--repo", repo, "--out", out_path])
            self.assertEqual(code, 1)
            self.assertIn("FAIL", out)
            self.assertNotIn("Traceback", out)
            self.assertFalse(os.path.exists(out_path))

    def test_produce_missing_repo_exits_one_cleanly(self):
        # git fails on a nonexistent repo → capture yields empty state, but the
        # CLI must still fail cleanly: no traceback.
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "handoff.json")
            code, out = _run_main("handoff_schema.produce",
                                  ["--repo", "/nonexistent/repo", "--out", out_path])
            self.assertNotIn("Traceback", out)
            self.assertEqual(code, 1)  # empty state → T11 rejection
            self.assertIn("FAIL", out)
            self.assertFalse(os.path.exists(out_path))


class TestReassignCLI(unittest.TestCase):
    def test_reassign_produces_gated_handoff(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "reassigned.json")
            code, out = _run_main("handoff_schema.reassign",
                                  ["--from", REAL_HANDOFF,
                                   "--next-agent", "claude",
                                   "--next-model", "opus-4",
                                   "--reason", "CLI test reassignment",
                                   "--out", out_path])
            self.assertEqual(code, 0)
            self.assertIn("OK", out)
            doc = json.load(open(out_path, encoding="utf-8"))
            self.assertEqual(doc["supersedes"], "96661339")
            gates = [b for b in doc["blockers"] if b["gate"] == "owner"]
            # 96661339 already carries one unresolved owner gate (open design
            # questions); reassign adds its own → both carried forward.
            self.assertEqual(len(gates), 2)
            new_gates = [b for b in gates if b["reason"] == "CLI test reassignment"]
            self.assertEqual(len(new_gates), 1)
            self.assertFalse(new_gates[0]["resolved"])
            from handoff_schema.validate import validate
            self.assertTrue(validate(doc))
            # not authorized until the owner resolves every owner gate
            from handoff_schema.reassign import reassignment_is_authorized
            self.assertFalse(reassignment_is_authorized(doc))

    def test_missing_prev_exits_one_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            out_path = os.path.join(td, "out.json")
            code, out = _run_main("handoff_schema.reassign",
                                  ["--from", "/nonexistent/prev.json",
                                   "--next-agent", "claude", "--next-model", "m",
                                   "--reason", "r", "--out", out_path])
            self.assertEqual(code, 1)
            self.assertIn("ERROR", out)
            self.assertNotIn("Traceback", out)
            self.assertFalse(os.path.exists(out_path))


class TestConsumeCLI(unittest.TestCase):
    def test_consume_valid_no_repo_exits_zero(self):
        code, out = _run_main("handoff_schema.consume", [REAL_HANDOFF])
        self.assertEqual(code, 0)
        self.assertIn("96661339", out)
        self.assertIn("authority", out.lower())

    def test_consume_json_mode_parses(self):
        code, out = _run_main("handoff_schema.consume",
                              [REAL_HANDOFF, "--json"])
        self.assertEqual(code, 0)
        doc = json.loads(out)
        self.assertTrue(doc["valid"])
        self.assertIn("authority", doc)
        self.assertIn("reassignment", doc)

    def test_consume_invalid_doc_exits_one(self):
        with tempfile.TemporaryDirectory() as td:
            bad = os.path.join(td, "bad.json")
            _write_json(bad, {"schema_version": "9.9"})
            code, out = _run_main("handoff_schema.consume", [bad])
            self.assertEqual(code, 1)
            self.assertIn("INVALID", out)

    def test_consume_missing_file_exits_one_cleanly(self):
        code, out = _run_main("handoff_schema.consume", ["/nonexistent/handoff.json"])
        self.assertEqual(code, 1)
        self.assertIn("ERROR", out)
        self.assertNotIn("Traceback", out)

    def test_consume_json_error_is_json(self):
        # M6/PR#13 #4: --json consumers get parseable JSON even on error
        code, out = _run_main("handoff_schema.consume",
                              ["/nonexistent/handoff.json", "--json"])
        self.assertEqual(code, 1)
        doc = json.loads(out)
        self.assertFalse(doc["valid"])
        self.assertIn("error", doc)

    def test_consume_drift_exits_three(self):
        # A handoff whose recorded commit differs from the live repo → EXIT_DRIFT
        from handoff_schema.consume import EXIT_DRIFT
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            os.makedirs(repo)
            subprocess.run(["git", "init", "-q", repo], check=True,
                           capture_output=True)
            with open(os.path.join(repo, "f.txt"), "w") as fh:
                fh.write("v1")
            subprocess.run(["git", "-C", repo, "add", "."], check=True,
                           capture_output=True)
            subprocess.run(["git", "-C", repo, "commit", "-qm", "init"],
                           check=True, capture_output=True)
            # doc records a commit that is not the live HEAD
            doc = {
                "schema_version": "1.0", "handoff_id": "deadbeef",
                "created_at": "2026-12-26T00:00:00Z",
                "created_by": "ralf:test-model", "supersedes": None,
                "status": "active",
                "task": {"atq_id": None, "title": "drift probe", "objective": "",
                         "repo": None, "kind": None},
                "repository_state": {
                    "branch": "main", "commit": "0000000", "base_commit": None,
                    "worktree": "clean", "uncommitted_paths": [], "pr": None,
                },
                "progress": {"done": [], "in_progress": [], "pending": []},
                "epistemics": {"verified": [], "claimed": [], "decisions": [],
                               "assumptions": []},
                "open_questions": [], "blockers": [], "acceptance_criteria": [],
                "resume": {"entry_point": "x", "first_actions": ["y"]},
                "authority": {"scope": "", "carried_from": "",
                              "expands_authority": False, "stop_directives": []},
                "provenance": {"author_label": "", "marker": ""},
            }
            doc_path = os.path.join(td, "handoff.json")
            _write_json(doc_path, doc)
            code, out = _run_main("handoff_schema.consume",
                                  [doc_path, "--repo", repo])
            self.assertEqual(code, EXIT_DRIFT)
            self.assertIn("MISMATCH", out)

    def test_consume_roundtrip_with_produce(self):
        # End-to-end: produce → consume the produced doc → exit 0
        with tempfile.TemporaryDirectory() as td:
            repo = os.path.join(td, "repo")
            os.makedirs(repo)
            subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True,
                           capture_output=True)
            # commit required: unborn HEAD has no branch/commit (T11)
            with open(os.path.join(repo, "f.txt"), "w") as fh:
                fh.write("v1")
            subprocess.run(["git", "-C", repo, "add", "."], check=True,
                           capture_output=True)
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
            subprocess.run(["git", "-C", repo, "commit", "-qm", "init"], check=True,
                           capture_output=True, env=env)
            doc_path = os.path.join(td, "handoff.json")
            code, _ = _run_main("handoff_schema.produce",
                                ["--repo", repo, "--out", doc_path,
                                 "--agent", "ralf", "--model", "test-model"])
            self.assertEqual(code, 0)
            code, out = _run_main("handoff_schema.consume",
                                  [doc_path, "--repo", repo, "--json"])
            self.assertEqual(code, 0, out)
            parsed = json.loads(out)
            self.assertTrue(parsed["valid"])
            self.assertEqual(parsed["repo_check"]["match"], True)


class TestSubprocessSmoke(unittest.TestCase):
    """Module-invocation smoke tests (python3 -m ...) — the documented entry."""

    def test_validate_module_invocation(self):
        proc = subprocess.run(
            [sys.executable, "-m", "handoff_schema.validate", REAL_HANDOFF],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("OK", proc.stdout)

    def test_consume_module_missing_file(self):
        proc = subprocess.run(
            [sys.executable, "-m", "handoff_schema.consume", "/nonexistent.json"],
            cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIn("ERROR", proc.stdout)


if __name__ == "__main__":
    unittest.main()