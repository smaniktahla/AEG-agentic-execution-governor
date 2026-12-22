"""Hermes handoff producer — builds a handoff from a Hermes ``sessions`` row.

Read-only mapping: the producer reads the session row's ``git_repo_root``/``cwd``/
``model``/``git_branch`` and emits the same canonical document the generic
producer does, so the agent-agnostic core holds (E3). It deliberately does **not**
write to Hermes's ``state.db``; instead ``session_hook_values()`` returns the
``handoff_state``/``handoff_platform`` values for the owning (Hermes) side to
persist into ``sessions`` when that session is the handoff carrier.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from ..schema import Handoff
from .core import normalize_created_by
from .generic import produce_generic


def produce_from_session(
    session: Dict[str, Any],
    *,
    agent: str = "hermes",
    model: Optional[str] = None,
    **overrides: Any,
) -> Handoff:
    """Build a handoff from a Hermes ``sessions`` row (dict of column → value).

    ``git_repo_root`` (falling back to ``cwd``) supplies the repository whose live
    git state is captured; ``model`` supplies the ``created_by`` model segment.
    Any handoff field may be overridden via *overrides* (passed through to the
    generic producer).
    """
    repo = session.get("git_repo_root") or session.get("cwd")
    if not repo:
        raise ValueError("session row has neither git_repo_root nor cwd")

    resolved_model = model if model is not None else (session.get("model") or "unknown")

    # Reuse the generic producer so the document core is byte-identical for the
    # same repo — only created_by/provenance differ per agent (E3 core).
    return produce_generic(repo, agent, resolved_model, **overrides)


def session_hook_values(handoff: Handoff, platform: str = "hermes") -> Dict[str, str]:
    """Return the ``sessions`` hook values for a Hermes-carried handoff.

    These are the values a Hermes session would write into its own
    ``handoff_state`` / ``handoff_platform`` columns. The producer never performs
    that write (read-only on source systems); this is the data the carrier uses.
    """
    return {
        "handoff_state": handoff.handoff_id,
        "handoff_platform": platform,
    }