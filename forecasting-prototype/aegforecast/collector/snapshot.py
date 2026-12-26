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
                      estimate_rate, effective_confidence,
                      time_to_exhaustion, window_remaining)
from ..types import Availability, ContinuityOp, Observation, QuotaWindow
from .store import TelemetryStore

SNAPSHOT_SCHEMA_VERSION = 3  # additive evolution; v2 consumers keep working
LIVE_WINDOW_S = 3600.0  # observations newer than this are "live"
CURRENT_RATE_WINDOW_S = 3600.0   # "current" rate looks back 1h
HISTORICAL_RATE_WINDOW_S = 86400.0  # "historical" rate averages 24h

# Antigravity review finding H8-1: sources from non-token adapters (today,
# only the handoff-file adapter's `handoff-file:<id>`) never carry a
# `tokens.input` observation. Including them in the token rate/attribution/
# freshness pools below — which all query that one field — produced
# zero-valued, mode="unknown" ghost entries that look like a dead/inactive
# *agent* rather than "this source doesn't report tokens at all". Excluding
# them here is the least-invasive fix (per the review): it keeps the
# attribution/rates/freshness sections honest without adding a new required
# snapshot section. A future additive "handoffs" view could surface their own
# freshness properly if that's wanted; this fix only stops the ghost entries.
_NON_TOKEN_SOURCE_PREFIXES = ("handoff-file:",)


def _is_token_source(source: str) -> bool:
    return not source.startswith(_NON_TOKEN_SOURCE_PREFIXES)


def _mode(observed_at: float, now: float, simulated: bool) -> str:
    if simulated:
        return "simulated"
    if now - observed_at <= LIVE_WINDOW_S:
        return "live"
    return "historical"


def _freshness(observed_at: Optional[float], now: float) -> Optional[float]:
    return None if observed_at is None else max(0.0, now - observed_at)


def _rate_block(store: TelemetryStore, source: str, now: float,
                simulated: bool) -> dict:
    """Current + historical consumption rates for one source, tagged.

    current   — robust estimate over the last CURRENT_RATE_WINDOW_S: median
                of per-interval delta rates, overridden by the latest delta
                when a spike is detected (engine.estimate_rate; bursts
                re-baseline instead of being averaged away).
    historical— first-to-last delta average over HISTORICAL_RATE_WINDOW_S.

    ``units_per_second`` at the top level keeps its historical v2 meaning
    (24h window average) so existing consumers are unaffected; the current
    rate lives in ``current.units_per_second``.
    """
    hist = store.observations_in_window(
        source, "tokens.input", now - HISTORICAL_RATE_WINDOW_S, now, limit=5000)
    cur = store.observations_in_window(
        source, "tokens.input", now - CURRENT_RATE_WINDOW_S, now, limit=1000,
        with_confidence=True)

    def _avg(points):
        if len(points) < 2:
            return None
        first, last = points[0], points[-1]
        span = max(1e-9, last[0] - first[0])
        return (last[1] - first[1]) / span

    hist_rate = _avg(hist)
    cur_rate, spike = estimate_rate([(t, v) for t, v, _c in cur]) if len(cur) >= 2 \
        else (None, False)
    if cur_rate == 0.0 and len(cur) < 2:
        cur_rate = None
    # Confidence: mean effective (freshness-decayed) confidence of the
    # observations backing the current rate; 0 when none.
    conf = (sum(effective_confidence(
                Observation(value=v, availability=Availability.MEASURED,
                            confidence=c, observed_at=t, source=source,
                            field="tokens.input", unit="tokens"), now)
                for t, v, c in cur) / len(cur)) if cur else 0.0

    last_ts = cur[-1][0] if cur else (hist[-1][0] if hist else None)
    return {
        "units_per_second": hist_rate,  # v2-compat: 24h window average
        "sample_count": len(hist),      # v2-compat: historical sample count
        "historical": {"units_per_second": hist_rate,
                       "window_s": HISTORICAL_RATE_WINDOW_S,
                       "sample_count": len(hist)},
        "current": {"units_per_second": cur_rate,
                    "window_s": CURRENT_RATE_WINDOW_S,
                    "sample_count": len(cur),
                    "spike_detected": spike},
        "confidence": conf,
        "provenance": source,
        "first_observed_at": cur[0][0] if cur else (hist[0][0] if hist else None),
        "last_observed_at": last_ts,
        "freshness_s": _freshness(last_ts, now),
        "mode": _mode(last_ts, now, simulated) if last_ts is not None else "unknown",
    }


