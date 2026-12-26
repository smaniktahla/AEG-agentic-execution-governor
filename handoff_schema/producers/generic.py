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
    repo_slug: Optional[str] = None,
) -> Handoff:
    """Build a handoff from *repo* + explicit inputs.

    ``repository_state`` is captured live from *repo* unless explicitly supplied,
    so two producers pointed at the same repo emit identical state (E3 core).
    ``repo_slug`` overrides the origin-derived ``task.repo`` (H7): pass None to
    keep the honest origin-derived value (or None when no origin exists).
    """
    if repository_state is None:
        repository_state = capture_repository_state(repo)

    task = {
        "atq_id": atq_id,
        "title": title,
        "objective": objective,
        "repo": repo_slug if repo_slug is not None else _repo_slug(repo),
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
    """Derive ``owner/repo`` from the repository's ORIGIN remote.

    H7: never fabricate a slug from parent directory names (that produced bogus
    values like ``aeg/AEG-agentic-execution-governor`` on AI2 and silently blocked
    ``--enrich`` from filling the real ATQ repo). Parse ``git remote get-url origin``
    (https and ssh forms); return None when no origin or it is unparseable, so
    ``task.repo`` stays an honest unknown and ``--enrich`` can fill it.
    """
    import re
    import subprocess
    try:
        url = subprocess.run(
            ["git", "-C", repo, "remote", "get-url", "origin"],
            capture_output=True, text=True, check=True, timeout=30,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None
    # https://github.com/owner/repo(.git)  |  git@github.com:owner/repo(.git)
    m = re.search(r"(?:https?://[^/]+/|[^@]+@[^:]+:)([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?:[/?#].*)?$", url)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}"