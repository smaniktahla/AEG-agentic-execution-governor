"""Durable cross-agent handoff schema (§7 item 3).

Agent-agnostic, versioned, deterministically-validatable handoff artifact that lets
any qualified agent (Hermes, Claude Code, Codex, Antigravity) resume, continue, or
reassign an in-flight task without the original conversation history.

See design/handoff-schema.md for the schema and design/handoff-schema-epic.md for the
implementation epic + acceptance tests.
"""
from .validate import (  # noqa: F401
    SCHEMA_VERSION,
    SUPPORTED_VERSIONS,
    HandoffError,
    load,
    main,
    validate,
    validate_file,
)

__all__ = [
    "SCHEMA_VERSION",
    "SUPPORTED_VERSIONS",
    "HandoffError",
    "load",
    "main",
    "validate",
    "validate_file",
]