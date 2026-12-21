"""AEG forecasting engine — deterministic, stdlib-only, no inference.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype (Phase C). All functions are pure: same inputs => same
outputs. No randomness, no network, no model calls. Synthetic fixtures only
until real adapters land (Phase B findings).

Pipeline: observations -> classified resource state -> rate estimate ->
exhaustion projection -> reserve-aware allocation -> advisory ladder.
"""

from __future__ import annotations

import math
from statistics import median
from typing import Iterable, Optional, Sequence

from .types import Availability, ContinuityOp, Observation, QuotaWindow, Recommendation, TaskAllocation

# --- policy constants (tunable, documented defaults) -----------------------

CONFIDENCE_HALF_LIFE_S = 3600.0      # 1h: confidence decays this fast with age
STALE_AFTER_S = 2 * CONFIDENCE_HALF_LIFE_S
CONTRADICTION_TOLERANCE = 0.02       # >2% relative disagreement => contradiction
MIN_FIT_POINTS = 2
SPIKE_FACTOR = 2.5                   # latest delta > 2.5x median history => spike
RESERVE_MARGIN = 0.25                # reserve = op costs * (1 + margin)
COMPLETION_MARGIN_FRACTION = 0.5     # probability ramps over +/- 50% of cost


class Advise:
    CONTINUE = "continue"
    ALERT_EXHAUSTION = "alert_projected_exhaustion"
    REDUCE_CONCURRENCY = "recommend_reduce_concurrency"
    DOWNGRADE_MODEL = "recommend_economical_model"
    DELEGATE_LOCAL = "recommend_local_delegation"
    DEFER_TASK = "recommend_defer_task"
    MIGRATE_PROVIDER = "recommend_migrate_provider"
    CHECKPOINT_AND_RESUME = "recommend_checkpoint_and_resume"


LADDER_ORDER = [
    Advise.CONTINUE, Advise.ALERT_EXHAUSTION, Advise.REDUCE_CONCURRENCY,
    Advise.DOWNGRADE_MODEL, Advise.DELEGATE_LOCAL, Advise.DEFER_TASK,
    Advise.MIGRATE_PROVIDER, Advise.CHECKPOINT_AND_RESUME,
]


# --- telemetry classification ----------------------------------------------


def effective_confidence(obs: Observation, now: float,
                         half_life: float = CONFIDENCE_HALF_LIFE_S) -> float:
    """Freshness decay: confidence * 0.5 ** (age / half_life)."""
    age = max(0.0, now - obs.observed_at)
    return obs.confidence * (0.5 ** (age / half_life))


def classify_field(observations: Sequence[Observation], now: float,
                   field: Optional[str] = None) -> dict:
    """Collapse observations of one attribute into a classified value.

    Returns dict: value, availability, confidence, contradictions, stale,
    newest_source. UNKNOWN when no usable value exists; never zero-fill.
    """
    usable = [o for o in observations
              if o.value is not None and (field is None or o.field == field)]
    if not usable:
        return {"value": None, "availability": Availability.UNKNOWN,
                "confidence": 0.0, "contradictions": [], "stale": True,
                "newest_source": None}

    usable.sort(key=lambda o: o.observed_at)
    newest = usable[-1]
    contradictions = []
    for earlier in usable[:-1]:
        base = max(abs(earlier.value), 1e-9)
        if abs(newest.value - earlier.value) / base > CONTRADICTION_TOLERANCE:
            contradictions.append((earlier.source, earlier.observed_at, earlier.value))

    age = now - newest.observed_at
    stale = age > STALE_AFTER_S
    conf = effective_confidence(newest, now)
    if contradictions:
        conf *= 0.5  # contradictory evidence halves trust

    if stale:
        availability = Availability.INFERRED if conf > 0.05 else Availability.UNKNOWN
        if availability == Availability.UNKNOWN:
            conf = 0.0
    elif conf >= 0.5 and not contradictions:
        availability = Availability.MEASURED
    else:
        availability = Availability.INFERRED

    return {"value": newest.value, "availability": availability,
            "confidence": conf, "contradictions": contradictions,
            "stale": stale, "newest_source": newest.source}


