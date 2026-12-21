"""Hermes state.db adapter — read-only telemetry from the local session store.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype. Schema verified 2026-12-19 (Phase B findings).

Source: <profile>/state.db (SQLite), opened read-only (URI mode=ro).
- `session_model_usage`: per (session, model) rows with api_call_count,
  input_tokens, output_tokens, cache_read_tokens, cache_write_tokens,
  reasoning_tokens, billing_provider, billing_mode. Aux/vision models appear
  as separate rows — model attribution is first-class.
- `messages.token_count`: per-message token counts (may be int or JSON text).

Local inference has no provider quota windows, so this adapter emits
observations only; quota windows are left empty rather than fabricated.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Optional

from ..types import Availability, Observation, QuotaWindow
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter


def _coerce_token_count(value) -> Optional[float]:
    """token_count may be an int, a float, JSON text, or None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return None
        if isinstance(parsed, (int, float)):
            return float(parsed)
    return None


class HermesStateAdapter(TelemetryAdapter):
    """Reads session_model_usage + recent message token_counts, read-only."""

    def __init__(self, state_db_path: str, max_sessions: int = 50,
                 recent_message_limit: int = 500):
        self.state_db_path = state_db_path
        self.max_sessions = max_sessions
        self.recent_message_limit = recent_message_limit
        self.capabilities = AdapterCapabilities(
            name="hermes-state",
            observation_fields=frozenset({
                "tokens.input", "tokens.output", "tokens.cache_read",
                "tokens.cache_write", "tokens.reasoning", "tokens.api_calls",
                "session.active",
            }),
            control_actions=frozenset(),  # read-only
            sources=(state_db_path,),
        )

    def collect(self, now: float, after_usage_rowid: int = 0,
                after_msg_rowid: int = 0) -> AdapterResult:
        """Incremental-friendly collect: only rows beyond the given rowid
        cursors are read; resulting cursors are placed in result.cursors."""
        result = AdapterResult(collected_at=now)
        try:
            uri = f"file:{self.state_db_path}?mode=ro"
            db = sqlite3.connect(uri, uri=True)
        except sqlite3.OperationalError as exc:
            result.errors.append(f"cannot open {self.state_db_path}: {exc}")
            return result
        try:
            self._collect_usage(db, now, result, after_usage_rowid)
            self._collect_recent_messages(db, now, result, after_msg_rowid)
        finally:
            db.close()
        return result

    def _collect_usage(self, db: sqlite3.Connection, now: float,
                       result: AdapterResult, after_rowid: int) -> None:
        try:
            rows = db.execute(
                "select rowid, session_id, model, billing_provider, api_call_count,"
                " input_tokens, output_tokens, cache_read_tokens,"
                " cache_write_tokens, reasoning_tokens"
                " from session_model_usage where rowid > ? order by rowid limit ?",
                (after_rowid, self.max_sessions),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            result.errors.append(f"session_model_usage: {exc}")
            return
        if rows:
            result.cursors["usage_rowid"] = max(r[0] for r in rows)
        for (_, session_id, model, provider, calls, inp, outp, cache_r,
             cache_w, reasoning) in rows:
            source = f"hermes-state:{model}"
            observed = now  # fresh read of a persistent store
            for value, field in ((inp, "tokens.input"), (outp, "tokens.output"),
                                 (cache_r, "tokens.cache_read"),
                                 (cache_w, "tokens.cache_write"),
                                 (reasoning, "tokens.reasoning")):
                if value is None:
                    continue  # unknown, never zero
                result.observations.append(Observation(
                    value=float(value), availability=Availability.MEASURED,
                    confidence=0.9, observed_at=observed, source=source,
                    field=field, unit="tokens"))
            if calls is not None:
                result.observations.append(Observation(
                    value=float(calls), availability=Availability.MEASURED,
                    confidence=0.9, observed_at=observed, source=source,
                    field="tokens.api_calls", unit="calls"))
            result.observations.append(Observation(
                value=1.0, availability=Availability.MEASURED, confidence=0.9,
                observed_at=observed, source=source,
                field="session.active", unit="sessions"))

    def _collect_recent_messages(self, db: sqlite3.Connection, now: float,
                                 result: AdapterResult, after_rowid: int) -> None:
        try:
            rows = db.execute(
                "select rowid, session_id, role, token_count from messages"
                " where token_count is not null and rowid > ?"
                " order by rowid limit ?",
                (after_rowid, self.recent_message_limit),
            ).fetchall()
        except sqlite3.OperationalError as exc:
            result.errors.append(f"messages.token_count: {exc}")
            return
        if rows:
            result.cursors["msg_rowid"] = max(r[0] for r in rows)
        totals: dict[str, float] = {}
        for _, session_id, role, raw in rows:
            value = _coerce_token_count(raw)
            if value is None:
                continue
            key = f"{session_id}:{role}"
            totals[key] = totals.get(key, 0.0) + value
        for key, total in totals.items():
            session_id, role = key.split(":", 1)
            result.observations.append(Observation(
                value=total, availability=Availability.MEASURED,
                confidence=0.8, observed_at=now,
                source=f"hermes-state:{role}", field="tokens.total",
                unit="tokens"))