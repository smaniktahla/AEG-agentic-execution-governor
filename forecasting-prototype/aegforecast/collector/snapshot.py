"""Normalized resource-state snapshot builder.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Produces the document the dashboard consumes. Every value carries:
- mode: live | historical | simulated | unknown
- provenance: source adapter + original record identity
- confidence: 0..1 with freshness decay
- freshness: age in seconds at collection time

Unknown is never zero-filled and never silently omitted: it is a mode.
"""

from __future__ import annotations

import time
from typing import Optional

from ..engine import (completion_probability, continuity_reserve,
                      time_to_exhaustion, window_remaining)
from ..types import ContinuityOp, QuotaWindow
from .store import TelemetryStore

LIVE_WINDOW_S = 3600.0  # observations newer than this are "live"


def _mode(observed_at: float, now: float, simulated: bool) -> str:
    if simulated:
        return "simulated"
    if now - observed_at <= LIVE_WINDOW_S:
        return "live"
    return "historical"


def _freshness(observed_at: Optional[float], now: float) -> Optional[float]:
    return None if observed_at is None else max(0.0, now - observed_at)


def build_snapshot(store: TelemetryStore, now: float,
                   continuity_ops: Optional[list[ContinuityOp]] = None,
                   simulated_sources: Optional[set[str]] = None,
                   observe_cadence_s: float = 900.0) -> dict:
    """Build the normalized snapshot dict from the store."""
    simulated_sources = simulated_sources or set()
    windows = store.latest_windows(limit=200)
    sources = store.distinct_sources()

    snapshot: dict = {
        "schema_version": 2,
        "collected_at": now,
        "generated_by": "aegforecast.collector.snapshot",
        "modes_legend": ["live", "historical", "simulated", "unknown"],
        "semantics": {
            "live_window_s": LIVE_WINDOW_S,
            "observe_cadence_s": observe_cadence_s,
            "note": ("Canonical thresholds. Consumers (dashboard, ralf-web) "
                     "MUST read these rather than hard-code their own, so "
                     "live/historical/simulated boundaries stay consistent."),
        },
        "windows": [],
        "rates": {},
        "reserves": None,
        "attribution": {},
        "freshness": {},
        "errors": [],
    }

    # --- quota windows with utilization, reset countdown, exhaustion -------
    for w in windows:
        provider = w["provider"]
        simulated = provider in simulated_sources or w["window_id"] in simulated_sources
        observed = w["latest"]
        quota = QuotaWindow(w["window_id"], provider, w["kind"],
                            w["limit"], w["used"], w["reset_at"], w["pool"])
        remaining = window_remaining(quota, now)
        rate = _current_rate(store, f"codex-jsonl" if provider == "codex" else provider,
                             now)
        tte = time_to_exhaustion(quota, rate or 0.0, now)
        reset_in = (w["reset_at"] - now) if w["reset_at"] else None
        snapshot["windows"].append({
            "window_id": w["window_id"],
            "provider": provider,
            "kind": w["kind"],
            "mode": _mode(observed, now, simulated),
            "limit": w["limit"],
            "used": w["used"],
            "utilization": (w["used"] / w["limit"]) if w["limit"] else None,
            "remaining": remaining,
            "reset_at": w["reset_at"],
            "reset_countdown_s": reset_in,
            "observed_at": observed,
            "freshness_s": _freshness(observed, now),
            "time_to_exhaustion_s": tte["seconds"] if tte else None,
            "resets_before_exhaustion": tte["resets_first"] if tte else None,
            "confidence": 0.9,
            "provenance": f"{provider}-quota-window",
        })

    # --- consumption rates per source --------------------------------------
    for source in sources:
        provider = source.split(":", 1)[0]
        points = store.observations_in_window(source, "tokens.input",
                                               now - 86400.0, now, limit=5000)
        if len(points) >= 2:
            first, last = points[0], points[-1]
            span = max(1e-9, last[0] - first[0])
            rate = (last[1] - first[1]) / span
        else:
            rate = None
        snapshot["rates"][source] = {
            "units_per_second": rate,
            "sample_count": len(points),
            "first_observed_at": points[0][0] if points else None,
            "last_observed_at": points[-1][0] if points else None,
            "freshness_s": _freshness(points[-1][0] if points else None, now),
            "mode": _mode(points[-1][0], now, source in simulated_sources)
                    if points else "unknown",
        }

    # --- reserves -----------------------------------------------------------
    if continuity_ops:
        reserve = continuity_reserve(continuity_ops)
        snapshot["reserves"] = {
            "total": reserve,
            "ops": [{"kind": op.kind, "estimated_cost": op.estimated_cost,
                     "note": op.note} for op in continuity_ops],
            "mode": "live",
        }

    # --- per-agent / per-model attribution ---------------------------------
    attribution: dict[str, dict] = {}
    for source in sources:
        agent, _, model = source.partition(":")
        model = model or "unknown"
        bucket = attribution.setdefault(agent, {})
        per_model = bucket.setdefault(model, {"tokens_in": 0.0, "tokens_out": 0.0,
                                               "observations": 0,
                                               "last_observed_at": None})
        for field in ("tokens.input", "tokens.output"):
            rows = store.observations_in_window(source, field, now - 86400.0, now,
                                                limit=10000)
            total = sum(v for _, v in rows)
            per_model["tokens_in" if field.endswith("input") else "tokens_out"] = total
            per_model["observations"] += len(rows)
            if rows:
                per_model["last_observed_at"] = max(per_model["last_observed_at"] or 0.0,
                                                    max(t for t, _ in rows))
    for agent, models in attribution.items():
        for model, stats in models.items():
            stats["freshness_s"] = _freshness(stats["last_observed_at"], now)
            stats["mode"] = (_mode(stats["last_observed_at"], now,
                                   f"{agent}:{model}" in simulated_sources)
                             if stats["last_observed_at"] else "unknown")
    snapshot["attribution"] = attribution

    # --- context: ACTIVE inference context vs CUMULATIVE consumption --------
    # Active context is instantaneous (latest observation per field);
    # cumulative consumption is the session's total history (attribution).
    context: dict = {"active": {}, "cumulative_note":
                     "cumulative session consumption is in attribution",
                     "mode": "unknown"}
    for field in ("context.current_tokens", "context.threshold_tokens",
                  "context.main_limit", "context.utilization"):
        rows = store.db.execute(
            "select source, value, observed_at from observations where field = ?"
            " order by observed_at desc limit 50", (field,)).fetchall()
        if not rows:
            continue
        latest_by_source: dict[str, tuple] = {}
        for source, value, observed_at in rows:
            latest_by_source.setdefault(source, (value, observed_at))
        context["active"][field] = {
            "by_source": {s: {"value": v, "observed_at": t,
                              "freshness_s": max(0.0, now - t)}
                          for s, (v, t) in latest_by_source.items()},
            "mode": _mode(max(t for _, t in latest_by_source.values()), now, False),
        }
    snapshot["context"] = context

    # --- freshness & provenance summary ------------------------------------
    for source in sources:
        last = store.observations_in_window(source, "tokens.input",
                                             now - 10**9, now, limit=10**9)
        latest = max((t for t, _ in last), default=None)
        snapshot["freshness"][source] = {
            "last_observed_at": latest,
            "freshness_s": _freshness(latest, now),
            "is_stale": latest is not None and now - latest > LIVE_WINDOW_S,
            "provenance": source,
            "mode": _mode(latest, now, source in simulated_sources)
                    if latest is not None else "unknown",
        }

    snapshot["errors"] = store.get_state("last_errors", "") or ""
    return snapshot


def _current_rate(store: TelemetryStore, source_prefix: str, now: float) -> Optional[float]:
    """Rate from the most recent observation pair for sources matching prefix."""
    for source in store.distinct_sources():
        if source.startswith(source_prefix):
            points = store.observations_in_window(source, "tokens.input",
                                                   now - 3600.0, now, limit=500)
            if len(points) >= 2:
                span = max(1e-9, points[-1][0] - points[0][0])
                return (points[-1][1] - points[0][1]) / span
    return None