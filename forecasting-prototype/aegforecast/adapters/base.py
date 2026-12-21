"""AEG telemetry adapter base — capability declarations and result containers.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype (adapter layer, Phase B->C bridge).

Per the AEG brief: a provider adapter must explicitly declare which
observation and control capabilities it supports, and unsupported
capabilities must not be represented as functional. All current adapters
are READ-ONLY: control_actions is empty and supports("control:*") is False.
No adapter extracts credentials, calls commercial APIs, or writes state.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..types import Observation, QuotaWindow

# Canonical observation capability names (extend deliberately).
OBSERVATION_FIELDS = frozenset({
    "tokens.input", "tokens.output", "tokens.cache_read", "tokens.cache_write",
    "tokens.reasoning", "tokens.total", "tokens.api_calls",
    "quota.used_percent", "quota.window_minutes", "quota.reset_at",
    "model.context_window", "context.used", "session.active",
})


@dataclass(frozen=True)
class AdapterCapabilities:
    """What an adapter can and cannot do. `supports` is the only gate."""

    name: str
    observation_fields: frozenset[str]
    control_actions: frozenset[str]
    sources: tuple[str, ...]

    def supports(self, capability: str) -> bool:
        kind, _, field_name = capability.partition(":")
        if kind == "observation":
            return field_name in self.observation_fields
        if kind == "control":
            return field_name in self.control_actions
        return False


@dataclass
class AdapterResult:
    """Collected observations + quota windows + honest error list.

    Missing sources produce errors entries; they never produce zero-valued
    observations. `cursors` carries incremental-ingestion cursors (e.g.
    SQLite rowids) so the next run resumes instead of rescanning.
    """

    observations: list[Observation] = field(default_factory=list)
    windows: list[QuotaWindow] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    collected_at: float = 0.0
    cursors: dict[str, int] = field(default_factory=dict)

    def observations_for(self, field_name: str) -> list[Observation]:
        return [o for o in self.observations if o.field == field_name]

    def errors_or_empty(self) -> bool:
        return not self.errors


class TelemetryAdapter:
    """Minimal protocol: declare capabilities, collect read-only."""

    capabilities: AdapterCapabilities

    def collect(self, now: float) -> AdapterResult:
        raise NotImplementedError