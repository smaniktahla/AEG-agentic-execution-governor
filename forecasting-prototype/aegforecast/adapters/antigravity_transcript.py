"""Antigravity CLI transcript adapter — read-only telemetry from AI2.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype. Source verified 2026-12-21 — see
`research/antigravity-telemetry-investigation.md`, which CORRECTS Phase B's
negative finding ("Antigravity is NOT a token source"). Phase B inspected only
the SQLite conversation stores; it never parsed the CLI transcripts.

Source: ~/.gemini/antigravity-cli/brain/<conv-id>/.system_generated/logs/
transcript.jsonl
- Per-step JSON records. Token-bearing records (type=PLANNER_RESPONSE) carry
  `model`, `input_tokens`, `cache_read_tokens`, `output_tokens`, `created_at`.
- Multi-model: Antigravity routes to Gemini AND Claude models, so this adapter
  is keyed by AGENT (source prefix "antigravity") with the model as the source
  suffix. It will NOT double-count against a separate Claude Code source,
  because attribution parses source as "<agent>:<model>".

Honest gaps (investigation 2026-12-21) — represented as UNKNOWN/absent, never
zero-filled or fabricated:
- NO quota windows: Antigravity logs no used_percent/resets_at anywhere. This
  adapter emits observations only; exhaustion windows stay sourced from
  Codex/Hermes.
- No cache_write_tokens / reasoning_tokens (only cache_read exists).
- `created_at` is ISO-8601 with a Z suffix; converted via iso_to_epoch.
- conversation_id and step status are NOT captured: the Observation schema has
  no tag/metadata field and `source` must remain "<agent>:<model>" for the
  attribution parser. Recorded here as a future schema enhancement rather than
  smuggled into the source string.
"""

from __future__ import annotations

import json
import os

from ..types import Availability, Observation
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter
from .codex_jsonl import iso_to_epoch


# Antigravity transcript field -> canonical observation field.
# Only cache_read exists in the source; cache_write/reasoning are absent.
_ANTIGRAVITY_TOKEN_MAP = {
    "input_tokens": "tokens.input",
    "cache_read_tokens": "tokens.cache_read",
    "output_tokens": "tokens.output",
}


class AntigravityTranscriptAdapter(TelemetryAdapter):
    """Scans Antigravity CLI transcripts under brain_root.

    Matches ``<brain_root>/**/transcript.jsonl`` via hidden-directory-aware
    discovery (collector.ingest.discover_jsonl_files), which finds
    ``brain/<conv-id>/.system_generated/logs/transcript.jsonl`` — a path
    glob's ``**`` would silently skip because of the dot-directory.
    """

    def __init__(self, brain_root: str, max_files: int = 500):
        self.brain_root = brain_root
        self.max_files = max_files
        # Relative glob pattern. Discovery is hidden-directory-aware (see
        # collector.ingest.discover_jsonl_files) because the transcripts
        # live under a dot-directory (.system_generated) that glob's ** skips.
        self._pattern = "**/transcript.jsonl"
        self.capabilities = AdapterCapabilities(
            name="antigravity",
            observation_fields=frozenset({
                "tokens.input", "tokens.cache_read", "tokens.output",
            }),
            control_actions=frozenset(),  # read-only
            sources=(os.path.join(brain_root, "*", ".system_generated",
                                   "logs", "transcript.jsonl"),),
        )

    def collect(self, now: float) -> AdapterResult:
        result = AdapterResult(collected_at=now)
        # Lazy import avoids a module-load cycle between the adapters and the
        # collector package; discovery is hidden-directory-aware.
        from ..collector.ingest import discover_jsonl_files
        files = discover_jsonl_files(self.brain_root, self._pattern)
        if not files:
            result.errors.append(
                f"no transcript.jsonl files under {self.brain_root}")
            return result
        for path in files[-self.max_files:]:
            self._collect_file(path, now, result)
        return result

    def _collect_file(self, path: str, now: float, result: AdapterResult) -> None:
        try:
            with open(path, errors="ignore") as stream:
                lines = stream.readlines()
        except OSError as exc:
            result.errors.append(f"{path}: {exc}")
            return
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue  # malformed line skipped, never crash
            self.process_record(record, now, result)

    def process_record(self, record: dict, now: float,
                       result: AdapterResult) -> None:
        """Public per-record entry point for incremental collectors.

        Emits an observation per present token field; records without any
        token field (USER_INPUT, SYSTEM_MESSAGE, etc.) yield nothing.
        """
        model = record.get("model") or "unknown"
        observed = iso_to_epoch(record.get("created_at"))
        observed_at = observed if observed is not None else result.collected_at
        source = f"antigravity:{model}"
        for key, field in _ANTIGRAVITY_TOKEN_MAP.items():
            value = record.get(key)
            if value is None:
                continue  # unknown, never zero
            result.observations.append(Observation(
                value=float(value), availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at,
                source=source, field=field, unit="tokens"))
        # NOTE: no quota windows are emitted — Antigravity logs none
        # (see module docstring). Windows stay sourced from Codex/Hermes.