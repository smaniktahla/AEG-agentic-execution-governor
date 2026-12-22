"""End-to-end verification of the Phase D enrichment (v3 schema).

Runs the collector pipeline twice against the repo's demo fixtures +
the real read-only Hermes state.db (read-only source; temp store only),
then checks: idempotence, v3 field presence, v2 compatibility, and
determinism of snapshot construction for a fixed `now`.
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aegforecast.collector.run import run_once
from aegforecast.collector.snapshot import build_snapshot
from aegforecast.collector.store import TelemetryStore

BASE = "/home/salil/hermes-ralf-webapp/work/aeg"
NOW = time.time()

tmp = tempfile.mkdtemp(prefix="aeg-verify-")
config = {
    "store_path": os.path.join(tmp, "telemetry.db"),
    "snapshot_path": os.path.join(tmp, "snapshot.json"),
    "codex_sessions_root": os.path.join(BASE, "fixtures", "demo-codex-sessions"),
    "claude_projects_root": os.path.join(BASE, "fixtures", "demo-claude-projects"),
    "hermes_state_db": {"path": "/home/salil/hermes-ralf-webapp/profile/state.db"},
    "simulated_sources": [],
    "continuity_ops": [
        {"kind": "checkpoint", "estimated_cost": 500},
        {"kind": "recovery", "estimated_cost": 800},
        {"kind": "communicate", "estimated_cost": 300},
        {"kind": "handoff", "estimated_cost": 1200},
    ],
}

print("== run 1 ==")
snap1 = run_once(config, NOW)
print("errors:", snap1["errors"] or "none")

print("== run 2 (idempotence) ==")
snap2 = run_once(config, NOW + 10)
print("errors:", snap2["errors"] or "none")
ing = {k: v for k, v in snap2["ingested_this_run"].items() if v}
print("non-zero ingested on run 2:", ing or "NONE (good)")
assert not ing, f"run 2 re-ingested data: {ing}"

# --- v3 field presence -------------------------------------------------------
w = snap1["windows"][0] if snap1["windows"] else None
checks = {
    "schema_version == 3": snap1["schema_version"] == 3,
    "semantics.schema_version == 3": snap1["semantics"]["schema_version"] == 3,
    "semantics.current_rate_window_s present":
        "current_rate_window_s" in snap1["semantics"],
    "window rate_basis": w is None or w.get("rate_basis") == "current_robust",
    "window rate fields": w is None or all(
        k in w for k in ("rate_source", "rate_spike_detected", "rate_confidence")),
}
src = next(iter(snap1["rates"]))
r = snap1["rates"][src]
checks["rate block current/historical"] = all(
    k in r for k in ("current", "historical"))
checks["rate v2 compat units_per_second+sample_count"] = all(
    k in r for k in ("units_per_second", "sample_count"))
checks["rate confidence/provenance"] = (
    "confidence" in r and r["provenance"] == src)
att = next(iter(snap1["attribution"].values())) if snap1["attribution"] else {}
model = next(iter(att.values())) if att else {}
checks["attribution cache/reasoning/api_calls"] = all(
    k in model for k in ("cache_read", "cache_write", "reasoning",
                         "api_calls", "tokens_total", "provenance", "confidence"))
ctx = snap1["context"]["active"]
if ctx:
    field = next(iter(ctx))
    entry = ctx[field]["by_source"].get(next(iter(ctx[field]["by_source"])), {})
    checks["context confidence/provenance"] = (
        "confidence" in entry and "provenance" in entry)
else:
    checks["context confidence/provenance"] = True  # no context rows; n/a
for name, ok in checks.items():
    print(("PASS" if ok else "FAIL"), name)
assert all(checks.values()), "some v3 checks failed"

# --- determinism: same store, same now => byte-identical snapshot -----------
store = TelemetryStore(config["store_path"])
a = json.dumps(build_snapshot(store, NOW), sort_keys=True)
b = json.dumps(build_snapshot(store, NOW), sort_keys=True)
ha, hb = hashlib.sha256(a.encode()).hexdigest(), hashlib.sha256(b.encode()).hexdigest()
store.close()
print("determinism:", "PASS" if ha == hb else "FAIL", ha[:16])
assert ha == hb

print("ALL CHECKS PASSED")
shutil.rmtree(tmp)