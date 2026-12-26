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
- **Shape-checked before trust.** Arbitrary JSON under `handoffs_root` is not
  ingested as telemetry — a local structural check (schema_version,
  handoff_id, created_by, epistemics shape) must pass first; files that fail
  it are skipped with an error, not partially trusted.
- **No fabricated freshness.** A missing/unparseable `created_at` is skipped
  with an error, never defaulted to collection time — that would read a
  stale handoff as live.
"""

from __future__ import annotations

import json
import os
import re
from typing import Optional

from ..types import Availability, Observation
from .base import AdapterCapabilities, AdapterResult, TelemetryAdapter
from .codex_jsonl import iso_to_epoch

# Minimal, LOCAL structural check (Antigravity review finding H8-3). This is
# deliberately NOT an import of the sibling `handoff_schema` package: the
# forecasting prototype stays stdlib-only and independently testable (see
# module docstrings elsewhere in this tree), and the two packages are only
# loosely coupled by design (design/handoff-schema.md §7: "AEG can ingest the
# file ... using the same digests. No schema change to AEG is required to
# produce handoffs."). These constants mirror handoff_schema/schema.py and
# validate.py's rules 1/2/4 at the time of writing; they exist only to keep
# arbitrary/malformed JSON from being trusted as MEASURED/INFERRED telemetry,
# not to replace the canonical validator for producers/consumers.
_SUPPORTED_SCHEMA_VERSIONS = frozenset({"1.0"})
_REQUIRED_TOP_FIELDS = frozenset({
    "schema_version", "handoff_id", "created_at", "created_by", "status",
    "epistemics",
})
_HANDOFF_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_CREATED_BY_RE = re.compile(r"^[a-z][a-z0-9_-]*:[a-z0-9._-]+$")


def _shape_check_errors(doc: dict) -> list[str]:
    """Reject arbitrary/invalid JSON before it is ingested as a handoff.

    Returns a list of problems (empty == looks like a handoff). Not the
    canonical validator — see module comment above.
    """
    errors = []
    missing = _REQUIRED_TOP_FIELDS - doc.keys()
    if missing:
        errors.append(f"missing required field(s): {sorted(missing)}")
    sv = doc.get("schema_version")
    if sv not in _SUPPORTED_SCHEMA_VERSIONS:
        errors.append(f"unsupported schema_version: {sv!r}")
    hid = doc.get("handoff_id")
    if hid is not None and not (isinstance(hid, str) and _HANDOFF_ID_RE.match(hid)):
        errors.append(f"malformed handoff_id: {hid!r}")
    cb = doc.get("created_by")
    if cb is not None and not (isinstance(cb, str) and _CREATED_BY_RE.match(cb)):
        errors.append(f"malformed created_by: {cb!r}")
    ep = doc.get("epistemics")
    if ep is not None and not isinstance(ep, dict):
        errors.append("epistemics is not an object")
    return errors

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

        shape_errors = _shape_check_errors(doc)
        if shape_errors:
            result.errors.append(
                f"{path}: not a valid handoff document — {'; '.join(shape_errors)}")
            return

        handoff_id = doc.get("handoff_id") or os.path.splitext(os.path.basename(path))[0]
        source = f"handoff-file:{handoff_id}"
        observed_at = iso_to_epoch(doc.get("created_at"))
        if observed_at is None:
            # H8-4: a missing/unparseable created_at must NOT fall back to
            # `now` — that would fabricate freshness (a handoff written years
            # ago would read as live). Honest unknown: skip, report why.
            result.errors.append(
                f"{path}: missing or unparseable created_at; skipping rather "
                "than fabricating freshness from collection time")
            return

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
        presence flag (1.0) — never invented into a float — and the digest
        kind + hash travel in `source` (H8-2: previously both rows were
        identical, carrying neither the kind nor the hash, and — because the
        store's unique constraint is (source, field, observed_at, value,
        unit) — an identical pair could silently collapse to one row on
        insert). `field` stays the fixed, canonical `handoff.checkpoint_digest`
        (the adapter's declared `observation_fields` is a finite, known set;
        the variable part belongs in `source`, which carries free-form
        per-record identity elsewhere in this adapter too, e.g.
        `handoff-file:<id>`). Absent digests emit nothing (UNKNOWN), never a
        fabricated zero.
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
                source=f"{source}:{key}={checkpoint[key]}",
                field=_FIELD_PREFIX + "checkpoint_digest",
                unit="presence",
            ))