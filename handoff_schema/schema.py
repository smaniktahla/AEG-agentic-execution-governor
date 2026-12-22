"""Canonical typed schema for the §7 item 3 handoff document (v1.0).

Single source of truth for the document structure: the version constant, the
required top-level fields, the enumerated values, and a typed dataclass
representation with lossless ``from_dict``/``to_dict`` round-tripping.

This module deliberately performs **no rule validation** — that stays in
``validate.py`` (a pure, deterministic function). Here we only describe the
shape, so producers (epic E3) and renderers (epic E2) can build/inspect typed
handoff objects without hand-rolling dicts.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from typing import Any, Optional

SCHEMA_VERSION = "1.0"
SUPPORTED_VERSIONS = frozenset({"1.0"})

# Required top-level keys (rule 2 in design/handoff-schema.md §5).
REQUIRED_TOP_FIELDS = frozenset({
    "schema_version", "handoff_id", "created_at", "created_by", "supersedes",
    "status", "task", "repository_state", "progress", "epistemics",
    "open_questions", "blockers", "acceptance_criteria", "resume", "authority",
    "provenance",
})

# Enumerated values (rules 5, 9; status/confidence are descriptive).
WORKTREE_VALUES = frozenset({"clean", "dirty"})
BLOCKER_GATE_VALUES = frozenset({"owner", "agent", "external"})
STATUS_VALUES = frozenset({"active", "superseded", "closed"})
CONFIDENCE_VALUES = frozenset({"low", "medium", "high"})


@dataclass
class Task:
    atq_id: Optional[str] = None
    title: str = ""
    objective: str = ""
    repo: Optional[str] = None
    kind: Optional[str] = None


@dataclass
class RepositoryState:
    branch: str = ""
    commit: str = ""
    base_commit: Optional[str] = None
    worktree: str = "clean"
    uncommitted_paths: list[str] = field(default_factory=list)
    pr: Optional[str] = None


@dataclass
class Progress:
    done: list[str] = field(default_factory=list)
    in_progress: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)


@dataclass
class VerifiedFact:
    claim: str = ""
    evidence: str = ""
    verified_at: Optional[str] = None


@dataclass
class Claim:
    claim: str = ""
    by: str = ""
    confidence: str = "medium"
    verified_at: Optional[str] = None


@dataclass
class Decision:
    decision: str = ""
    by: str = ""
    rationale: str = ""
    at: Optional[str] = None


@dataclass
class Assumption:
    assumption: str = ""
    status: str = "needs_validation"
    validation_path: Optional[str] = None


@dataclass
class Epistemics:
    verified: list[VerifiedFact] = field(default_factory=list)
    claimed: list[Claim] = field(default_factory=list)
    decisions: list[Decision] = field(default_factory=list)
    assumptions: list[Assumption] = field(default_factory=list)


@dataclass
class Blocker:
    reason: str = ""
    gate: str = "owner"
    resolved: bool = False


@dataclass
class Resume:
    entry_point: str = ""
    first_actions: list[str] = field(default_factory=list)


@dataclass
class Authority:
    scope: str = ""
    carried_from: str = ""
    expands_authority: bool = False
    stop_directives: list[str] = field(default_factory=list)


@dataclass
class Provenance:
    author_label: str = ""
    marker: str = ""


@dataclass
class Handoff:
    schema_version: str = SCHEMA_VERSION
    handoff_id: str = ""
    created_at: str = ""
    created_by: str = ""
    supersedes: Optional[str] = None
    status: str = "active"
    task: Task = field(default_factory=Task)
    repository_state: RepositoryState = field(default_factory=RepositoryState)
    progress: Progress = field(default_factory=Progress)
    epistemics: Epistemics = field(default_factory=Epistemics)
    open_questions: list[str] = field(default_factory=list)
    blockers: list[Blocker] = field(default_factory=list)
    acceptance_criteria: list[str] = field(default_factory=list)
    resume: Resume = field(default_factory=Resume)
    authority: Authority = field(default_factory=Authority)
    provenance: Provenance = field(default_factory=Provenance)

    def to_dict(self) -> dict:
        """Canonical dict form (field order preserved for deterministic hashing)."""
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Handoff":
        """Build a typed Handoff from a parsed JSON object.

        Unknown top-level keys are ignored (forward-compat); the validator is the
        authority on whether the document is well-formed. Nested objects are
        reconstructed field-by-field, skipping keys absent from the source so
        dataclass defaults apply cleanly.
        """
        def _nested(key: str, target_cls):
            raw = d.get(key)
            if not isinstance(raw, dict):
                return target_cls()
            return target_cls(**{k: v for k, v in raw.items()
                                 if k in {f.name for f in fields(target_cls)}})

        ep = d.get("epistemics", {}) or {}
        epistemics = Epistemics(
            verified=[VerifiedFact(**v) for v in ep.get("verified", []) if isinstance(v, dict)],
            claimed=[Claim(**c) for c in ep.get("claimed", []) if isinstance(c, dict)],
            decisions=[Decision(**x) for x in ep.get("decisions", []) if isinstance(x, dict)],
            assumptions=[Assumption(**a) for a in ep.get("assumptions", []) if isinstance(a, dict)],
        )
        return cls(
            schema_version=d.get("schema_version", SCHEMA_VERSION),
            handoff_id=d.get("handoff_id", ""),
            created_at=d.get("created_at", ""),
            created_by=d.get("created_by", ""),
            supersedes=d.get("supersedes"),
            status=d.get("status", "active"),
            task=_nested("task", Task),
            repository_state=_nested("repository_state", RepositoryState),
            progress=_nested("progress", Progress),
            epistemics=epistemics,
            open_questions=list(d.get("open_questions", []) or []),
            blockers=[Blocker(**b) for b in d.get("blockers", []) if isinstance(b, dict)],
            acceptance_criteria=list(d.get("acceptance_criteria", []) or []),
            resume=_nested("resume", Resume),
            authority=_nested("authority", Authority),
            provenance=_nested("provenance", Provenance),
        )


def canonical_json(obj: Any) -> str:
    """Deterministic JSON text (sorted keys, no trailing whitespace) for hashing."""
    import json
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)