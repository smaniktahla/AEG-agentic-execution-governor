"""Codex rollout JSONL adapter — read-only telemetry from AI2 session logs.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype. Sources verified 2026-12-19/20 (Phase B findings).

Source: ~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl
- `token_usage_record`: per-response usage {input_tokens, cached_input_tokens,
  cache_write_input_tokens, output_tokens, reasoning_output_tokens,
  total_tokens} + model + thread/turn ids.
- `event_msg/token_count`: cumulative usage + live quota block
  rate_limits {limit_id, primary:{used_percent, window_minutes, resets_at}}
  + model_context_window.

Quota windows here are PERCENT-scaled (limit=100, used=used_percent) because
the source reports percentages, not absolute units. Never mixed with
absolute-unit windows in the same pool.
"""

from __future__ import annotations

import glob
import json
import os
from datetime import datetime, timezone
from typing import Optional

from ..types import Availability, BillingMode, Observation, QuotaWindow
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter


def iso_to_epoch(ts: Optional[str]) -> Optional[float]:
    """ISO-8601 (Z or offset) -> epoch seconds; None if unparseable."""
    if not ts:
        return None
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _window_kind(window_minutes: Optional[float]) -> str:
    if window_minutes is None:
        return "unknown"
    if window_minutes <= 360:
        return "5h" if window_minutes >= 240 else f"{int(window_minutes)}m"
    if window_minutes <= 10_080:
        return "7d"
    return f"{int(window_minutes)}m"


class CodexJsonlAdapter(TelemetryAdapter):
    """Scans Codex rollout files under sessions_root (glob YYYY/MM/DD)."""

    def __init__(self, sessions_root: str, max_files: int = 200):
        self.sessions_root = sessions_root
        self.max_files = max_files
        self.capabilities = AdapterCapabilities(
            name="codex-jsonl",
            observation_fields=frozenset({
                "tokens.input", "tokens.cache_read", "tokens.cache_write",
                "tokens.output", "tokens.reasoning", "tokens.total",
                "quota.used_percent", "quota.reset_at", "model.context_window",
            }),
            control_actions=frozenset(),  # read-only; no spawn/kill control
            sources=(os.path.join(sessions_root, "*", "*", "*", "rollout-*.jsonl"),),
        )

    def collect(self, now: float) -> AdapterResult:
        result = AdapterResult(collected_at=now)
        pattern = os.path.join(self.sessions_root, "*", "*", "*", "rollout-*.jsonl")
        files = sorted(glob.glob(pattern))
        if not files:
            result.errors.append(f"no rollout files under {self.sessions_root}")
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
        """Public per-record entry point so incremental collectors can
        replay only new bytes without re-parsing the corpus."""
        rtype = record.get("type")
        payload = record.get("payload") or {}
        ts = iso_to_epoch(record.get("timestamp"))
        if rtype == "token_usage_record":
            self._usage_record(payload, ts, result)
        elif rtype == "event_msg" and payload.get("type") == "token_count":
            self._token_count(payload, ts, result)

    def _usage_record(self, payload: dict, ts: Optional[float],
                      result: AdapterResult) -> None:
        usage = payload.get("usage") or {}
        model = payload.get("model") or "unknown"
        observed = ts if ts is not None else result.collected_at
        mapping = {
            "input_tokens": "tokens.input",
            "cached_input_tokens": "tokens.cache_read",
            "cache_write_input_tokens": "tokens.cache_write",
            "output_tokens": "tokens.output",
            "reasoning_output_tokens": "tokens.reasoning",
            "total_tokens": "tokens.total",
        }
        for key, field in mapping.items():
            value = usage.get(key)
            if value is None:
                continue  # unknown, never zero
            result.observations.append(Observation(
                value=float(value), availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed,
                source=f"codex-jsonl:{model}", field=field, unit="tokens"))

    def _token_count(self, payload: dict, ts: Optional[float],
                     result: AdapterResult) -> None:
        info = payload.get("info") or {}
        rate_limits = payload.get("rate_limits") or {}
        primary = rate_limits.get("primary") or {}
        ctx = info.get("model_context_window")
        if ctx is not None:
            result.observations.append(Observation(
                value=float(ctx), availability=Availability.MEASURED,
                confidence=0.9, observed_at=ts if ts is not None else result.collected_at,
                source="codex-jsonl", field="model.context_window", unit="tokens"))
        used_percent = primary.get("used_percent")
        window_minutes = primary.get("window_minutes")
        resets_at = primary.get("resets_at")
        limit_id = rate_limits.get("limit_id") or "codex"
        if used_percent is not None:
            result.windows.append(QuotaWindow(
                window_id=f"codex-{limit_id}", provider="codex",
                kind=_window_kind(window_minutes),
                limit=100.0, used=float(used_percent),
                reset_at=float(resets_at) if resets_at is not None else None,
                pool=f"codex:{limit_id}",
                billing_mode=BillingMode.ROLLING_WINDOW))
        elif resets_at is not None:
            # type + reset known, usage unknown: honest UNKNOWN capacity
            result.windows.append(QuotaWindow(
                window_id=f"codex-{limit_id}", provider="codex",
                kind=_window_kind(window_minutes),
                limit=None, used=None,
                reset_at=float(resets_at), pool=f"codex:{limit_id}",
                billing_mode=BillingMode.ROLLING_WINDOW))