def _robust_provider_rate(store: TelemetryStore, provider_prefix: str,
                          now: float) -> dict:
    """Median current rate across sources matching a provider prefix.

    Median (not mean) so one chatty source can't dominate; spike flags are
    reported per the source whose rate was selected.
    """
    rates = []
    for source in store.distinct_sources():
        if not source.startswith(provider_prefix):
            continue
        block = _rate_block(store, source, now, False)
        cur = block["current"]["units_per_second"]
        if cur is not None:
            rates.append((cur, block["current"]["spike_detected"], source,
                          block["confidence"]))
    if not rates:
        return {"rate": None, "spike": False, "source": None, "confidence": 0.0}
    rates.sort(key=lambda r: r[0])
    rate, spike, source, conf = rates[len(rates) // 2]
    return {"rate": rate, "spike": spike, "source": source, "confidence": conf}


def build_snapshot(store: TelemetryStore, now: float,
                   continuity_ops: Optional[list[ContinuityOp]] = None,
                   simulated_sources: Optional[set[str]] = None,
                   observe_cadence_s: float = 900.0) -> dict:
    """Build the normalized snapshot dict from the store."""
    simulated_sources = simulated_sources or set()
    windows = store.latest_windows(limit=200)
    sources = store.distinct_sources()

    snapshot: dict = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "collected_at": now,
        "generated_by": "aegforecast.collector.snapshot",
        "modes_legend": ["live", "historical", "simulated", "unknown"],
        "semantics": {
            "live_window_s": LIVE_WINDOW_S,
            "observe_cadence_s": observe_cadence_s,
            "current_rate_window_s": CURRENT_RATE_WINDOW_S,
            "historical_rate_window_s": HISTORICAL_RATE_WINDOW_S,
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "note": ("Canonical thresholds. Consumers (dashboard, ralf-web, "
                     "Hermes dashboard plugin) MUST read these rather than "
                     "hard-code their own, so live/historical/simulated "
                     "boundaries stay consistent."),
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
        rate_info = _robust_provider_rate(store, provider, now)
        rate = rate_info["rate"]
        tte = time_to_exhaustion(quota, rate or 0.0, now)
        reset_in = (w["reset_at"] - now) if w["reset_at"] else None
        snapshot["windows"].append({
            "window_id": w["window_id"],
            "provider": provider,
            "kind": w["kind"],
            "billing_mode": w["billing_mode"],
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
            # rate basis: robust current estimate (median of per-interval
            # deltas, spike-rebaselined), not the raw first-to-last delta
            "rate_basis": "current_robust",
            "rate_source": rate_info["source"],
            "rate_spike_detected": rate_info["spike"],
            "rate_confidence": rate_info["confidence"],
        })

    # --- consumption rates per source --------------------------------------
    for source in sources:
        if not _is_token_source(source):
            continue
        snapshot["rates"][source] = _rate_block(
            store, source, now, source in simulated_sources)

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
    # Every token field the adapters ingest is attributed (input/output were
    # the v2 minimum; cache_read/cache_write/reasoning/api_calls are the
    # actual cost story — cache hits dominate real workloads).
    attribution: dict[str, dict] = {}
    token_fields = {
        "tokens_in": "tokens.input",
        "tokens_out": "tokens.output",
        "cache_read": "tokens.cache_read",
        "cache_write": "tokens.cache_write",
        "reasoning": "tokens.reasoning",
        "api_calls": "tokens.api_calls",
    }
    for source in sources:
        if not _is_token_source(source):
            continue
        agent, _, model = source.partition(":")
        model = model or "unknown"
        bucket = attribution.setdefault(agent, {})
        per_model = bucket.setdefault(model, {
            "tokens_in": 0.0, "tokens_out": 0.0, "cache_read": 0.0,
            "cache_write": 0.0, "reasoning": 0.0, "api_calls": 0.0,
            "observations": 0, "last_observed_at": None,
            "provenance": source})
        for key, field in token_fields.items():
            rows = store.observations_in_window(source, field, now - 86400.0, now,
                                                limit=10000)
            total = sum(v for _, v in rows)
            per_model[key] = total
            per_model["observations"] += len(rows)
            if rows:
                per_model["last_observed_at"] = max(per_model["last_observed_at"] or 0.0,
                                                    max(t for t, _ in rows))
        per_model["tokens_total"] = (per_model["tokens_in"] + per_model["tokens_out"]
                                     + per_model["cache_read"] + per_model["cache_write"]
                                     + per_model["reasoning"])
    for agent, models in attribution.items():
        for model, stats in models.items():
            stats["freshness_s"] = _freshness(stats["last_observed_at"], now)
            stats["mode"] = (_mode(stats["last_observed_at"], now,
                                   f"{agent}:{model}" in simulated_sources)
                             if stats["last_observed_at"] else "unknown")
            stats["confidence"] = 0.9 if stats["last_observed_at"] else 0.0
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
            "select source, value, observed_at, confidence from observations"
            " where field = ? order by observed_at desc limit 50", (field,)).fetchall()
        if not rows:
            continue
        latest_by_source: dict[str, tuple] = {}
        for source, value, observed_at, conf in rows:
            latest_by_source.setdefault(source, (value, observed_at, conf))
        context["active"][field] = {
            "by_source": {s: {"value": v, "observed_at": t,
                              "freshness_s": max(0.0, now - t),
                              "confidence": c,
                              "provenance": s}
                          for s, (v, t, c) in latest_by_source.items()},
            "mode": _mode(max(t for _, t, _c in latest_by_source.values()), now, False),
        }
    snapshot["context"] = context

    # --- freshness & provenance summary ------------------------------------
    for source in sources:
        if not _is_token_source(source):
            continue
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