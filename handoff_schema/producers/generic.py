"""Generic handoff producer — the agent-agnostic path.

Used by Claude Code / Codex / Antigravity (and any agent that can supply a repo
path, an optional ATQ task id, and explicit epistemic inputs). Emits the same
canonical JSON the Hermes producer does; the only agent-specific fields are
``created_by`` and ``provenance``.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from ..schema import Handoff
from .core import assemble_handoff, capture_repository_state, normalize_created_by


def produce_generic(
    repo: str,
    agent: str,
    model: str,
    *,
    atq_id: Optional[str] = None,
    title: str = "",
    objective: str = "",
    kind: Optional[str] = None,
    repository_state: Optional[Dict[str, Any]] = None,
    progress: Optional[Dict[str, List[str]]] = None,
    epistemics: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    open_questions: Optional[List[str]] = None,
    blockers: Optional[List[Dict[str, Any]]] = None,
    acceptance_criteria: Optional[List[str]] = None,
    resume: Optional[Dict[str, Any]] = None,
    authority: Optional[Dict[str, Any]] = None,
    provenance: Optional[Dict[str, str]] = None,
    handoff_id: Optional[str] = None,
    created_at: Optional[str] = None,
    supersedes: Optional[str] = None,
    status: str = "active",
) -> Handoff:
    """Build a handoff from *repo* + explicit inputs.

    ``repository_state`` is captured live from *repo* unless explicitly supplied,
    so two producers pointed at the same repo emit identical state (E3 core).
    """
    if repository_state is None:
        repository_state = capture_repository_state(repo)

    task = {
        "atq_id": atq_id,
        "title": title,
        "objective": objective,
        "repo": _repo_slug(repo),
        "kind": kind,
    }

    return assemble_handoff(
        created_by=normalize_created_by(agent, model),
        repository_state=repository_state,
        handoff_id=handoff_id,
        created_at=created_at,
        supersedes=supersedes,
        status=status,
        task=task,
        progress=progress,
        epistemics=epistemics,
        open_questions=open_questions,
        blockers=blockers,
        acceptance_criteria=acceptance_criteria,
        resume=resume,
        authority=authority,
        provenance=provenance or {
            "author_label": f"Author: {agent} ({model})",
            "marker": "",
        },
    )


def _repo_slug(repo: str) -> Optional[str]:
    """Best-effort ``owner/repo`` from a local path; None if not derivable."""
    import os
    path = os.path.abspath(repo)
    parts = [p for p in path.split(os.sep) if p]
    # Common layouts: .../work/<owner>/<repo> or .../<repo>
    if len(parts) >= 2:
        return f"{parts[-2]}/{parts[-1]}"
    return parts[-1] if parts else None