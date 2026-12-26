"""AEG handoff-file adapter tests — E4 acceptance criteria.

Author: Ralf (Hermes/Qwen4-35B-A3B)

Covers:
- E4 acceptance 1: collector discovers handoff files the same way it discovers
  JSONL (hidden-directory-safe walk, reusing discover_jsonl_files / P14 fix).
- E4 acceptance 2: ingesting a handoff adds no new required column to the
  snapshot (additive-only, like billing_mode).
- Design: epistemic tiers map onto the availability model; read-only; never
  zero-fills; checkpoint digests reused where present; deterministic.

Run: python3 -m unittest discover -s tests -v   (from prototype root)
"""

import json
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone

from aegforecast.adapters import HandoffFileAdapter
from aegforecast.collector.snapshot import build_snapshot
from aegforecast.collector.store import TelemetryStore
from aegforecast.types import Availability

# Contract rule #6 (snapshot-api-contract.md) / H8-5: fixtures must be
# time.time()-relative, not a fixed epoch — a fixed NOW drifts against a
# hardcoded created_at and silently flips live/historical classification.
# NOW is captured at import; created_at derives from the SAME epoch (minus a
# small offset so it's unambiguously in the past relative to NOW) so
# observed_at (which the adapter takes from created_at) and `now` stay
# consistent no matter when the suite runs.
NOW = time.time()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_CREATED_AT = _iso(NOW - 60.0)
_DELETE = object()  # sentinel: TestShapeCheckAndFreshness._rewrite(key=_DELETE)


def write_handoff(root: str, handoff_id: str, *, epistemics: dict | None = None,
                  created_at: str = _CREATED_AT,
                  checkpoint: dict | None = None) -> str:
    """Write a handoff JSON under <root>/.aeg/handoffs/<id>.json (hidden dir)."""
    handoffs_dir = os.path.join(root, ".aeg", "handoffs")
    os.makedirs(handoffs_dir, exist_ok=True)
    doc = {
        "schema_version": "1.0",
        "handoff_id": handoff_id,
        "created_at": created_at,
        "created_by": "ralf:qwen4-35b-a3b",
        "status": "active",
        "epistemics": epistemics if epistemics is not None else {
            "verified": [{"claim": "c", "evidence": "e", "verified_at": created_at}],
            "claimed": [{"claim": "c", "by": "ralf", "confidence": "high"}],
            "decisions": [{"decision": "d", "by": "owner"}],
            "assumptions": [{"assumption": "a", "status": "needs_validation"}],
        },
        "open_questions": [], "blockers": [], "acceptance_criteria": [],
        "resume": {"entry_point": "", "first_actions": []},
        "authority": {"expands_authority": False},
        "provenance": {"author_label": "", "marker": ""},
    }
    if checkpoint is not None:
        doc["checkpoint"] = checkpoint
    path = os.path.join(handoffs_dir, f"{handoff_id}.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)
    return path


class TestHandoffDiscovery(unittest.TestCase):
    """E4 acceptance 1 — hidden-directory-safe discovery (P14 fix reused)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_discovers_handoffs_under_hidden_directory(self):
        # Handoffs live under .aeg/ — a dot-directory a glob ** would skip.
        # The os.walk-based discover_jsonl_files must find them.
        write_handoff(self.tmp, "aaaa1111")
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        self.assertTrue(result.errors_or_empty(), result.errors)
        self.assertGreater(len(result.observations), 0)

    def test_discovery_reuses_discover_jsonl_files(self):
        # The adapter's discovery must be the hidden-dir-safe walker, not glob.
        # Verify by placing a handoff one level up and pointing the adapter at
        # a root that requires traversing the hidden .aeg dir.
        write_handoff(self.tmp, "bbbb2222")
        # Point at .aeg (parent of handoffs/) with **/*.json — must traverse
        # into handoffs/ and find the file. A glob ** would skip .aeg entirely.
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg"),
                                     pattern="**/*.json")
        result = adapter.collect(now=NOW)
        self.assertTrue(result.errors_or_empty(), result.errors)
        self.assertGreater(len(result.observations), 0)

    def test_missing_root_reports_error_not_zeros(self):
        adapter = HandoffFileAdapter(tempfile.mkdtemp())
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())


class TestEpistemicMapping(unittest.TestCase):
    """Design — epistemic tiers map onto the availability model."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_tier_availability_mapping(self):
        write_handoff(self.tmp, "cccc3333")
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        by_field = {o.field: o for o in result.observations}
        self.assertEqual(by_field["handoff.verified"].availability,
                         Availability.MEASURED)
        self.assertEqual(by_field["handoff.claimed"].availability,
                         Availability.INFERRED)
        self.assertEqual(by_field["handoff.decisions"].availability,
                         Availability.MEASURED)
        self.assertEqual(by_field["handoff.assumptions"].availability,
                         Availability.UNKNOWN)

    def test_tier_values_are_entry_counts(self):
        write_handoff(self.tmp, "dddd4444", epistemics={
            "verified": [
                {"claim": "v1", "evidence": "e1", "verified_at": _CREATED_AT},
                {"claim": "v2", "evidence": "e2", "verified_at": _CREATED_AT},
            ],
            "claimed": [], "decisions": [], "assumptions": [],
        })
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        by_field = {o.field: o for o in result.observations}
        self.assertEqual(by_field["handoff.verified"].value, 2.0)
        # empty tiers emit nothing (honest absence, never zero-filled)
        self.assertNotIn("handoff.claimed", by_field)
        self.assertNotIn("handoff.decisions", by_field)
        self.assertNotIn("handoff.assumptions", by_field)

    def test_never_zero_fills_all_empty_handoff(self):
        write_handoff(self.tmp, "eeee5555", epistemics={
            "verified": [], "claimed": [], "decisions": [], "assumptions": [],
        })
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)


