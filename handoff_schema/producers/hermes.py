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

    The session row's ``git_branch`` is a *claim about* the checkout, not the
    capture: live git state is always authoritative (E3 core). When the recorded
    branch disagrees with the live capture, the mismatch is surfaced as an honest
    open_question rather than silently overwriting the captured truth (M3).
    """
    repo = session.get("git_repo_root") or session.get("cwd")
    if not repo:
        raise ValueError("session row has neither git_repo_root nor cwd")

    resolved_model = model if model is not None else (session.get("model") or "unknown")

    # Reuse the generic producer so the document core is byte-identical for the
    # same repo — only created_by/provenance differ per agent (E3 core).
    handoff = produce_generic(repo, agent, resolved_model, **overrides)

    recorded_branch = session.get("git_branch")
    live_branch = handoff.repository_state.branch
    if recorded_branch and live_branch and recorded_branch != live_branch:
        handoff.open_questions.append(
            f"sessions.git_branch recorded {recorded_branch!r} but live capture "
            f"shows {live_branch!r} — verify the checkout before resuming"
        )

    return handoff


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