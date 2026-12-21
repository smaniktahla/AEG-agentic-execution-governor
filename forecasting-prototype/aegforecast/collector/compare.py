"""Forecast-vs-actual comparison — P9, corrected per independent review.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Classification is layered so the three questions stay separate:

1. OBSERVED — what the data affirmatively shows about the forecast's quota
   period (reset_confirmed | exhaustion_confirmed | nothing_observed).
2. ASSESSMENT — predictive correctness against the recorded prediction
   (correct | incorrect | undecidable). An undecidable assessment is never
   silently reported as correct or incorrect.
3. EVIDENCE — sufficiency (sufficient | insufficient). Absence of evidence
   is never treated as confirmation, and assessments derived from absence
   are labelled as such.

Period scoping (correctness fix): exhaustion observed in a NEWER quota
period never validates a prediction from the forecast's own period. Only
rows whose reset_at matches the forecast's reset_at (same quota period,
within 1e-6) count as in-period evidence. A rollover to a newer period
proves the forecast's period ENDED — classified as reset_confirmed with an
explicit ambiguity note (the provider stamps a new window on both reset and
exhaustion-then-wait; absence of in-period exhaustion cannot distinguish
them, and the assessment layer says so).

Status: pending (horizon not reached) | evaluated | superseded (period
vanished without verdict-able data).
"""

from __future__ import annotations

import json
from typing import Optional

from .store import TelemetryStore

RESET_TOLERANCE_S = 1e-6

STATUS_PENDING = "pending"
STATUS_EVALUATED = "evaluated"
STATUS_SUPERSEDED = "superseded"

OBSERVED_RESET = "reset_confirmed"
OBSERVED_EXHAUSTION = "exhaustion_confirmed"
OBSERVED_NOTHING = "nothing_observed"

ASSESS_CORRECT = "correct"
ASSESS_INCORRECT = "incorrect"
ASSESS_UNDECIDABLE = "undecidable"

EVIDENCE_SUFFICIENT = "sufficient"
EVIDENCE_INSUFFICIENT = "insufficient"

LEGACY_OUTCOME = {
    OBSERVED_RESET: "reset_confirmed",
    OBSERVED_EXHAUSTION: "exhaustion_confirmed",
    OBSERVED_NOTHING: "no_evidence",
}


def _same_period(row_reset, forecast_reset) -> bool:
    if row_reset is None or forecast_reset is None:
        return False
    return abs(row_reset - forecast_reset) <= RESET_TOLERANCE_S


def _window_history(store: TelemetryStore, provider: str, window_id: str,
                    after: float) -> list[dict]:
    """Rows for the SAME window_id after the forecast time (same-period data)."""
    rows = store.db.execute(
        'select kind, "limit", used, reset_at, pool, observed_at'
        ' from quota_windows where provider = ? and window_id = ?'
        ' and observed_at > ? order by observed_at', (provider, window_id, after)
    ).fetchall()
    keys = ["kind", "limit", "used", "reset_at", "pool", "observed_at"]
    return [dict(zip(keys, r)) for r in rows]


def _newer_period_rows(store: TelemetryStore, provider: str, after: float,
                       reset_gt: float) -> list[dict]:
    """Rows from NEWER quota periods (provider-wide, any window_id).

    Codex window_ids are fixed across periods (reset_at advances); Claude
    window_ids encode the reset epoch (both window_id and reset_at change).
    Filtering by reset_at > forecast reset_at is provider-neutral.
    """
    rows = store.db.execute(
        'select window_id, "limit", used, reset_at, observed_at'
        ' from quota_windows where provider = ? and reset_at > ?'
        ' and observed_at > ? order by observed_at limit 50',
        (provider, reset_gt, after)).fetchall()
    keys = ["window_id", "limit", "used", "reset_at", "observed_at"]
    return [dict(zip(keys, r)) for r in rows]


