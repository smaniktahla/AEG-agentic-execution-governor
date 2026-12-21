"""Context utilization + compaction telemetry from Hermes agent.log.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Reads the local agent.log incrementally (byte cursor, like the JSONL
scanner) and extracts:

- ACTIVE INFERENCE CONTEXT: the current estimated prompt size and the
  compression threshold, from `context compression attempt telemetry`
  JSON records and `Compression budget ... prompt=N < threshold=M` lines.
  This is what the model is actually seeing right now.
- COMPACTION EVENTS: attempt counts, commit outcomes, message reduction,
  from the same telemetry JSON records.
- CUMULATIVE SESSION CONSUMPTION is NOT here — it comes from
  session_model_usage / messages.token_count via the Hermes state adapter.
  The distinction is mandatory: active context is instantaneous;
  cumulative consumption is the session's whole history.

Log line patterns (verified 2026-12-21 against profile/logs/agent.log):
  ... context compression attempt telemetry: {json}
  ... context compression done: session=<id> messages=A->B rough_tokens=~N
  ... Compression budget rearmed ...: prompt=N < threshold=M
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Optional

from ..adapters.base import AdapterResult
from ..types import Availability, Observation

TELEMETRY_RE = re.compile(r"context compression attempt telemetry: (\{.*\})\s*$")
DONE_RE = re.compile(
    r"context compression done: session=(\S+) messages=(\d+)->(\d+) "
    r"rough_tokens=~([\d,]+)")
BUDGET_RE = re.compile(r"Compression budget[^:]*: prompt=([\d,]+) < threshold=([\d,]+)")
TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),(\d{3})")


def model_epoch(model: str) -> int:
    """Stable uint32 identity for a model name (deterministic across runs).

    Context measurements taken under different main models are not
    comparable (limits/behavior differ); consumers use the epoch to scope
    readings to a single coherent model period.
    """
    return int.from_bytes(hashlib.sha256(model.encode("utf-8")).digest()[:4], "big")


def _line_epoch(line: str) -> Optional[float]:
    """Best-effort epoch from the log's local-time timestamp prefix.

    agent.log timestamps are host-local; we convert assuming the host's
    local timezone via time.localtime round-trip. If unparseable, None.
    """
    m = TS_RE.match(line)
    if not m:
        return None
    import time
    try:
        dt = time.strptime(m.group(1), "%Y-%m-%d %H:%M:%S")
        return time.mktime(dt)
    except (ValueError, OverflowError):
        return None


def _num(s: str) -> Optional[float]:
    try:
        return float(s.replace(",", ""))
    except ValueError:
        return None


class AgentLogContextScanner:
    """Incremental, read-only scanner for context/compaction telemetry."""

    def __init__(self, store, path: str):
        self._store = store
        self._path = path
        self._last_model_epoch: dict[str, int] = {}  # session -> last main_model epoch

    def scan(self, result: AdapterResult, now: float) -> int:
        """Process new log bytes; returns records ingested."""
        import os
        cursor = self._store.get_file_cursor(self._path)
        offset = cursor.offset if cursor else 0
        try:
            size = os.path.getsize(self._path)
        except OSError:
            result.errors.append(f"agent.log unreadable: {self._path}")
            return 0
        if size < offset:
            offset = 0  # rotated/truncated: full rescan, honest reset
        count = 0
        end = offset
        with open(self._path, errors="ignore") as stream:
            stream.seek(offset)
            while True:
                line = stream.readline()
                if not line:
                    break
                end = stream.tell()
                if not line.strip():
                    continue
                ts = _line_epoch(line)
                observed_at = ts if ts is not None else now
                self._process_line(line, observed_at, result)
                count += 1
        if count:
            self._store.set_file_cursor(self._path, end,
                                         os.path.getmtime(self._path))
        return count

    def _process_line(self, line: str, observed_at: float,
                      result: AdapterResult) -> None:
        m = TELEMETRY_RE.search(line)
        if m:
            try:
                rec = json.loads(m.group(1))
            except json.JSONDecodeError:
                return
            self._telemetry(rec, observed_at, result)
            return
        m = BUDGET_RE.search(line)
        if m:
            self._budget(m, observed_at, result)
            return
        m = DONE_RE.search(line)
        if m:
            self._done(m, observed_at, result)

    def _telemetry(self, rec: dict, observed_at: float,
                   result: AdapterResult) -> None:
        session = rec.get("session_id") or "unknown"
        source = f"hermes-agent-log:{session[:16]}"

        def emit(field: str, value: Optional[float], unit: str,
                 confidence: float = 0.9) -> None:
            if value is None:
                return  # unknown, never zero
            result.observations.append(Observation(
                value=float(value), availability=Availability.MEASURED,
                confidence=confidence, observed_at=observed_at,
                source=source, field=field, unit=unit))

        # MODEL EPOCH identity (transition detection): measurements taken
        # under different main models are not comparable; consumers scope
        # readings to the latest contiguous epoch. The last epoch is
        # persisted in the store, not just memory: every collector run
        # creates a fresh scanner, so in-memory state would miss
        # transitions that span runs.
        main_model = rec.get("main_model")
        if main_model:
            epoch = model_epoch(str(main_model))
            result.observations.append(Observation(
                value=float(epoch), availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at, source=source,
                field="context.main_model_epoch", unit="identity"))
            state_key = f"model_epoch:{source}"
            last = self._last_model_epoch.get(source)
            if last is None:
                raw = self._store.get_state(state_key)
                try:
                    last = int(raw) if raw is not None else None
                except ValueError:
                    last = None
            if last is None:
                self._store.set_state(state_key, str(epoch))
            elif last != epoch:
                self._store.set_state(state_key, str(epoch))
                result.observations.append(Observation(
                    value=1.0, availability=Availability.MEASURED,
                    confidence=0.9, observed_at=observed_at, source=source,
                    field="context.model_transition", unit="events"))
            self._last_model_epoch[source] = epoch

        # ACTIVE INFERENCE CONTEXT (instantaneous)
        emit("context.current_tokens", rec.get("current_estimated_tokens"), "tokens")
        emit("context.threshold_tokens", rec.get("effective_threshold"), "tokens")
        emit("context.main_limit", rec.get("main_context_limit"), "tokens")
        if rec.get("current_estimated_tokens") is not None and \
                rec.get("effective_threshold"):
            emit("context.utilization",
                 float(rec["current_estimated_tokens"]) / float(rec["effective_threshold"]),
                 "ratio", confidence=0.8)  # derived => INFERRED-ish confidence
        # COMPACTION EVENTS (per-attempt facts)
        emit("compaction.messages_before", rec.get("messages_before"), "messages")
        emit("compaction.messages_after", rec.get("messages_after"), "messages")
        emit("compaction.aux_prompt_tokens", rec.get("aux_prompt_tokens"), "tokens")
        emit("compaction.aux_duration_ms", rec.get("aux_call_duration_ms"), "ms")
        status = rec.get("commit_status")
        if status:
            result.observations.append(Observation(
                value=1.0, availability=Availability.MEASURED, confidence=0.9,
                observed_at=observed_at, source=source,
                field=f"compaction.commit.{status}", unit="events"))
        failure = rec.get("failure_class")
        if failure:
            result.observations.append(Observation(
                value=1.0, availability=Availability.MEASURED, confidence=0.9,
                observed_at=observed_at, source=source,
                field=f"compaction.failure.{failure}", unit="events"))

    def _budget(self, m: re.Match, observed_at: float,
                result: AdapterResult) -> None:
        prompt = _num(m.group(1))
        threshold = _num(m.group(2))
        source = "hermes-agent-log:budget"
        if prompt is not None:
            result.observations.append(Observation(
                value=prompt, availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at, source=source,
                field="context.current_tokens", unit="tokens"))
        if threshold is not None:
            result.observations.append(Observation(
                value=threshold, availability=Availability.MEASURED,
                confidence=0.9, observed_at=observed_at, source=source,
                field="context.threshold_tokens", unit="tokens"))
        if prompt is not None and threshold:
            result.observations.append(Observation(
                value=prompt / threshold, availability=Availability.INFERRED,
                confidence=0.7, observed_at=observed_at, source=source,
                field="context.utilization", unit="ratio"))

    def _done(self, m: re.Match, observed_at: float,
              result: AdapterResult) -> None:
        before, after = int(m.group(2)), int(m.group(3))
        rough = _num(m.group(4))
        source = f"hermes-agent-log:{m.group(1)[:16]}"
        result.observations.append(Observation(
            value=float(before - after), availability=Availability.MEASURED,
            confidence=0.9, observed_at=observed_at, source=source,
            field="compaction.messages_dropped", unit="messages"))
        if rough is not None:
            result.observations.append(Observation(
                value=rough, availability=Availability.MEASURED,
                confidence=0.8, observed_at=observed_at, source=source,
                field="compaction.rough_tokens_after", unit="tokens"))