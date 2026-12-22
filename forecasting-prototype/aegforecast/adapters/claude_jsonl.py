"""Claude Code session JSONL adapter — read-only telemetry from AI2 logs.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype. Sources verified 2026-12-20 (Phase B gap closure).

Source: ~/.claude/projects/<slug>/<session-id>.jsonl
- Assistant message records: usage {input_tokens, cache_creation_input_tokens,
  cache_read_input_tokens, output_tokens, output_tokens_details.thinking_tokens}.
- `apiErrorParams.rate_limit_info` / `quotaLimits`: rateLimitType
  (five_hour/seven_day), resetsAt, status, overageStatus — quota TYPE and
  RESET known; used percentage is NOT in these records (that lives in the
  unconfigured statusline), so windows carry UNKNOWN capacity honestly.

Subagent attribution: `isSidechain` marks sidechain/subagent records.
"""

from __future__ import annotations

import glob
import json
import os
from typing import Optional

from ..types import Availability, BillingMode, Observation, QuotaWindow
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter
from .codex_jsonl import iso_to_epoch


def _kind(rate_limit_type: Optional[str]) -> str:
    return {"five_hour": "5h", "seven_day": "7d"}.get(rate_limit_type or "", "unknown")


class ClaudeJsonlAdapter(TelemetryAdapter):
    """Scans Claude Code session files under projects_root (glob */*.jsonl)."""

    def __init__(self, projects_root: str, max_files: int = 200):
        self.projects_root = projects_root
        self.max_files = max_files
        self.capabilities = AdapterCapabilities(
            name="claude-jsonl",
            observation_fields=frozenset({
                "tokens.input", "tokens.cache_read", "tokens.cache_write",
                "tokens.output", "tokens.reasoning", "tokens.total",
                "quota.reset_at", "session.active",
            }),
            control_actions=frozenset(),  # read-only
            sources=(os.path.join(projects_root, "*", "*.jsonl"),),
        )

    def collect(self, now: float) -> AdapterResult:
        result = AdapterResult(collected_at=now)
        pattern = os.path.join(self.projects_root, "*", "*.jsonl")
        files = sorted(glob.glob(pattern))
        if not files:
            result.errors.append(f"no session files under {self.projects_root}")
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
                continue
            self.process_record(record, now, result)

    def process_record(self, record: dict, now: float,
                       result: AdapterResult) -> None:
        """Public per-record entry point for incremental collectors."""
        message = record.get("message") or {}
        rec_ts = iso_to_epoch(record.get("timestamp"))
        if message.get("role") == "assistant":
            usage = message.get("usage") or {}
            if usage:
                self._usage(usage, rec_ts, result,
                            model=message.get("model"),
                            sidechain=bool(record.get("isSidechain")))
        # quota info can appear on any record carrying apiErrorParams/quotaLimits
        quota = record.get("quotaLimits") or {}
        rate_info = (record.get("apiErrorParams") or {}).get("rate_limit_info") or {}
        source = quota or rate_info
        if source:
            self._quota_window(source, result, rec_ts)

    def _usage(self, usage: dict, observed: Optional[float],
               result: AdapterResult, model: Optional[str] = None,
               sidechain: bool = False) -> None:
        observed_at = observed if observed is not None else result.collected_at
        source = f"claude-jsonl:{model or 'unknown'}"
        details = usage.get("output_tokens_details") or {}
        mapping = {
            "input_tokens": "tokens.input",
            "cache_read_input_tokens": "tokens.cache_read",
            "cache_creation_input_tokens": "tokens.cache_write",
            "output_tokens": "tokens.output",
        }
        for key, field in mapping.items():
            value = usage.get(key)
            if value is None:
                continue  # unknown, never zero
            result.observations.append(Observation(
                value=float(value), availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at,
                source=source, field=field, unit="tokens"))
        thinking = details.get("thinking_tokens")
        if thinking is not None:
            result.observations.append(Observation(
                value=float(thinking), availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at,
                source=source, field="tokens.reasoning", unit="tokens"))
        if sidechain:
            result.observations.append(Observation(
                value=1.0, availability=Availability.MEASURED, confidence=0.9,
                observed_at=observed_at, source=source,
                field="session.active", unit="sidechains"))

    def _quota_window(self, source: dict, result: AdapterResult,
                      rec_ts: Optional[float]) -> None:
        kind = _kind(source.get("rateLimitType"))
        resets_at = source.get("resetsAt")
        if resets_at is None:
            return
        # Usage percentage is not present in these records: capacity UNKNOWN.
        result.windows.append(QuotaWindow(
            window_id=f"claude-{kind}-{int(float(resets_at))}",
            provider="claude", kind=kind,
            limit=None, used=None,
            reset_at=float(resets_at), pool=f"claude:{kind}",
            observed_at=rec_ts if rec_ts is not None else result.collected_at,
            billing_mode=BillingMode.ROLLING_WINDOW))