def compare_forecasts(store: TelemetryStore, now: float) -> list[dict]:
    """Classify every stored forecast against later observations."""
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
        reset_at = f["reset_at"]
        predicted_at = f["predicted_exhaustion_at"]
        resets_before = f["resets_before_exhaustion"]

        history = _window_history(store, f["provider"], f["window_id"],
                                   f["collected_at"])
        in_period = [h for h in history
                     if _same_period(h["reset_at"], reset_at)]
        newer = (_newer_period_rows(store, f["provider"], f["collected_at"],
                                    reset_at) if reset_at is not None else [])

        detail: dict = {"forecast_id": f["id"], "provider": f["provider"],
                        "window_id": f["window_id"]}
        evidence_at: Optional[float] = None
        error_s: Optional[float] = None
        notes: list[str] = []

        status = STATUS_EVALUATED
        observed = OBSERVED_NOTHING
        assessment = ASSESS_UNDECIDABLE
        evidence = EVIDENCE_INSUFFICIENT

        # 1. In-period exhaustion — the only exhaustion evidence that counts.
        exhausted = next(
            (h for h in in_period
             if h["limit"] is not None and h["used"] is not None
             and h["limit"] > 0 and h["used"] >= h["limit"]), None)

        if exhausted:
            observed, evidence = OBSERVED_EXHAUSTION, EVIDENCE_SUFFICIENT
            evidence_at = exhausted["observed_at"]
            detail["evidence"] = {"used": exhausted["used"], "limit": exhausted["limit"]}
            if predicted_at is not None:
                assessment = ASSESS_CORRECT
                error_s = exhausted["observed_at"] - predicted_at
            else:
                notes.append("no predicted exhaustion time recorded; nothing to grade")
        elif newer:
            # The forecast's period ended; a newer period exists and no
            # in-period exhaustion was observed.
            first_newer = newer[0]
            observed, evidence = OBSERVED_RESET, EVIDENCE_SUFFICIENT
            evidence_at = first_newer["observed_at"]
            detail["evidence"] = {"newer_reset_at": first_newer["reset_at"]}
            notes.append(
                "period ended via newer-period stamp; provider stamps new "
                "windows on both reset and exhaustion-then-wait, so absence "
                "of in-period exhaustion alone cannot distinguish them")
            if resets_before:
                assessment = ASSESS_CORRECT
                error_s = 0.0
            elif predicted_at is not None:
                assessment = ASSESS_INCORRECT
                error_s = first_newer["observed_at"] - predicted_at
                notes.append(
                    "exhaustion predicted but period rolled over without "
                    "in-period exhaustion evidence")
        elif reset_at is None:
            # Forecast period cannot be scoped (unknown reset): any later row
            # might belong to a different period. Never validate on it.
            notes.append("forecast reset_at unknown; period unscoped")
            if predicted_at is not None and predicted_at <= now:
                notes.append("horizon passed without scopeable evidence")
                status = STATUS_SUPERSEDED
        elif predicted_at is not None and predicted_at > now:
            status = STATUS_PENDING
            notes.append("prediction horizon not reached")
        else:
            if predicted_at is not None and predicted_at <= now:
                notes.append("horizon passed without in-period evidence; "
                             "absence of data is not confirmation")
            else:
                notes.append("no later in-period observations")

        detail["outcome"] = observed
        detail["status"] = status
        detail["assessment"] = assessment
        detail["evidence"] = evidence
        detail["mode"] = f["mode"]
        detail["notes"] = notes
        results.append({"forecast": f, "status": status, "observed": observed,
                        "assessment": assessment, "evidence": evidence,
                        "evidence_at": evidence_at, "error_s": error_s,
                        "detail": detail,
                        "legacy_outcome": (STATUS_PENDING if status == STATUS_PENDING
                                           else LEGACY_OUTCOME[observed])})
    return results


def persist_outcomes(store: TelemetryStore, results: list[dict],
                     compared_at: float) -> int:
    before = store.db.execute(
        "select count(*) from forecast_outcomes").fetchone()[0]
    store.db.executemany(
        "insert or ignore into forecast_outcomes(forecast_id, compared_at,"
        " outcome, status, observed, assessment, evidence, evidence_at,"
        " evidence_detail, error_s) values(?,?,?,?,?,?,?,?,?,?)",
        [(r["forecast"]["id"], compared_at, r["legacy_outcome"], r["status"],
          r["observed"], r["assessment"], r["evidence"], r["evidence_at"],
          json.dumps(r["detail"]), r["error_s"]) for r in results])
    store.db.commit()
    after = store.db.execute(
        "select count(*) from forecast_outcomes").fetchone()[0]
    return after - before


def summary(results: list[dict]) -> dict:
    """Aggregate over the supplied (latest-per-forecast) verdicts."""
    counts: dict[str, dict[str, int]] = {
        "status": {}, "observed": {}, "assessment": {}, "evidence": {}}
    for r in results:
        for layer, key in (("status", "status"), ("observed", "observed"),
                           ("assessment", "assessment"), ("evidence", "evidence")):
            counts[layer][r[key]] = counts[layer].get(r[key], 0) + 1
    errors = [r["error_s"] for r in results if r["error_s"] is not None]
    return {
        "total": len(results),
        "counts": counts,
        "mean_abs_error_s": (sum(abs(e) for e in errors) / len(errors))
        if errors else None,
        "graded": sum(1 for r in results
                      if r["assessment"] in (ASSESS_CORRECT, ASSESS_INCORRECT)),
    }