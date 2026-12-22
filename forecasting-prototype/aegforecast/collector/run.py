"""AEG collector CLI — periodic, observation-only ingestion + snapshot.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Usage:
    python3 -m aegforecast.collector.run --config collector.json

Reads a JSON config listing sources (hermes state.db, codex/claude JSONL
roots), ingests incrementally into the normalized store, writes the
resource-state snapshot JSON for the dashboard, and records errors.
Never writes to source systems; never calls commercial inference.

Scheduling is the caller's choice (cron/systemd/agent loop). This module
is a one-shot run: start it periodically.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

from ..adapters import (AntigravityTranscriptAdapter, ClaudeJsonlAdapter,
                        CodexJsonlAdapter, HandoffFileAdapter, HermesStateAdapter)
from ..adapters.base import AdapterResult
from ..types import ContinuityOp
from . import build_snapshot
from .store import TelemetryStore
from .ingest import scan_jsonl_root


def _load_config(path: str) -> dict:
    with open(path) as stream:
        return json.load(stream)


def run_once(config: dict, now: float) -> dict:
    store_path = os.path.expanduser(config.get("store_path", "telemetry.db"))
    snapshot_path = os.path.expanduser(config.get("snapshot_path", "snapshot.json"))
    store = TelemetryStore(store_path)
    errors: list[str] = []
    ingested: dict[str, int] = {}
    observe_cadence = float(config.get("observe_cadence_s", 900))
    try:
        # --- canonical semantics (consumers must read, not hard-code) -------
        from .snapshot import LIVE_WINDOW_S, SNAPSHOT_SCHEMA_VERSION
        store.record_semantics(LIVE_WINDOW_S, observe_cadence,
                               schema_version=SNAPSHOT_SCHEMA_VERSION)
        # --- Hermes state.db (incremental via rowid cursors) ---------------
        hermes_cfg = config.get("hermes_state_db")
        if hermes_cfg:
            adapter = HermesStateAdapter(os.path.expanduser(hermes_cfg["path"]))
            result = adapter.collect(
                now,
                after_usage_rowid=int(store.get_state("hermes_usage_rowid", "0")),
                after_msg_rowid=int(store.get_state("hermes_msg_rowid", "0")),
            )
            store.insert_observations(result.observations, now)
            for key in ("usage_rowid", "msg_rowid"):
                if key in result.cursors:
                    store.set_state(f"hermes_{key}", str(result.cursors[key]))
            errors.extend(result.errors)

        # --- Codex / Claude / Antigravity JSONL roots (byte cursors) ---------
        from .ingest import scan_jsonl_root

        for kind, root_key, adapter_cls, pattern in (
                ("codex", "codex_sessions_root", CodexJsonlAdapter, "**/*.jsonl"),
                ("claude", "claude_projects_root", ClaudeJsonlAdapter, "**/*.jsonl"),
                ("antigravity", "antigravity_brain_root",
                 AntigravityTranscriptAdapter, "**/transcript.jsonl")):
            root = config.get(root_key)
            if not root:
                continue
            root = os.path.expanduser(root)
            adapter = adapter_cls(root)
            # incremental pass: adapters' record processors on new bytes only
            inc = AdapterResult(collected_at=now)

            def process(record: dict, res: AdapterResult, _a=adapter, _now=now) -> None:
                _a.process_record(record, _now, res)

            counts = scan_jsonl_root(root, store, process, inc, pattern=pattern)
            store.insert_observations(inc.observations, now)
            store.insert_windows(inc.windows, now)
            errors.extend(inc.errors)
            for p, c in counts.items():
                ingested[f"{kind}:{os.path.relpath(p, root)}"] = c

        # --- Handoff files (E4: hidden-dir-safe discovery, additive) ---------
        # Whole JSON documents (not JSONL tails), so a full collect rather than
        # scan_jsonl_root. Optional: only runs when handoffs_root is configured,
        # leaving existing configs untouched. Additive: handoff.* field names
        # never collide with the token-field attribution/rate logic.
        handoffs_root = config.get("handoffs_root")
        if handoffs_root:
            h_adapter = HandoffFileAdapter(os.path.expanduser(handoffs_root))
            h_result = h_adapter.collect(now)
            store.insert_observations(h_result.observations, now)
            errors.extend(h_result.errors)
            if h_result.observations:
                ingested["handoff-file"] = len(h_result.observations)

        # --- Hermes agent.log context/compaction telemetry (local only) -----
        agent_log = config.get("agent_log")
        if agent_log:
            from .context_telemetry import AgentLogContextScanner
            scanner = AgentLogContextScanner(store, os.path.expanduser(agent_log))
            ctx_result = AdapterResult(collected_at=now)
            n = scanner.scan(ctx_result, now)
            store.insert_observations(ctx_result.observations, now)
            errors.extend(ctx_result.errors)
            if n:
                ingested["agent-log"] = n

        # --- reserves ---------------------------------------------------------
        ops = [ContinuityOp(o["kind"], float(o["estimated_cost"]),
                            o.get("note", ""))
               for o in config.get("continuity_ops", [])]

        snapshot = build_snapshot(store, now, continuity_ops=ops or None,
                                   simulated_sources=set(config.get("simulated_sources", [])),
                                   observe_cadence_s=observe_cadence)
        snapshot["errors"] = "; ".join(errors) if errors else ""
        snapshot["ingested_this_run"] = ingested
        store.set_state("last_errors", snapshot["errors"])

        # advise()/forecasts key rates by provider; collapse source-keyed
        # rates to a per-provider median so bursts don't dominate.
        # FORECASTS USE THE CURRENT RATE (robust, spike-rebaselined):
        # exhaustion projections must reflect the present consumption regime,
        # not a 24h average that a recent burst has already invalidated.
        # The v2-compat `units_per_second` (24h average) stays available for
        # historical comparison but is not what predictions are based on.
        from ..engine import advise
        from ..types import QuotaWindow
        prov_rates: dict[str, list[float]] = {}
        for source, r in snapshot["rates"].items():
            cur = r.get("current", {}).get("units_per_second")
            rate = cur if cur is not None else r["units_per_second"]
            if rate is None:
                continue
            prov = source.split(":", 1)[0].split("-jsonl", 1)[0]
            prov_rates.setdefault(prov, []).append(rate)
        rates = {p: sorted(v)[len(v) // 2] for p, v in prov_rates.items()}

        # --- forecast persistence (for forecast-vs-actual comparison) --------
        store.insert_forecasts([
            {"collected_at": now, "provider": w["provider"],
             "window_id": w["window_id"], "kind": w["kind"],
             "utilization": w["utilization"],
             "time_to_exhaustion_s": w["time_to_exhaustion_s"],
             "resets_before_exhaustion": w["resets_before_exhaustion"],
             "mode": w["mode"],
             "rate": rates.get(w["provider"]),
             "predicted_exhaustion_at": (
                 now + w["time_to_exhaustion_s"]
                 if w["time_to_exhaustion_s"] is not None else None),
             "reset_at": w["reset_at"]}
            for w in snapshot["windows"]])

        # --- hypothetical governor decisions (advisory only, recorded) -------
        quota_objs = [
            QuotaWindow(w["window_id"], w["provider"], w["kind"],
                        w["limit"], w["used"], w["reset_at"], None)
            for w in snapshot["windows"]]
        decisions = advise(quota_objs, [], rates, now,
                           reserve=snapshot["reserves"]["total"] if snapshot["reserves"] else 0.0)
        store.insert_decisions([
            {"collected_at": now, "action": r.action, "severity": r.severity,
             "reason": r.reason, "details": r.details}
            for r in decisions])
        snapshot["hypothetical_decisions"] = [
            {"action": r.action, "severity": r.severity, "reason": r.reason,
             "details": r.details} for r in decisions]

        store.record_health(now, ingested, errors)
        snapshot["health"] = store.health()

        # --- forecast-vs-actual comparison -----------------------------------
        # Aggregation uses the LATEST verdict per unique forecast (window
        # function); full verdict history stays in forecast_outcomes and
        # transitions surface only the deltas.
        from .compare import compare_forecasts, persist_outcomes, summary
        results = compare_forecasts(store, now)
        persist_outcomes(store, results, now)
        latest = store.latest_forecast_outcomes()
        snapshot["forecast_vs_actual"] = {
            "summary": summary(latest),
            "latest": [
                {"forecast_id": r["forecast_id"], "provider": r["provider"],
                 "window_id": r["window_id"], "collected_at": r["collected_at"],
                 "compared_at": r["compared_at"], "status": r["status"],
                 "observed": r["observed"], "assessment": r["assessment"],
                 "evidence": r["evidence"], "evidence_at": r["evidence_at"],
                 "predicted_exhaustion_at": r.get("predicted_exhaustion_at"),
                 "error_s": r["error_s"]}
                for r in latest[:20]],
            "transitions": store.forecast_outcome_transitions(limit=20),
        }
        store.commit()

        with open(snapshot_path, "w") as stream:
            json.dump(snapshot, stream, indent=1, sort_keys=True)
        return snapshot
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AEG telemetry collector (one-shot)")
    parser.add_argument("--config", required=True, help="collector config JSON")
    parser.add_argument("--now", type=float, default=None,
                        help="override collection epoch (determinism/tests)")
    args = parser.parse_args(argv)
    now = args.now if args.now is not None else time.time()
    snapshot = run_once(_load_config(args.config), now)
    windows = len(snapshot.get("windows", []))
    rates = len(snapshot.get("rates", {}))
    print(f"snapshot written: {windows} windows, {rates} rate sources, "
          f"errors: {snapshot.get('errors') or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())