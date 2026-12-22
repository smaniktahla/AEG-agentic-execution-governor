"""Acceptance tests for the §7 item 3 handoff producers (epic E3).

Covers the E3 acceptance criteria from design/handoff-schema-epic.md:
- a handoff produced for the *same* repo/branch/commit validates identically
  regardless of which producer created it (agent-agnostic core)
- ``created_by`` always matches ``<agent>:<model>``

Run: python3 -m unittest handoff_schema.test_producers -v
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest

from handoff_schema.producers import (
    capture_repository_state,
    normalize_created_by,
    produce_from_session,
    produce_generic,
    session_hook_values,
)
from handoff_schema.validate import HandoffError, validate

_CREATED_BY_RE = re.compile(r"^[a-z][a-z0-9_-]*:[a-z0-9._-]+$")


def make_git_repo(root: str) -> str:
    """Create a minimal git repo on branch ``main`` with one commit; return its path."""
    subprocess.run(["git", "init", root], check=True, capture_output=True)
    subprocess.run(["git", "-C", root, "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", root, "config", "user.name", "Test"], check=True)
    with open(os.path.join(root, "README.md"), "w", encoding="utf-8") as fh:
        fh.write("# fixture\n")
    subprocess.run(["git", "-C", root, "add", "README.md"], check=True)
    subprocess.run(["git", "-C", root, "commit", "-m", "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", root, "branch", "-M", "main"], check=True, capture_output=True)
    return root


class TestNormalizeCreatedBy(unittest.TestCase):
    def test_display_model_lowercased(self):
        self.assertEqual(normalize_created_by("hermes", "Qwen4-35B-A3B"), "hermes:qwen4-35b-a3b")

    def test_simple_values(self):
        self.assertEqual(normalize_created_by("claude", "sonnet"), "claude:sonnet")
        self.assertEqual(normalize_created_by("codex", "gpt-5"), "codex:gpt-5")

    def test_result_matches_validator_regex(self):
        for agent, model in [("hermes", "Qwen4-35B-A3B"), ("ralf", "local"), ("antigravity", "gemini-3-pro")]:
            self.assertRegex(normalize_created_by(agent, model), _CREATED_BY_RE)

    def test_invalid_agent_raises(self):
        with self.assertRaises(ValueError):
            normalize_created_by("123", "model")  # must start with a letter


class TestAgentAgnosticCore(unittest.TestCase):
    """E3 core: same repo/branch/commit ⇒ identical, valid handoff from any producer."""

    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="e3repo-")
        self.repo = make_git_repo(self._tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", self._tmp], capture_output=True)

    def test_same_repo_validates_identically_across_producers(self):
        generic = produce_generic(self.repo, "ralf", "test-model", atq_id="abc12345")
        session = {
            "git_repo_root": self.repo,
            "cwd": self.repo,
            "model": "Test-Model",
            "git_branch": "main",
        }
        hermes = produce_from_session(session, agent="hermes")

        # Both validate.
        self.assertTrue(validate(generic.to_dict()))
        self.assertTrue(validate(hermes.to_dict()))

        # repository_state is identical (the agent-agnostic core).
        self.assertEqual(generic.to_dict()["repository_state"],
                         hermes.to_dict()["repository_state"])

    def test_core_documents_match_excluding_agent_fields(self):
        generic = produce_generic(self.repo, "ralf", "test-model")
        hermes = produce_from_session({"git_repo_root": self.repo, "model": "test-model"},
                                       agent="hermes")
        agent_specific = {"handoff_id", "created_at", "created_by", "provenance"}
        g = {k: v for k, v in generic.to_dict().items() if k not in agent_specific}
        h = {k: v for k, v in hermes.to_dict().items() if k not in agent_specific}
        self.assertEqual(g, h)

    def test_created_by_matches_agent_model(self):
        generic = produce_generic(self.repo, "ralf", "test-model")
        hermes = produce_from_session({"git_repo_root": self.repo, "model": "Qwen4-35B-A3B"},
                                       agent="hermes")
        self.assertRegex(generic.created_by, _CREATED_BY_RE)
        self.assertRegex(hermes.created_by, _CREATED_BY_RE)
        self.assertEqual(generic.created_by, "ralf:test-model")
        self.assertEqual(hermes.created_by, "hermes:qwen4-35b-a3b")


class TestHermesProducer(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="e3hermes-")
        self.repo = make_git_repo(self._tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", self._tmp], capture_output=True)

    def test_missing_repo_raises(self):
        with self.assertRaises(ValueError):
            produce_from_session({"cwd": None, "git_repo_root": None})

    def test_falls_back_to_cwd(self):
        handoff = produce_from_session({"cwd": self.repo, "model": "m"}, agent="hermes")
        self.assertEqual(handoff.repository_state.branch, "main")
        self.assertTrue(validate(handoff.to_dict()))

    def test_session_hook_values(self):
        handoff = produce_from_session({"git_repo_root": self.repo, "model": "m"})
        hooks = session_hook_values(handoff, platform="hermes")
        self.assertEqual(hooks["handoff_state"], handoff.handoff_id)
        self.assertEqual(hooks["handoff_platform"], "hermes")


class TestRepositoryStateCapture(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="e3state-")
        self.repo = make_git_repo(self._tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", self._tmp], capture_output=True)

    def test_clean_worktree(self):
        state = capture_repository_state(self.repo)
        self.assertEqual(state["worktree"], "clean")
        self.assertEqual(state["uncommitted_paths"], [])
        self.assertTrue(state["commit"])
        self.assertEqual(state["branch"], "main")

    def test_dirty_worktree_lists_paths(self):
        with open(os.path.join(self.repo, "untracked.txt"), "w", encoding="utf-8") as fh:
            fh.write("scratch\n")
        state = capture_repository_state(self.repo)
        self.assertEqual(state["worktree"], "dirty")
        self.assertIn("untracked.txt", state["uncommitted_paths"])


class TestAuthorityPin(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.mkdtemp(prefix="e3auth-")
        self.repo = make_git_repo(self._tmp)

    def tearDown(self):
        subprocess.run(["rm", "-rf", self._tmp], capture_output=True)

    def test_producer_cannot_expand_authority(self):
        handoff = produce_generic(self.repo, "ralf", "m",
                                   authority={"expands_authority": True, "scope": "anything"})
        self.assertFalse(handoff.authority.expands_authority)
        self.assertTrue(validate(handoff.to_dict()))


class TestProduceCli(unittest.TestCase):
    def test_cli_emits_valid_handoff(self):
        with tempfile.TemporaryDirectory(prefix="e3cli-") as tmp:
            repo = make_git_repo(os.path.join(tmp, "repo"))
            out = os.path.join(tmp, "handoff.json")
            proc = subprocess.run(
                ["python3", "-m", "handoff_schema.produce",
                 "--repo", repo, "--out", out, "--atq-id", "deadbeef",
                 "--agent", "ralf", "--model", "test-model"],
                capture_output=True, text=True, cwd=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(out, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
            self.assertTrue(validate(doc))
            self.assertRegex(doc["created_by"], _CREATED_BY_RE)
            self.assertEqual(doc["task"]["atq_id"], "deadbeef")


if __name__ == "__main__":
    unittest.main()