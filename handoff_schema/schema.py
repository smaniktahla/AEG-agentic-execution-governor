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
from typing import Any, Optional, Union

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
    # Design §3: "number or URL, if one exists" — a PR number (int) or a URL
    # (str). Keep permissive; the validator does not constrain this field.
    pr: Optional[Union[int, str]] = None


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

        H6.2: the same unknown-key filtering applies to ``epistemics.*`` entries
        and ``blockers`` — a stray key (e.g. ``by``/``confidence`` on an
        assumption) must never crash construction with TypeError; it is dropped
        here and judged (if it matters) by the validator. ``None`` epistemic
        lists are tolerated as empty.
        """
        def _nested(key: str, target_cls):
            raw = d.get(key)
            if not isinstance(raw, dict):
                return target_cls()
            return target_cls(**{k: v for k, v in raw.items()
                                 if k in {f.name for f in fields(target_cls)}})

        def _entries(raw: Any, target_cls):
            """Filter unknown keys per entry; tolerate None/empty lists."""
            if not isinstance(raw, list):
                return []
            out = []
            for item in raw:
                if not isinstance(item, dict):
                    continue
                allowed = {f.name for f in fields(target_cls)}
                out.append(target_cls(**{k: v for k, v in item.items() if k in allowed}))
            return out

        ep = d.get("epistemics") or {}
        if not isinstance(ep, dict):
            ep = {}
        epistemics = Epistemics(
            verified=_entries(ep.get("verified"), VerifiedFact),
            claimed=_entries(ep.get("claimed"), Claim),
            decisions=_entries(ep.get("decisions"), Decision),
            assumptions=_entries(ep.get("assumptions"), Assumption),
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
            blockers=_entries(d.get("blockers"), Blocker),
            acceptance_criteria=list(d.get("acceptance_criteria", []) or []),
            resume=_nested("resume", Resume),
            authority=_nested("authority", Authority),
            provenance=_nested("provenance", Provenance),
        )


def canonical_json(obj: Any) -> str:
    """Deterministic JSON text (sorted keys, no trailing whitespace) for hashing."""
    import json
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)