class TestAdditiveSnapshot(unittest.TestCase):
    """E4 acceptance 2 — ingesting adds no new required snapshot column."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store_path = os.path.join(self.tmp, "t.db")

    def test_schema_version_unchanged_after_ingest(self):
        store = TelemetryStore(self.store_path)
        try:
            write_handoff(self.tmp, "ffff6666")
            adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
            result = adapter.collect(now=NOW)
            store.insert_observations(result.observations, NOW)
            store.commit()

            before = build_snapshot(store, NOW)
            # Ingest again (idempotent) and confirm schema stability.
            store.insert_observations(result.observations, NOW)
            store.commit()
            after = build_snapshot(store, NOW)

            self.assertEqual(after["schema_version"], before["schema_version"])
            self.assertEqual(after["schema_version"], 3)
        finally:
            store.close()

    def test_handoff_observations_not_counted_as_tokens(self):
        store = TelemetryStore(self.store_path)
        try:
            write_handoff(self.tmp, "aaff7777", epistemics={
                "verified": [{"claim": "v", "evidence": "e",
                              "verified_at": _CREATED_AT}],
                "claimed": [], "decisions": [], "assumptions": [],
            })
            adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
            result = adapter.collect(now=NOW)
            store.insert_observations(result.observations, NOW)
            store.commit()

            snap = build_snapshot(store, NOW)
            # H8-1: handoff-file sources carry no tokens.input observations
            # at all, so they must not appear as ghost (zero-valued,
            # mode="unknown") entries in the token attribution/rates/
            # freshness pools — those pools are for sources that DO report
            # tokens. Absence here, not a zeroed presence, is the fix.
            self.assertNotIn("handoff-file", snap["attribution"])
            self.assertFalse(
                any(s.startswith("handoff-file:") for s in snap["rates"]))
            self.assertFalse(
                any(s.startswith("handoff-file:") for s in snap["freshness"]))
        finally:
            store.close()


class TestReadOnlyAndDigests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_capabilities_are_read_only(self):
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        caps = adapter.capabilities
        self.assertEqual(caps.control_actions, frozenset())
        self.assertFalse(caps.supports("control:serialize"))
        self.assertTrue(caps.supports("observation:handoff.verified"))
        self.assertFalse(caps.supports("observation:tokens.input"))

    def test_checkpoint_digest_reused_when_present(self):
        write_handoff(self.tmp, "bbff8888", checkpoint={
            "archive_sha256": "a" * 64, "patch_sha256": "b" * 64,
        })
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        digest_obs = [o for o in result.observations
                      if o.field == "handoff.checkpoint_digest"]
        self.assertEqual(len(digest_obs), 2)  # archive + patch
        self.assertEqual(digest_obs[0].availability, Availability.MEASURED)
        # H8-2: the two digest rows must be distinguishable and must carry
        # the actual hash — not two identical presence flags with neither
        # the digest kind nor the hash recorded (and which, under the
        # store's (source, field, observed_at, value, unit) unique
        # constraint, could silently collapse to one row).
        sources = {o.source for o in digest_obs}
        self.assertEqual(len(sources), 2)
        self.assertTrue(any("archive_sha256=" + "a" * 64 in s for s in sources))
        self.assertTrue(any("patch_sha256=" + "b" * 64 in s for s in sources))

    def test_no_digest_emits_nothing(self):
        write_handoff(self.tmp, "ccff9999")  # no checkpoint block
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        result = adapter.collect(now=NOW)
        digest_obs = [o for o in result.observations
                      if o.field == "handoff.checkpoint_digest"]
        self.assertEqual(len(digest_obs), 0)

    def test_deterministic(self):
        write_handoff(self.tmp, "ddff0000")
        adapter = HandoffFileAdapter(os.path.join(self.tmp, ".aeg", "handoffs"))
        r1 = adapter.collect(now=NOW)
        r2 = adapter.collect(now=NOW)
        self.assertEqual(r1.observations, r2.observations)

    def test_malformed_json_skipped_with_error(self):
        handoffs_dir = os.path.join(self.tmp, ".aeg", "handoffs")
        os.makedirs(handoffs_dir, exist_ok=True)
        with open(os.path.join(handoffs_dir, "bad.json"), "w") as fh:
            fh.write("{not json")
        adapter = HandoffFileAdapter(handoffs_dir)
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())
        self.assertIn("bad.json", result.errors[0])


class TestShapeCheckAndFreshness(unittest.TestCase):
    """H8-3 (validate before ingest) and H8-4 (no fabricated freshness)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.handoffs_dir = os.path.join(self.tmp, ".aeg", "handoffs")
        os.makedirs(self.handoffs_dir, exist_ok=True)

    def test_arbitrary_json_is_not_ingested_as_a_handoff(self):
        # Valid JSON, but not a conformant handoff document (no required
        # fields at all) — must be skipped with an error, not trusted as
        # MEASURED/INFERRED telemetry.
        with open(os.path.join(self.handoffs_dir, "notahandoff.json"), "w") as fh:
            json.dump({"foo": "bar"}, fh)
        adapter = HandoffFileAdapter(self.handoffs_dir)
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())
        self.assertIn("notahandoff.json", result.errors[0])

    def _rewrite(self, path: str, **overrides) -> None:
        with open(path) as fh:
            doc = json.load(fh)
        for key, value in overrides.items():
            if value is _DELETE:
                doc.pop(key, None)
            else:
                doc[key] = value
        with open(path, "w") as fh:
            json.dump(doc, fh)

    def test_unsupported_schema_version_is_rejected(self):
        write_handoff(self.tmp, "eeff1111")
        path = os.path.join(self.handoffs_dir, "eeff1111.json")
        self._rewrite(path, schema_version="99.0")
        adapter = HandoffFileAdapter(self.handoffs_dir)
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())

    def test_missing_created_at_skipped_not_fabricated_as_live(self):
        write_handoff(self.tmp, "ffaa2222")
        path = os.path.join(self.handoffs_dir, "ffaa2222.json")
        self._rewrite(path, created_at=_DELETE)
        adapter = HandoffFileAdapter(self.handoffs_dir)
        result = adapter.collect(now=NOW)
        # Must NOT default to `now` (which would fabricate a "live" handoff
        # out of a document with no timestamp at all).
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())
        self.assertIn("ffaa2222.json", result.errors[0])

    def test_unparseable_created_at_skipped_not_fabricated_as_live(self):
        write_handoff(self.tmp, "aabb3333")
        path = os.path.join(self.handoffs_dir, "aabb3333.json")
        self._rewrite(path, created_at="not-a-date")
        adapter = HandoffFileAdapter(self.handoffs_dir)
        result = adapter.collect(now=NOW)
        self.assertEqual(len(result.observations), 0)
        self.assertFalse(result.errors_or_empty())


if __name__ == "__main__":
    unittest.main()