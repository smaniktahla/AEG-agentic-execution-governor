"""Producer adapters for the §7 item 3 handoff schema (epic E3).

Producers build a schema-valid handoff from an agent-specific source, but all of
them funnel through ``core`` so the emitted *document* is agent-agnostic:

- ``generic`` — a repo path + ATQ task id + explicit epistemic inputs. This is
  what Claude Code / Codex / Antigravity use (they emit the same canonical JSON,
  optionally via their existing ATQ hooks).
- ``hermes`` — a Hermes ``sessions`` row (read-only mapping of
  ``git_branch``/``git_repo_root``/``cwd``/``model``).

Acceptance (E3): a handoff produced for the *same* repo/branch/commit validates
identically regardless of which producer created it, and ``created_by`` always
matches ``<agent>:<model>``.
"""
from .core import (  # noqa: F401
    assemble_handoff,
    capture_repository_state,
    new_handoff_id,
    normalize_created_by,
    utc_now_iso,
)
from .generic import produce_generic  # noqa: F401
from .hermes import produce_from_session, session_hook_values  # noqa: F401

__all__ = [
    "assemble_handoff",
    "capture_repository_state",
    "new_handoff_id",
    "normalize_created_by",
    "utc_now_iso",
    "produce_generic",
    "produce_from_session",
    "session_hook_values",
]