def classify_resource(observations: Sequence[Observation], now: float,
                      fields: Iterable[str] = ("used", "limit")) -> dict:
    """Classify every requested attribute of one resource."""
    out = {}
    for f in fields:
        out[f] = classify_field(observations, now, field=f)
    out["availability"] = _aggregate(out)
    return out


def _aggregate(classified: dict) -> Availability:
    states = [c["availability"] for c in classified.values()]
    if all(s == Availability.MEASURED for s in states):
        return Availability.MEASURED
    if any(s == Availability.UNKNOWN for s in states):
        return Availability.UNKNOWN
    return Availability.INFERRED


# --- consumption rate estimation -------------------------------------------


def estimate_rate(history: Sequence[tuple[float, float]],
                  spike_factor: float = SPIKE_FACTOR) -> tuple[float, bool]:
    """Robust current consumption rate + spike detection.

    history: [(epoch_seconds, cumulative_used), ...] ascending.
    Returns (rate_per_second, spike_detected).

    Estimator: median of per-interval delta rates (robust to single-call
    noise), overridden by the latest delta when a spike is detected — so a
    context-expansion burst re-baselines the forecast on the new regime
    instead of being averaged into the old one.
    """
    pts = list(history)
    if len(pts) < 2:
        return 0.0, False
    deltas = [(pts[i][0], (pts[i][1] - pts[i - 1][1]) / max(1e-9, pts[i][0] - pts[i - 1][0]))
              for i in range(1, len(pts))]
    deltas.sort(key=lambda d: d[0])
    rates = [d[1] for d in deltas]
    latest_rate = rates[-1]
    baseline_pool = rates[:-1] if len(rates) > 1 else rates
    baseline = median(baseline_pool)
    spike = baseline > 0 and latest_rate > spike_factor * baseline
    return (latest_rate if spike else baseline), spike


# --- exhaustion forecasting --------------------------------------------------


def window_remaining(window: QuotaWindow, now: float) -> Optional[float]:
    """Remaining capacity, honouring resets; None when capacity is unknown."""
    if window.limit is None or window.used is None:
        return None
    if window.reset_at is not None and window.reset_at <= now:
        return window.limit
    return max(0.0, window.limit - window.used)


def time_to_exhaustion(window: QuotaWindow, rate: float, now: float) -> Optional[dict]:
    """Seconds until this window hits zero, or None if rate <= 0 or capacity unknown."""
    if rate <= 0:
        return None
    remaining = window_remaining(window, now)
    if remaining is None:
        return None
    seconds = remaining / rate
    resets_first = bool(window.reset_at is not None
                        and window.reset_at - now < seconds)
    return {"seconds": seconds, "resets_first": resets_first,
            "exhausts_at": now + seconds}


def completion_probability(cost: float, remaining_capacity: float) -> float:
    """Deterministic margin-based completion likelihood in [0, 1].

    1.0 when capacity covers cost with >= 50% headroom; 0.0 when short by
    >= 50%; logistic ramp in between. Deliberately simple per AEG-03.
    """
    if cost <= 0:
        return 1.0
    margin = (remaining_capacity - cost) / cost
    if margin >= COMPLETION_MARGIN_FRACTION:
        return 1.0
    if margin <= -COMPLETION_MARGIN_FRACTION:
        return 0.0
    return 0.5 + 0.5 * math.tanh(margin / COMPLETION_MARGIN_FRACTION)


# --- shared pools ------------------------------------------------------------


def shared_pool_remaining(windows: Sequence[QuotaWindow], pool: str,
                          now: float) -> Optional[float]:
    """Min remaining across a shared pool's windows. Never sums percentages.

    Windows with unknown capacity are excluded from the min; if every member
    is unknown the pool remaining is unknown (None), never zero.
    """
    members = [w for w in windows if w.pool == pool]
    if not members:
        return None
    remainders = [r for r in (window_remaining(w, now) for w in members)
                  if r is not None]
    if not remainders:
        return None
    return min(remainders)


