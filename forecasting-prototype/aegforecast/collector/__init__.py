"""AEG read-only telemetry collector.

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Prototype (Phase D). Observation-only: no enforcement, no service
restarts, no commercial inference calls.

Components:
- store.py: normalized SQLite store with file/rowid cursors and dedup.
- ingest.py: incremental JSONL tail scanner (parses only new bytes).
- snapshot.py: normalized resource-state snapshot builder with
  live/historical/simulated/unknown classification, freshness,
  provenance and confidence.
- run.py: CLI orchestration (periodic invocation is the caller's job:
  cron, systemd timer, or an agent loop).
"""

from .store import TelemetryStore
from .ingest import JsonlTailScanner, scan_jsonl_root
from .snapshot import build_snapshot

__all__ = ["TelemetryStore", "JsonlTailScanner", "scan_jsonl_root", "build_snapshot"]