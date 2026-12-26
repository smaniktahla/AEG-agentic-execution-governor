"""Agent-agnostic core shared by every handoff producer (epic E3).

The point of this module is that the *document* a producer emits does not depend
on which agent produced it. Both ``hermes.py`` and ``generic.py`` (and any future
producer) funnel through the same helpers here, so a handoff for the same
repo/branch/commit validates identically no matter who wrote it — the only
agent-specific fields are ``created_by`` and ``provenance``.

Everything here is deterministic given its inputs and performs **no writes** to
any source system (ATQ, tasks.db, state.db). Git access is read-only.
"""
from __future__ import annotations

import re
import secrets
import subprocess
from dataclasses import fields
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from ..schema import (
    Assumption,
    Authority,
    Blocker,
    Claim,
    Decision,
    Epistemics,
    Handoff,
    Progress,
    Provenance,
    RepositoryState,
    Resume,
    Task,
    VerifiedFact,
)

# <agent>:<model> — must match validate.py's _CREATED_BY_RE.
_CREATED_BY_RE = re.compile(r"^[a-z][a-z0-9_-]*:[a-z0-9._-]+$")


def new_handoff_id() -> str:
    """8-hex identity (matches validate.py rule 3)."""
    return secrets.token_hex(4)


def utc_now_iso() -> str:
    """Second-resolution UTC timestamp, e.g. 2026-12-22T20:31:00Z."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_created_by(agent: str, model: str) -> str:
    """Coerce ``<agent>:<model>`` into the validator's required shape.

    Agents/models are lower-cased and stray characters collapsed so that even a
    display-style model (``Qwen4-35B-A3B``) yields a conformant id
    (``qwen4-35b-a3b``). Raises ValueError if the result still can't match.
    """
    def _slug(value: str, allowed: str) -> str:
        value = re.sub(rf"[^{allowed}]", "-", value.strip().lower())
        value = re.sub(r"-{2,}", "-", value).strip("-")
        return value

    agent_slug = _slug(agent, "a-z0-9_-")
    model_slug = _slug(model, "a-z0-9._-")
    if not agent_slug or not re.match(r"^[a-z]", agent_slug):
        raise ValueError(f"agent {agent!r} cannot form a valid <agent>:<model> id")
    if not model_slug:
        raise ValueError(f"model {model!r} cannot form a valid <agent>:<model> id")
    created_by = f"{agent_slug}:{model_slug}"
    if not _CREATED_BY_RE.match(created_by):
        raise ValueError(f"created_by {created_by!r} does not match <agent>:<model>")
    return created_by


def _git(repo: str, *args: str) -> str:
    """Read-only git call; returns stripped stdout ('' on any failure)."""
    try:
        proc = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return proc.stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return ""


def _git_raw(repo: str, *args: str) -> str:
    """Read-only git call returning RAW stdout — no leading-whitespace strip.

    ``git status --porcelain`` encodes an unstaged tracked modification as
    ``' M path'`` (a leading space is semantically part of the XY status). A
    blanket ``.strip()`` eats that leading space and shifts every later
    ``line[3:]`` slice by one character, corrupting the first path. Callers
    that parse porcelain MUST use this raw variant.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", repo, *args],
            capture_output=True, text=True, check=True, timeout=30,
        )
        return proc.stdout
    except (subprocess.SubprocessError, OSError):
        return ""


def _short(commit: str, length: int = 7) -> str:
    """Truncate a full SHA to *length* chars ('' stays '')."""
    return commit[:length] if commit else ""


def capture_repository_state(repo: str) -> Dict[str, Any]:
    """Read live git state for *repo* into a ``repository_state`` dict.

    Read-only: branch/commit/base_commit/worktree/uncommitted_paths. Determinism
    comes from reading the same repo the same way, so two producers pointed at the
    same repo emit byte-identical state. All SHAs are normalized to 7 chars so
    ``commit`` and ``base_commit`` are comparable (M2). Porcelain parsing uses the
    raw (non-stripping) git call so a leading-space status prefix is preserved
    (H3).
    """
    branch = _git(repo, "rev-parse", "--abbrev-ref", "HEAD")
    commit = _git(repo, "rev-parse", "--short=7", "HEAD")
    base_full = (_git(repo, "merge-base", "HEAD", "main")
                 or _git(repo, "merge-base", "HEAD", "origin/main"))
    base = _short(base_full, 7) or None
    porcelain = _git_raw(repo, "status", "--porcelain")
    paths: List[str] = []
    worktree = "clean"
    if porcelain:
        worktree = "dirty"
        for line in porcelain.splitlines():
            if not line:
                continue
            # porcelain v1: 'XY<space>path' (rename/copy may carry ' -> ')
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ")[-1]
            paths.append(path)
    return {
        "branch": branch,
        "commit": commit,
        "base_commit": base,
        "worktree": worktree,
        "uncommitted_paths": paths,
        "pr": None,
    }


def _build_epistemics(ep: Dict[str, List[Dict[str, Any]]]) -> Epistemics:
    """Build Epistemics from producer-supplied dicts, filtering unknown keys.

    H6.2: never pass raw ``**kwargs`` — a stray key in a producer-supplied entry
    must degrade to the dataclass default rather than crash construction.
    """
    def _entries(raw: Any, target_cls):
        if not isinstance(raw, list):
            return []
        allowed = {f.name for f in fields(target_cls)}
        return [target_cls(**{k: v for k, v in item.items() if k in allowed})
                for item in raw if isinstance(item, dict)]

    return Epistemics(
        verified=_entries(ep.get("verified"), VerifiedFact),
        claimed=_entries(ep.get("claimed"), Claim),
        decisions=_entries(ep.get("decisions"), Decision),
        assumptions=_entries(ep.get("assumptions"), Assumption),
    )


def assemble_handoff(
    *,
    created_by: str,
    repository_state: Dict[str, Any],
    handoff_id: Optional[str] = None,
    created_at: Optional[str] = None,
    supersedes: Optional[str] = None,
    status: str = "active",
    task: Optional[Dict[str, Any]] = None,
    progress: Optional[Dict[str, List[str]]] = None,
    epistemics: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    open_questions: Optional[List[str]] = None,
    blockers: Optional[List[Dict[str, Any]]] = None,
    acceptance_criteria: Optional[List[str]] = None,
    resume: Optional[Dict[str, Any]] = None,
    authority: Optional[Dict[str, Any]] = None,
    provenance: Optional[Dict[str, str]] = None,
) -> Handoff:
    """Assemble a typed ``Handoff`` from producer-supplied parts.

    Defaults are honest empties (never fabricated). ``authority`` always pins
    ``expands_authority=False`` — a producer can never expand authority.
    """
    authority = dict(authority or {})
    authority["expands_authority"] = False  # hard pin, never overridable here

    return Handoff(
        handoff_id=handoff_id or new_handoff_id(),
        created_at=created_at or utc_now_iso(),
        created_by=created_by,
        supersedes=supersedes,
        status=status,
        task=Task(**(task or {})),
        repository_state=RepositoryState(**repository_state),
        progress=Progress(**(progress or {"done": [], "in_progress": [], "pending": []})),
        epistemics=_build_epistemics(epistemics or {}),
        open_questions=list(open_questions or []),
        blockers=[Blocker(**b) for b in (blockers or [])],
        acceptance_criteria=list(acceptance_criteria or []),
        resume=Resume(**(resume or {"entry_point": "", "first_actions": []})),
        authority=Authority(**authority),
        provenance=Provenance(**(provenance or {"author_label": "", "marker": ""})),
    )