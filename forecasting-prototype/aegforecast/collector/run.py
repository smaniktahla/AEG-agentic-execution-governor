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

from ..adapters import ClaudeJsonlAdapter, CodexJsonlAdapter, HermesStateAdapter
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
    try:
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

        # --- Codex / Claude JSONL roots (incremental via byte cursors) ------
        from .ingest import scan_jsonl_root

        for kind, root_key, adapter_cls in (
                ("codex", "codex_sessions_root", CodexJsonlAdapter),
                ("claude", "claude_projects_root", ClaudeJsonlAdapter)):
            root = config.get(root_key)
            if not root:
                continue
            root = os.path.expanduser(root)
            adapter = adapter_cls(root)
            # incremental pass: adapters' record processors on new bytes only
            inc = AdapterResult(collected_at=now)

            def process(record: dict, res: AdapterResult, _a=adapter, _now=now) -> None:
                _a.process_record(record, _now, res)

            counts = scan_jsonl_root(root, store, process, inc)
            store.insert_observations(inc.observations, now)
            store.insert_windows(inc.windows, now)
            errors.extend(inc.errors)
            for p, c in counts.items():
                ingested[f"{kind}:{os.path.relpath(p, root)}"] = c

        # --- reserves ---------------------------------------------------------
        ops = [ContinuityOp(o["kind"], float(o["estimated_cost"]),
                            o.get("note", ""))
               for o in config.get("continuity_ops", [])]

        snapshot = build_snapshot(store, now, continuity_ops=ops or None,
                                   simulated_sources=set(config.get("simulated_sources", [])))
        snapshot["errors"] = "; ".join(errors) if errors else ""
        snapshot["ingested_this_run"] = ingested
        store.set_state("last_errors", snapshot["errors"])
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