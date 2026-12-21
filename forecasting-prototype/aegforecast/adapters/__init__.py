"""AEG telemetry adapters — read-only sources mapped to the Observation schema.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Every adapter:
- declares capabilities explicitly (supports("observation:..."/"control:..."));
- is read-only (control_actions empty; supports("control:*") is False);
- never zero-fills missing data (None => no observation / UNKNOWN window);
- never extracts credentials or calls commercial APIs.

Verified sources (Phase B): Codex rollout JSONL (live rate_limits), Claude
Code session JSONL (usage + quota type/reset), Hermes state.db (per-model
usage). Antigravity confirmed NOT a token source (negative finding).
"""

from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter
from .claude_jsonl import ClaudeJsonlAdapter
from .codex_jsonl import CodexJsonlAdapter
from .hermes_state import HermesStateAdapter

__all__ = [
    "AdapterCapabilities", "AdapterResult", "TelemetryAdapter",
    "ClaudeJsonlAdapter", "CodexJsonlAdapter", "HermesStateAdapter",
]