#!/usr/bin/env python3
"""Reproducible AEG forecasting example from synthetic fixtures.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Run: python3 run_example.py            (from prototype root)

Reads fixtures/telemetry.json, classifies degraded telemetry, estimates
rates (including the context-expansion spike variant), computes reserve-
aware allocatable capacity, and prints the advisory ladder. Fully
deterministic: same fixture => same output, byte for byte.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from aegforecast import (  # noqa: E402
    Availability, ContinuityOp, Observation, QuotaWindow, TaskAllocation,
    advise, classify_field, continuity_reserve, estimate_rate,
    shared_pool_remaining, allocatable, time_to_exhaustion,
)


def load():
    return json.loads((Path(__file__).parent / "fixtures" / "telemetry.json").read_text())


def main():
    fx = load()
    now = fx["now"]

    windows = [QuotaWindow(w["window_id"], w["provider"], w["kind"], w["limit"],
                           w["used"], w["reset_at"], w["pool"]) for w in fx["windows"]]
    allocations = [TaskAllocation(a["task_id"], a["provider"], a["model"],
                                   a["estimated_cost"], a["eta_seconds"])
                   for a in fx["allocations"]]

    print("== Resource classification (degraded telemetry) ==")
    for o in fx["degraded_observations"]:
        state = classify_field([Observation(
            value=o["value"], availability=Availability.MEASURED, confidence=0.95,
            observed_at=now - o.get("age_seconds", 0), source=o["source"], field=o["field"])], now)
        print(f"  {o['source']:16s} field={o['field']:5s} -> value={state['value']} "
              f"availability={state['availability'].value} conf={state['confidence']:.2f} "
              f"stale={state['stale']}")

    print("\n== Consumption rates ==")
    rates = {}
    for provider, hist in fx["consumption_history"].items():
        if provider == "note_context_spike_variant":
            continue
        rate, spike = estimate_rate([(t, u) for t, u in hist])
        rates[provider] = rate
        print(f"  {provider:8s} rate={rate:8.3f} units/s spike={spike}")
    spike_hist = fx["consumption_history"]["note_context_spike_variant"]
    rate, spike = estimate_rate([(t, u) for t, u in spike_hist])
    print(f"  acme(spike variant) rate={rate:.3f} units/s spike={spike}  <- context expansion")

    print("\n== Shared pool accounting ==")
    pool = shared_pool_remaining(windows, "acme-shared", now)
    print(f"  acme-shared pool remaining: {pool:,.0f} (min across windows, never summed)")

    print("\n== Protected reserves ==")
    ops = [ContinuityOp(o["kind"], o["estimated_cost"]) for o in fx["continuity_ops"]]
    reserve = continuity_reserve(ops, fx["reserve_margin"])
    print(f"  continuity reserve (checkpoint+recovery+communicate+handoff): {reserve:,.0f}")
    for w in windows:
        print(f"  {w.window_id:12s} allocatable for tasks: {allocatable(w.limit - w.used, reserve):,.0f}")

    print("\n== Exhaustion forecasts ==")
    for w in windows:
        tte = time_to_exhaustion(w, rates.get(w.provider, 0.0), now)
        if tte:
            print(f"  {w.window_id:12s} exhausts in {tte['seconds']:,.0f}s "
                  f"(resets first: {tte['resets_first']})")

    print("\n== Advisory ladder ==")
    alternatives = {"beta": 3_800_000.0, "local": 64_800.0}
    for r in advise(windows, allocations, rates, now, reserve, alternatives):
        print(f"  [{r.severity}] {r.action}: {r.reason}")


if __name__ == "__main__":
    main()