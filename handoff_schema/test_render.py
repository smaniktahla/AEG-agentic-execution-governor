"""Acceptance tests for the §7 item 3 handoff Markdown renderer (epic E2).

Covers the E2 acceptance criteria from design/handoff-schema-epic.md:
- rendered Markdown contains every verified/claimed/decision/assumption entry
- the provenance.marker is on the final line
- render(load(json)) is stable (deterministic) and never drops checked fields

Run: python3 -m unittest handoff_schema.test_render -v
"""
from __future__ import annotations

import os
import unittest

from handoff_schema import Handoff, render, render_file

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_HANDOFF = os.path.join(REPO_ROOT, ".aeg", "handoffs", "96661339.json")


def load_real_dict():
    import json
    with open(REAL_HANDOFF, "r", encoding="utf-8") as fh:
        return json.load(fh)


class TestRenderCompleteness(unittest.TestCase):
    def test_all_entries_present(self):
        # E2: every verified/claimed/decision/assumption entry appears in the output.
        d = load_real_dict()
        md = render(d)
        ep = d["epistemics"]
        for v in ep["verified"]:
            self.assertIn(v["claim"], md)
            self.assertIn(v["evidence"], md)
        for c in ep["claimed"]:
            self.assertIn(c["claim"], md)
        for dec in ep["decisions"]:
            self.assertIn(dec["decision"], md)
        for a in ep["assumptions"]:
            self.assertIn(a["assumption"], md)

    def test_marker_is_final_line(self):
        # E2: the provenance.marker is on the final line.
        d = load_real_dict()
        md = render(d)
        last_line = md.rstrip("\n").split("\n")[-1]
        self.assertEqual(last_line, d["provenance"]["marker"])

    def test_section_headings_present(self):
        d = load_real_dict()
        md = render(d)
        for heading in ("## Task", "## Repository state", "## Progress",
                        "## Verified facts", "## Claims (unverified)",
                        "## Decisions", "## Assumptions", "## Open questions",
                        "## Blockers", "## Acceptance criteria", "## Resume"):
            self.assertIn(heading, md)

    def test_claims_flagged_unverified(self):
        # E2: claims are flagged as unverified in the human view.
        d = load_real_dict()
        md = render(d)
        self.assertIn("## Claims (unverified)", md)
        self.assertIn("*verified:* no", md)


class TestRenderDeterminism(unittest.TestCase):
    def test_render_is_stable(self):
        # E2: render(load(json)) is stable — identical input ⇒ identical output.
        d = load_real_dict()
        self.assertEqual(render(d), render(d))

    def test_render_accepts_dict_and_handoff(self):
        # Projection accepts a parsed dict or a typed Handoff; both render identically.
        d = load_real_dict()
        h = Handoff.from_dict(d)
        self.assertEqual(render(d), render(h))

    def test_render_file_matches_render(self):
        # render_file (load+validate+render) equals render of the same doc.
        d = load_real_dict()
        self.assertEqual(render_file(REAL_HANDOFF), render(d))

    def test_no_field_drops(self):
        # E2: never drops checked fields — key identifiers survive the projection.
        d = load_real_dict()
        md = render(d)
        self.assertIn(d["handoff_id"], md)
        self.assertIn(d["created_by"], md)
        self.assertIn(d["task"]["title"], md)
        self.assertIn(d["repository_state"]["branch"], md)


class TestRenderEmptySections(unittest.TestCase):
    def test_empty_lists_render_as_none(self):
        # Honest absence: empty epistemic lists render as _none_, not fabricated text.
        d = load_real_dict()
        original_claim = d["epistemics"]["verified"][0]["claim"]
        for key in ("verified", "claimed", "decisions", "assumptions"):
            d["epistemics"][key] = []
        md = render(d)
        # The four epistemic sections each show the honest-absence marker.
        self.assertGreaterEqual(md.count("_none_"), 4)
        # The original content is gone — absence is shown, never fabricated back.
        self.assertNotIn(original_claim, md)


if __name__ == "__main__":
    unittest.main()