def concurrent_claims(allocations: Sequence[TaskAllocation], provider: str,
                      now: float) -> float:
    """Total cost currently claimed by live tasks against a provider."""
    return sum(a.estimated_cost for a in allocations if a.provider == provider)


# --- protected reserves (continuity guarantee) ------------------------------


def continuity_reserve(ops: Sequence[ContinuityOp],
                       margin: float = RESERVE_MARGIN) -> float:
    """Reserve sized to guarantee checkpoint/recover/communicate/handoff."""
    return sum(op.estimated_cost for op in ops) * (1.0 + margin)


def allocatable(remaining: float, reserve: float) -> float:
    """Capacity new task work may claim. Reserve is off-limits to tasks."""
    return max(0.0, remaining - reserve)


def apply_continuity_op(remaining: float, reserve: float, cost: float) -> tuple[float, float]:
    """Consume from the reserve (and therefore from allocatable) when a
    continuity operation runs. Returns (reserve_after, allocatable_after)."""
    reserve_after = max(0.0, reserve - cost)
    return reserve_after, allocatable(remaining, reserve_after)


# --- advisory ladder (AEG-06) ------------------------------------------------


def advise(windows: Sequence[QuotaWindow], allocations: Sequence[TaskAllocation],
           rates: dict[str, float], now: float,
           reserve: float, alternatives: Optional[dict[str, float]] = None) -> list[Recommendation]:
    """Deterministic graduated recommendations, severity-ordered.

    rates: provider -> consumption rate (units/second).
    alternatives: provider -> available remaining capacity, for migration.
    """
    recs: list[Recommendation] = []

    def add(action: str, reason: str, **details) -> None:
        recs.append(Recommendation(action=action,
                                    severity=LADDER_ORDER.index(action),
                                    reason=reason, details=details))

    exhausted_soon = []
    unknown_capacity = []
    for w in windows:
        if window_remaining(w, now) is None:
            unknown_capacity.append(w)
            continue
        rate = rates.get(w.provider, 0.0)
        tte = time_to_exhaustion(w, rate, now)
        if tte is not None and not tte["resets_first"]:
            exhausted_soon.append((w, tte))

    if not exhausted_soon:
        if unknown_capacity:
            add(Advise.ALERT_EXHAUSTION,
                f"{len(unknown_capacity)} window(s) report unknown capacity; "
                "exhaustion cannot be forecast without fabricating values.",
                unknown_windows=[w.window_id for w in unknown_capacity])
            return recs
        add(Advise.CONTINUE, "No window projected to exhaust before its next reset.")
        return recs

    # sort by urgency
    exhausted_soon.sort(key=lambda item: item[1]["seconds"])
    binding_window, binding = exhausted_soon[0]
    add(Advise.ALERT_EXHAUSTION,
        f"{binding_window.window_id} exhausts in {binding['seconds']:.0f}s "
        f"(provider {binding_window.provider}).",
        window=binding_window.window_id, seconds=binding["seconds"])

    if any(a.eta_seconds is not None and a.eta_seconds > binding["seconds"]
           for a in allocations):
        # a live task cannot finish before exhaustion
        target = None
        if alternatives:
            best_provider, best_capacity = max(alternatives.items(), key=lambda kv: kv[1])
            if best_capacity > reserve:
                target = best_provider
        if target is not None:
            add(Advise.MIGRATE_PROVIDER,
                f"Move work to {target} (capacity {alternatives and alternatives.get(target, 0):.0f} > reserve {reserve:.0f}).",
                target=target)
        else:
            add(Advise.DEFER_TASK,
                "No provider with capacity above reserve; defer until reset.",
                window=binding_window.window_id)
        add(Advise.REDUCE_CONCURRENCY,
            "Concurrent claims compete for the same dwindling capacity.")
        add(Advise.CHECKPOINT_AND_RESUME,
            "Checkpoint now; resume after the binding window resets.")
    else:
        add(Advise.REDUCE_CONCURRENCY,
            "Workloads fit only if concurrency is reduced.")
        add(Advise.DOWNGRADE_MODEL,
            "A more economical model may extend the runway.")
    recs.sort(key=lambda r: r.severity)  # deterministic, severity-ordered output
    return recs