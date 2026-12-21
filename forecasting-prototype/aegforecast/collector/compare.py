"""Forecast-vs-actual comparison — P9.

Author: Ralf (Hermes/Qwen4-35B-A3B)

For every stored forecast, inspects what ACTUALLY happened to that quota
window afterwards, using only data already in the store:

- subsequent `quota_windows` rows for the same (provider, window_id):
  a later row with a different reset_at proves the window RESET;
  a later row with used >= limit (known-capacity windows only) proves
  EXHAUSTION.
- Classification is honest about evidence: no later rows => "no_evidence"
  (not "correct" — absence of data is not confirmation). A predicted
  exhaustion time still in the future => "pending". A past-due prediction
  with no evidence => "missed" (flagged for review, never silently dropped).

The comparison never fabricates outcomes: unknown stays unknown.
"""

from __future__ import annotations

import json
from typing import Optional

from .store import TelemetryStore


# Outcome vocabulary (deterministic, stable strings).
RESET_CONFIRMED = "reset_confirmed"
EXHAUSTION_CONFIRMED = "exhaustion_confirmed"
PENDING = "pending"
NO_EVIDENCE = "no_evidence"
MISSED = "missed"


def _window_history(store: TelemetryStore, provider: str, window_id: str,
                    after: float) -> list[dict]:
    rows = store.db.execute(
        'select kind, "limit", used, reset_at, pool, observed_at'
        ' from quota_windows where provider = ? and window_id = ?'
        ' and observed_at > ? order by observed_at', (provider, window_id, after)
    ).fetchall()
    keys = ["kind", "limit", "used", "reset_at", "pool", "observed_at"]
    return [dict(zip(keys, r)) for r in rows]


def compare_forecasts(store: TelemetryStore, now: float) -> list[dict]:
    """Classify every stored forecast against later observations.

    Reset evidence: a later row for the same (provider, window_id) whose
    reset_at is STRICTLY LATER than the forecast-time reset_at proves the
    window rolled over into a new period (the provider stamped a new reset).
    Exhaustion evidence: a later row with known capacity where used >= limit.
    Absence of both is "no_evidence" — never treated as confirmation.
    """
    forecasts = store.db.execute(
        "select id, collected_at, provider, window_id, kind, utilization,"
        " time_to_exhaustion_s, resets_before_exhaustion, mode, rate,"
        " predicted_exhaustion_at, reset_at from forecasts order by collected_at"
    ).fetchall()
    fkeys = ["id", "collected_at", "provider", "window_id", "kind",
             "utilization", "time_to_exhaustion_s", "resets_before_exhaustion",
             "mode", "rate", "predicted_exhaustion_at", "reset_at"]

    results: list[dict] = []
    for row in forecasts:
        f = dict(zip(fkeys, row))
        predicted_at = f["predicted_exhaustion_at"]
        history = _window_history(store, f["provider"], f["window_id"],
                                   f["collected_at"])
        outcome = NO_EVIDENCE
        evidence_at: Optional[float] = None
        detail: dict = {"forecast_id": f["id"], "provider": f["provider"],
                        "window_id": f["window_id"]}
        error_s: Optional[float] = None

        if predicted_at is not None and predicted_at > now:
            # Prediction horizon not reached yet — no verdict possible.
            outcome = PENDING
        else:
            exhausted_row = next(
                (h for h in history
                 if h["limit"] is not None and h["used"] is not None
                 and h["limit"] > 0 and h["used"] >= h["limit"]), None)
            rolled_row = next(
                (h for h in history
                 if h["reset_at"] is not None and f["reset_at"] is not None
                 and h["reset_at"] > f["reset_at"]), None)
            if exhausted_row:
                outcome = EXHAUSTION_CONFIRMED
                evidence_at = exhausted_row["observed_at"]
                detail["evidence"] = {"used": exhausted_row["used"],
                                      "limit": exhausted_row["limit"]}
                if predicted_at is not None:
                    error_s = exhausted_row["observed_at"] - predicted_at
            elif rolled_row:
                outcome = RESET_CONFIRMED
                evidence_at = rolled_row["observed_at"]
                detail["evidence"] = {"forecast_reset_at": f["reset_at"],
                                      "actual_reset_at": rolled_row["reset_at"]}
                if f["resets_before_exhaustion"]:
                    # Forecast correctly projected a reset before exhaustion.
                    error_s = 0.0
                elif predicted_at is not None:
                    error_s = rolled_row["observed_at"] - predicted_at
                    detail["note"] = ("forecast projected exhaustion but the "
                                      "window reset first")
            elif predicted_at is not None and predicted_at <= now:
                outcome = MISSED
                detail["note"] = "prediction horizon passed with no follow-up evidence"

        detail["outcome"] = outcome
        detail["mode"] = f["mode"]
        results.append({"forecast": f, "outcome": outcome,
                        "evidence_at": evidence_at, "detail": detail,
                        "error_s": error_s})
    return results


def persist_outcomes(store: TelemetryStore, results: list[dict],
                     compared_at: float) -> int:
    before = store.db.execute(
        "select count(*) from forecast_outcomes").fetchone()[0]
    store.db.executemany(
        "insert or ignore into forecast_outcomes(forecast_id, compared_at,"
        " outcome, evidence_at, evidence_detail, error_s)"
        " values(?,?,?,?,?,?)",
        [(r["forecast"]["id"], compared_at, r["outcome"], r["evidence_at"],
          json.dumps(r["detail"]), r["error_s"]) for r in results])
    store.db.commit()
    after = store.db.execute(
        "select count(*) from forecast_outcomes").fetchone()[0]
    return after - before


def summary(results: list[dict]) -> dict:
    """Aggregate outcomes for the snapshot/dashboard."""
    counts: dict[str, int] = {}
    for r in results:
        counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
    errors = [r["error_s"] for r in results if r["error_s"] is not None]
    return {
        "total": len(results),
        "counts": counts,
        "mean_abs_error_s": (sum(abs(e) for e in errors) / len(errors))
        if errors else None,
        "evaluated": sum(1 for r in results
                         if r["outcome"] in (RESET_CONFIRMED,
                                             EXHAUSTION_CONFIRMED, MISSED)),
    }