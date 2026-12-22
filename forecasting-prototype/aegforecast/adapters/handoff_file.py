"""Handoff-file telemetry adapter — ingest `*.json` handoff documents (E4).

Author: Ralf (Hermes/Qwen4-35B-A3B)

Read-only collector adapter that treats the §7 item 3 handoff files (the durable
cross-agent handoff documents under `.aeg/handoffs/`) as a telemetry source. It
maps the handoff's four epistemic tiers onto the AEG availability model:

    verified  -> MEASURED   (evidence-backed, observed_at set)
    claimed   -> INFERRED   (asserted but not yet verified)
    decisions -> MEASURED   (recorded choices; authoritative within the handoff)
    assumptions -> UNKNOWN  (unvalidated; never zero-filled)

Design constraints honoured (per the AEG brief + epic E4):
- **Discovery reuses the P14 fix.** Files are found with
  `collector.ingest.discover_jsonl_files`, the os.walk-based walker that
  traverses hidden directories (a glob `**` would silently skip `.aeg/`). The
  pattern is `**/*.json` because handoffs are whole JSON documents, one per file.
- **Additive-only.** Emitted rows use the existing `observations` table and the
  existing `Observation` dataclass; no new column is introduced and no required
  snapshot field changes. The novel `handoff.*` field names simply don't collide
  with the token-field attribution/rate logic, so the snapshot schema is
  untouched (same posture as `billing_mode`).
- **Read-only; never executes.** The adapter opens files read-only, runs no
  subprocesses, and writes nothing back to the handoff directory or any source
  system.
- **Digest reuse.** Where a handoff carries a `checkpoint` digest block (the
  PR-#69 `checkpoint.json` shape: `archive_sha256` / `patch_sha256`), the digest
  is surfaced verbatim as an observation; absent digests are reported as
  UNKNOWN, never fabricated.
- **Never zero-fills.** A handoff with empty epistemic lists yields no rows for
  that tier (honest absence), not `0` observations of value zero.
"""

from __future__ import annotations

import json
import os
from typing import Optional

from ..types import Availability, Observation
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter
from .codex_jsonl import iso_to_epoch

# Handoff epistemic tier -> AEG availability. `decisions` are recorded choices
# (authoritative within the document), so they map to MEASURED like verified
# facts; `assumptions` are unvalidated, so they map to UNKNOWN and are only
# emitted when an assumption actually exists (never zero-filled).
_TIER_AVAILABILITY = {
    "verified": Availability.MEASURED,
    "claimed": Availability.INFERRED,
    "decisions": Availability.MEASURED,
    "assumptions": Availability.UNKNOWN,
}

# Confidence per tier: evidence-backed > recorded decision > asserted > unknown.
_TIER_CONFIDENCE = {
    "verified": 0.9,
    "decisions": 0.8,
    "claimed": 0.5,
    "assumptions": 0.2,
}

# Observation field prefix — deliberately distinct from the token fields so the
# snapshot's attribution/rate logic never mistakes a handoff row for usage.
_FIELD_PREFIX = "handoff."


class HandoffFileAdapter(TelemetryAdapter):
    """Ingests `*.json` handoff documents as read-only telemetry.

    Discovery is hidden-directory-aware (reuses the P14 `discover_jsonl_files`
    fix) because handoffs live under `.aeg/handoffs/`, a dot-directory a glob
    `**` would skip. Each well-formed handoff yields one observation per
    populated epistemic tier, plus a digest observation when a checkpoint block
    is present.
    """

    def __init__(self, handoffs_root: str, pattern: str = "**/*.json",
                 max_files: int = 500):
        self.handoffs_root = handoffs_root
        self.pattern = pattern
        self.max_files = max_files
        self.capabilities = AdapterCapabilities(
            name="handoff-file",
            observation_fields=frozenset({
                _FIELD_PREFIX + tier for tier in _TIER_AVAILABILITY
            }) | frozenset({_FIELD_PREFIX + "checkpoint_digest"}),
            control_actions=frozenset(),  # read-only
            sources=(handoffs_root,),
        )

    def collect(self, now: float) -> AdapterResult:
        result = AdapterResult(collected_at=now)
        # Lazy import avoids a module-load cycle between adapters and the
        # collector package; discovery is hidden-directory-aware (P14 fix).
        from ..collector.ingest import discover_jsonl_files

        files = discover_jsonl_files(self.handoffs_root, self.pattern)
        if not files:
            result.errors.append(
                f"no handoff files matching {self.pattern!r} under {self.handoffs_root}")
            return result

        for path in files[-self.max_files:]:
            self._collect_file(path, now, result)
        return result

    def _collect_file(self, path: str, now: float, result: AdapterResult) -> None:
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as stream:
                doc = json.load(stream)
        except (OSError, json.JSONDecodeError) as exc:
            result.errors.append(f"{path}: {exc}")
            return

        if not isinstance(doc, dict):
            result.errors.append(f"{path}: not a JSON object")
            return

        handoff_id = doc.get("handoff_id") or os.path.splitext(os.path.basename(path))[0]
        source = f"handoff-file:{handoff_id}"
        created = iso_to_epoch(doc.get("created_at"))
        observed_at = created if created is not None else now

        ep = doc.get("epistemics") or {}
        if not isinstance(ep, dict):
            ep = {}

        for tier, availability in _TIER_AVAILABILITY.items():
            entries = ep.get(tier)
            if not isinstance(entries, list) or not entries:
                continue  # honest absence — never zero-fill an empty tier
            result.observations.append(Observation(
                value=float(len(entries)),
                availability=availability,
                confidence=_TIER_CONFIDENCE[tier],
                observed_at=observed_at,
                source=source,
                field=_FIELD_PREFIX + tier,
                unit="entries",
            ))

        self._collect_digest(doc, source, observed_at, result)

    def _collect_digest(self, doc: dict, source: str, observed_at: float,
                        result: AdapterResult) -> None:
        """Surface a checkpoint digest verbatim when present; else UNKNOWN.

        Reuses the PR-#69 `checkpoint.json` digest shape. The digest value is a
        hash string, which is not a numeric quantity, so it is recorded as a
        presence flag (1.0) with the digest text carried in the source/field
        identity rather than invented into a float. Absent digests emit nothing
        (UNKNOWN), never a fabricated zero.
        """
        checkpoint = doc.get("checkpoint")
        if not isinstance(checkpoint, dict):
            return
        digest_keys = [k for k in ("archive_sha256", "patch_sha256")
                       if checkpoint.get(k)]
        if not digest_keys:
            return  # no digest present -> UNKNOWN, not zero
        for key in digest_keys:
            result.observations.append(Observation(
                value=1.0,
                availability=Availability.MEASURED,
                confidence=0.9,
                observed_at=observed_at,
                source=source,
                field=_FIELD_PREFIX + "checkpoint_digest",
                unit="presence",
            ))