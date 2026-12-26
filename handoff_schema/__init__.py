"""Durable cross-agent handoff schema (§7 item 3).

Agent-agnostic, versioned, deterministically-validatable handoff artifact that lets
any qualified agent (Hermes, Claude Code, Codex, Antigravity) resume, continue, or
reassign an in-flight task without the original conversation history.

See design/handoff-schema.md for the schema and design/handoff-schema-epic.md for the
implementation epic + acceptance tests.
"""
from .schema import (  # noqa: F401
    BLOCKER_GATE_VALUES,
    CONFIDENCE_VALUES,
    REQUIRED_TOP_FIELDS,
    STATUS_VALUES,
    WORKTREE_VALUES,
    Authority,
    Assumption,
    Blocker,
    Claim,
    Decision,
    Epistemics,
    Handoff,
    Provenance,
    Progress,
    RepositoryState,
    Resume,
    Task,
    VerifiedFact,
    canonical_json,
)
from .render import render, render_file  # noqa: F401
from .atq_link import (  # noqa: F401
    ENRICHABLE_FIELDS,
    enrich_handoff,
    enrichable_fields,
    fetch_atq_task,
    normalize_atq_record,
    resolve_and_enrich,
)
from .reassign import (  # noqa: F401
    agent_of,
    make_marker,
    make_reassignment,
    parse_marker,
    requires_owner_approval,
    reassignment_gating_errors,
    reassignment_is_authorized,
)
from .validate import (  # noqa: F401
    SCHEMA_VERSION,
    SUPPORTED_VERSIONS,
    HandoffError,
    load,
    main,
    validate,
    validate_directory,
    validate_file,
    validate_set,
)
from .consume import (  # noqa: F401
    EXIT_DRIFT,
    EXIT_INVALID,
    EXIT_OK,
    consume_file,
)

__all__ = [
    # schema (typed structure + constants)
    "Authority",
    "Assumption",
    "Blocker",
    "BLOCKER_GATE_VALUES",
    "Claim",
    "CONFIDENCE_VALUES",
    "Decision",
    "Epistemics",
    "Handoff",
    "Provenance",
    "Progress",
    "RepositoryState",
    "REQUIRED_TOP_FIELDS",
    "Resume",
    "STATUS_VALUES",
    "Task",
    "VerifiedFact",
    "WORKTREE_VALUES",
    "canonical_json",
    # validate (rules)
    "SCHEMA_VERSION",
    "SUPPORTED_VERSIONS",
    "HandoffError",
    "load",
    "main",
    "validate",
    "validate_directory",
    "validate_file",
    "validate_set",
    # consume (E6 fresh-process resume)
    "EXIT_DRIFT",
    "EXIT_INVALID",
    "EXIT_OK",
    "consume_file",
    # render (human-readable projection)
    "render",
    "render_file",
    # atq_link (read-only ATQ resolution/enrichment)
    "ENRICHABLE_FIELDS",
    "enrich_handoff",
    "enrichable_fields",
    "fetch_atq_task",
    "normalize_atq_record",
    "resolve_and_enrich",
    # reassign (gated reassignment)
    "agent_of",
    "make_marker",
    "make_reassignment",
    "parse_marker",
    "requires_owner_approval",
    "reassignment_gating_errors",
    "reassignment_is_authorized",
]