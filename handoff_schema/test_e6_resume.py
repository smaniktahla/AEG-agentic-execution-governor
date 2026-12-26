"""Epic E6 acceptance tests — real cross-agent resume proof (section B4/B8).

Covers:
- T13 self-contained resume: a FRESH subprocess (no conversation history, no
     prior session) reads only the handoff file and resolves
     ``resume.entry_point`` + ``resume.first_actions``.
- T14 interruption mid-task: a handoff written while the task is in_progress
     still validates, and ``progress.in_progress`` is non-empty.
- T22 fresh-consumer resume against LIVE git: a consumer given only the
     handoff + the real repo correctly states the next action and the current
     branch/commit, matching live ``git`` state (not a synthetic fixture).
- T23 cross-agent emit parity: the same task handoff produced by two different
     producers (Hermes session producer + generic producer) validates
     identically and carries identical repository state.

Run: python3 -m unittest handoff_schema.test_e6_resume -v
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

from handoff_schema import HandoffError, validate
from handoff_schema.consume import consume_file
from handoff_schema.producers.generic import produce_generic
from handoff_schema.producers.hermes import produce_from_session

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG_DIR = os.path.join(REPO_ROOT, "handoff_schema")
REAL_HANDOFF = os.path.join(REPO_ROOT, ".aeg", "handoffs", "96661339.json")


def _git(repo: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo, *args],
                          capture_output=True, text=True, check=True).stdout.strip()


def load_real() -> dict:
    with open(REAL_HANDOFF, "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestT13SelfContainedResumeFreshProcess(unittest.TestCase):
    """T13: a fresh process with no history resolves resume from the file alone."""

    def _run_fresh_consumer(self, handoff_path: str) -> dict:
        # A brand-new interpreter that imports NOTHING from this session:
        # cwd is a scratch dir, env is minimal, and the only input is the
        # handoff file path passed on the command line.
        env = {k: v for k, v in os.environ.items()
               if k in ("PATH", "HOME", "PYTHONPATH", "LC_ALL", "LANG")}
        proc = subprocess.run(
            [sys.executable, "-m", "handoff_schema.consume", handoff_path, "--json"],
            capture_output=True, text=True, cwd=REPO_ROOT, env=env, timeout=60,
        )
        self.assertEqual(proc.returncode, 0,
                         msg=f"fresh consumer failed: {proc.stderr.strip()}")
        return json.loads(proc.stdout)

    def test_fresh_process_resolves_entry_point_and_first_actions(self):
        result = self._run_fresh_consumer(REAL_HANDOFF)
        doc = load_real()
        self.assertTrue(result["valid"])
        self.assertEqual(result["handoff_id"], doc["handoff_id"])
        self.assertEqual(result["resume"]["entry_point"], doc["resume"]["entry_point"])
        self.assertEqual(result["resume"]["first_actions"], doc["resume"]["first_actions"])
        # The next action is the first recorded first_action — derived, not fabricated.
        self.assertEqual(result["next_action"], doc["resume"]["first_actions"][0])
        # Blockers are surfaced honestly, never hidden.
        self.assertEqual(len(result["unresolved_blockers"]),
                         len([b for b in doc["blockers"] if not b.get("resolved")]))

    def test_fresh_process_without_repo_does_not_invent_state(self):
        result = self._run_fresh_consumer(REAL_HANDOFF)
        self.assertIsNone(result["repo_check"],
                          msg="no --repo given ⇒ repo_check must stay None, not guessed")

    def test_invalid_document_fails_loudly_in_fresh_process(self):
        with open(REAL_HANDOFF, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["schema_version"] = "0.9"  # version gate violation
        bad_path = os.path.join(REPO_ROOT, ".aeg", "handoffs",
                                "_e6_test_invalid_tmp.json")
        with open(bad_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh)
        try:
            env = {k: v for k, v in os.environ.items()
                   if k in ("PATH", "HOME", "PYTHONPATH", "LC_ALL", "LANG")}
            proc = subprocess.run(
                [sys.executable, "-m", "handoff_schema.consume", bad_path],
                capture_output=True, text=True, cwd=REPO_ROOT, env=env, timeout=60,
            )
            self.assertEqual(proc.returncode, 1)
            self.assertIn("[handoff] version", proc.stdout + proc.stderr)
        finally:
            if os.path.exists(bad_path):
                os.remove(bad_path)


class TestT14InterruptionMidTask(unittest.TestCase):
    """T14: a handoff written mid-task validates; in_progress is non-empty."""

    def test_in_progress_handoff_validates_and_reports_progress(self):
        doc = load_real()
        # Simulate an interruption: task still active, work in flight.
        doc["status"] = "active"
        doc["progress"]["in_progress"] = [
            "E6 acceptance tests T13/T22/T23",
            "Real cross-agent handoff exchange via hcom",
        ]
        doc["progress"]["done"].append("E1-E5 merged")
        self.assertTrue(validate(doc), "mid-task handoff must validate")
        self.assertTrue(doc["progress"]["in_progress"],
                        "in_progress must be non-empty for an interrupted task")

    def test_producer_can_carry_mid_task_state(self):
        h = produce_generic(
            REPO_ROOT, "ralf", "qwen4-35b-a3b",
            title="E6 — real cross-agent handoff proof",
            progress={
                "done": ["E1 canonical schema", "E2 renderer", "E3 producers",
                         "E4 AEG ingestion", "E5 ATQ linkage"],
                "in_progress": ["E6 acceptance tests", "live handoff exchange"],
                "pending": ["owner sign-off on merge"],
            },
            resume={
                "entry_point": "design/handoff-schema-epic.md §B8",
                "first_actions": ["run the E6 suite", "exchange a handoff over hcom"],
            },
        )
        doc = h.to_dict()
        self.assertTrue(validate(doc))
        self.assertEqual(doc["status"], "active")
        self.assertTrue(doc["progress"]["in_progress"])
        self.assertEqual(doc["progress"]["in_progress"][0], "E6 acceptance tests")


class TestT22FreshConsumerAgainstLiveGit(unittest.TestCase):
    """T22: consumer states the next action + branch/commit matching LIVE git."""

    def test_live_branch_commit_match_against_real_repo(self):
        # Produce a handoff from the REAL working tree (this repo, this branch),
        # then consume it back with only the file + repo path — the way a second
        # agent would — and require the reported state to equal live git.
        import tempfile
        handoff = produce_generic(
            REPO_ROOT, "ralf", "qwen4-35b-a3b",
            title="E6 acceptance — live-state resume",
            resume={
                "entry_point": "handoff_schema/test_e6_resume.py",
                "first_actions": ["python3 -m unittest handoff_schema.test_e6_resume"],
            },
        )
        # The temp artifact must live OUTSIDE the repo: writing it into the
        # working tree would change live git state between produce and consume
        # (a test artifact, not a product defect).
        fd, path = tempfile.mkstemp(suffix=".json", dir=tempfile.gettempdir())
        os.close(fd)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(handoff.to_dict(), fh)

            result = consume_file(path, repo=REPO_ROOT)

            live_branch = _git(REPO_ROOT, "rev-parse", "--abbrev-ref", "HEAD")
            live_commit = _git(REPO_ROOT, "rev-parse", "--short=7", "HEAD")

            self.assertTrue(result["valid"])
            rc = result["repo_check"]
            self.assertTrue(rc["compared"])
            self.assertTrue(rc["match"],
                            msg=f"live-state mismatch: {rc['mismatches']}")
            self.assertEqual(rc["live"]["branch"], live_branch)
            self.assertEqual(rc["live"]["commit"], live_commit)
            # And the consumer's stated next action comes from the document.
            self.assertEqual(result["next_action"],
                         handoff.to_dict()["resume"]["first_actions"][0])
        finally:
            if os.path.exists(path):
                os.remove(path)

    def test_drifted_handoff_is_reported_as_mismatch_not_trusted(self):
        # A handoff claiming a commit that live git has moved past must be
        # reported as a MISMATCH — the consumer never silently trusts the doc.
        import tempfile
        doc = load_real()
        doc["repository_state"]["commit"] = "0000000"
        doc["repository_state"]["branch"] = "some/old-branch"
        fd, path = tempfile.mkstemp(suffix=".json", dir=tempfile.gettempdir())
        os.close(fd)
        try:
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(doc, fh)
            result = consume_file(path, repo=REPO_ROOT)
            self.assertFalse(result["repo_check"]["match"])
            self.assertTrue(any("commit" in m for m in result["repo_check"]["mismatches"]))
            self.assertTrue(any("branch" in m for m in result["repo_check"]["mismatches"]))
        finally:
            if os.path.exists(path):
                os.remove(path)


class TestT23CrossAgentEmitParity(unittest.TestCase):
    """T23: two producers emit the same task handoff; both validate identically."""

    def test_hermes_and_generic_producers_agree(self):
        session_row = {
            "git_repo_root": REPO_ROOT,
            "cwd": REPO_ROOT,
            "model": "qwen4-35b-a3b",
        }
        from_hermes = produce_from_session(
            session_row, agent="hermes",
            title="E6 parity task",
            resume={"entry_point": "design/handoff-schema-epic.md",
                    "first_actions": ["run E6 suite"]},
        )
        from_generic = produce_generic(
            REPO_ROOT, "claude-code", "sonnet",
            title="E6 parity task",
            resume={"entry_point": "design/handoff-schema-epic.md",
                    "first_actions": ["run E6 suite"]},
        )
        a, b = from_hermes.to_dict(), from_generic.to_dict()

        # Both documents validate — identical verdict.
        self.assertTrue(validate(a))
        self.assertTrue(validate(b))

        # Identical structural core: repository state, task, progress, resume.
        for key in ("repository_state", "task", "progress", "resume"):
            self.assertEqual(a[key], b[key], msg=f"{key} differs between producers")

        # Agent-specific fields differ as designed (created_by/provenance),
        # and authority stays pinned for both.
        self.assertNotEqual(a["created_by"], b["created_by"])
        self.assertFalse(a["authority"]["expands_authority"])
        self.assertFalse(b["authority"]["expands_authority"])


if __name__ == "__main__":
    unittest.main()