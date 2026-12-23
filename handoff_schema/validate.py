"""Deterministic validator for the §7 item 3 handoff schema (v1.0).

Pure function: identical input ⇒ identical result. No network, no LLM, no
clock-dependent branching (timestamps are compared for ordering only, never to
decide "is this valid now"). Structural checks only — it never judges whether a
claim is *true*; that stays with the owner ("authorship is never authorization").

Implements the 10 structural rules in design/handoff-schema.md §5, plus rule 11
(`reassignment-gate`, epic E5 / acceptance T20): a handoff whose protocol marker
names a ``next`` agent different from ``from`` is a reassignment and must carry
an unresolved ``gate: "owner"`` blocker until the owner approves it. The marker
remains a signal, never authorization (rule 8 pins ``expands_authority`` false;
rule 11 adds the owner gate on top).
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable

try:  # package context (imported, or `python3 -m handoff_schema.validate`)
    from .schema import (
        BLOCKER_GATE_VALUES,
        REQUIRED_TOP_FIELDS,
        SCHEMA_VERSION,
        SUPPORTED_VERSIONS,
        WORKTREE_VALUES,
    )
    from .reassign import parse_marker
except ImportError:  # direct-script context (`python3 handoff_schema/validate.py`)
    import os as _os
    import sys as _sys

    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
    from handoff_schema.schema import (
        BLOCKER_GATE_VALUES,
        REQUIRED_TOP_FIELDS,
        SCHEMA_VERSION,
        SUPPORTED_VERSIONS,
        WORKTREE_VALUES,
    )
    from handoff_schema.reassign import parse_marker

_HANDOFF_ID_RE = re.compile(r"^[0-9a-f]{8}$")
# <agent>:<model> — reuses the Observation.source convention.
_CREATED_BY_RE = re.compile(r"^[a-z][a-z0-9_-]*:[a-z0-9._-]+$")


class HandoffError(Exception):
    """A validation failure. Message is stable/greppable: '[handoff] <rule> at <path>'."""

    def __init__(self, rule: str, path: str, detail: str = ""):
        self.rule = rule
        self.path = path
        self.detail = detail
        suffix = f": {detail}" if detail else ""
        super().__init__(f"[handoff] {rule} at {path}{suffix}")


def _require(cond: bool, rule: str, path: str, detail: str = "") -> None:
    if not cond:
        raise HandoffError(rule, path, detail)


def _is_list(v: Any) -> bool:
    return isinstance(v, list)


def validate(doc: Any) -> bool:
    """Return True iff *doc* (already-parsed JSON object) is a valid v1.0 handoff.
    Raises HandoffError on the first violation (deterministic order)."""
    _require(isinstance(doc, dict), "type", "$", "document must be a JSON object")

    # Rule 1 — version gate.
    sv = doc.get("schema_version")
    _require(sv in SUPPORTED_VERSIONS, "version", "$.schema_version",
             f"unsupported {sv!r}; supported {sorted(SUPPORTED_VERSIONS)}")

    # Rule 2 — required top-level keys + basic types.
    missing = sorted(REQUIRED_TOP_FIELDS - set(doc.keys()))
    _require(not missing, "required-keys", "$", f"missing {missing}")
    for key in ("task", "repository_state", "progress", "epistemics", "resume",
                "authority", "provenance"):
        _require(isinstance(doc.get(key), dict), "type", f"$.{key}", "must be an object")
    for key in ("open_questions", "blockers", "acceptance_criteria"):
        _require(_is_list(doc.get(key)), "type", f"$.{key}", "must be a list")

    # Rule 3 — handoff_id format.
    hid = doc.get("handoff_id")
    _require(isinstance(hid, str) and _HANDOFF_ID_RE.match(hid) is not None,
             "handoff-id", "$.handoff_id", f"must match ^[0-9a-f]{{8}}$, got {hid!r}")

    # Rule 4 — created_by <agent>:<model>.
    cb = doc.get("created_by")
    _require(isinstance(cb, str) and _CREATED_BY_RE.match(cb) is not None,
             "created-by", "$.created_by", f"must be <agent>:<model>, got {cb!r}")

    # Rule 5 — dirty worktree requires listed uncommitted paths.
    rs = doc["repository_state"]
    wt = rs.get("worktree")
    _require(wt in WORKTREE_VALUES, "worktree-enum", "$.repository_state.worktree",
             f"must be 'clean' or 'dirty', got {wt!r}")
    if wt == "dirty":
        up = rs.get("uncommitted_paths")
        _require(_is_list(up) and len(up) > 0, "dirty-worktree",
                 "$.repository_state.uncommitted_paths",
                 "dirty worktree requires a non-empty uncommitted_paths list")

    # Rules 6/7/9 — epistemic separation.
    ep = doc["epistemics"]
    for key in ("verified", "claimed", "decisions", "assumptions"):
        _require(_is_list(ep.get(key)), "type", f"$.epistemics.{key}", "must be a list")
    for i, v in enumerate(ep["verified"]):
        _require(isinstance(v, dict) and v.get("evidence") and v.get("verified_at"),
                 "verified-evidence", f"$.epistemics.verified[{i}]",
                 "verified entry requires non-empty evidence AND verified_at")
    for i, c in enumerate(ep["claimed"]):
        _require(isinstance(c, dict) and c.get("verified_at") is None,
                 "claimed-unverified", f"$.epistemics.claimed[{i}]",
                 "claimed entry must have verified_at == null (otherwise promote to verified)")
    for i, d in enumerate(ep["decisions"]):
        _require(isinstance(d, dict) and d.get("decision") and d.get("by"),
                 "decision-shape", f"$.epistemics.decisions[{i}]",
                 "decision requires decision + by")
    for i, a in enumerate(ep["assumptions"]):
        _require(isinstance(a, dict) and a.get("assumption"),
                 "assumption-shape", f"$.epistemics.assumptions[{i}]",
                 "assumption requires assumption text")

    # Rule 9 — blocker gate enum.
    for i, b in enumerate(doc["blockers"]):
        gate = b.get("gate") if isinstance(b, dict) else None
        _require(gate in BLOCKER_GATE_VALUES, "blocker-gate", f"$.blockers[{i}]",
                 f"gate must be one of {sorted(BLOCKER_GATE_VALUES)}, got {gate!r}")

    # Rule 8 — authority never expanded (hard invariant).
    auth = doc["authority"]
    _require(auth.get("expands_authority") is False, "authority-pin",
             "$.authority.expands_authority",
             "handoffs convey existing authority only; must be false")

    # Rule 11 — reassignment gating (epic E5 / T20). When the protocol marker
    # names a `next` agent different from `from`, the handoff is a reassignment
    # and must carry a `gate: "owner"` blocker. Producers issue it with
    # `resolved: False`; the owner's approval flips it to `True`. Structural
    # rule: the gate must *exist* — whether it is resolved is the consumer's
    # authorization check (the validator never judges who resolved what).
    # The marker is a signal only; this rule never treats it as authorization.
    prov = doc.get("provenance")
    parsed = parse_marker(prov.get("marker", "")) if isinstance(prov, dict) else None
    if parsed is not None and parsed["next"] != parsed["from"]:
        has_owner_gate = any(
            isinstance(b, dict) and b.get("gate") == "owner"
            for b in doc["blockers"]
        )
        _require(has_owner_gate, "reassignment-gate", "$.blockers",
                 "reassignment (marker next != from) requires a gate='owner' "
                 "blocker; the handoff is not consumable as authorization "
                 "until the owner resolves it")

    return True


def load(path: str) -> Any:
    """Read a handoff JSON file and return the parsed object."""
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def validate_file(path: str) -> bool:
    return validate(load(path))


def validate_set(docs: Iterable[Any]) -> bool:
    """Rule 10 — validate a *set* of handoff documents together.

    Each document must individually pass ``validate()``, and no two documents in the
    set may share a ``handoff_id`` (the id is a handoff's identity; two documents
    claiming it are a collision). Deterministic: raises on the first violation in
    document order.
    """
    seen: set[str] = set()
    for i, doc in enumerate(docs):
        validate(doc)  # individual structural validity first
        hid = doc.get("handoff_id") if isinstance(doc, dict) else None
        if isinstance(hid, str):
            if hid in seen:
                raise HandoffError("duplicate-handoff-id", f"$[{i}].handoff_id",
                                   f"handoff_id {hid!r} appears more than once in the set")
            seen.add(hid)
    return True


def validate_directory(path: str) -> bool:
    """Validate every ``*.json`` file in *path* as one set (rule 10 across files).

    File order is sorted for determinism. Hidden subdirectories are not traversed
    (handoff files live directly in the handoff dir).
    """
    import glob
    import os

    docs = [load(fp) for fp in sorted(glob.glob(os.path.join(path, "*.json")))]
    return validate_set(docs)


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Validate a handoff JSON document (deterministic).")
    ap.add_argument("file", help="path to handoff JSON")
    ap.add_argument("--quiet", action="store_true", help="print only OK/FAIL")
    args = ap.parse_args(argv)
    try:
        validate_file(args.file)
    except HandoffError as exc:
        if not args.quiet:
            print(str(exc))
        print("FAIL")
        return 1
    if not args.quiet:
        print(f"OK  {args.file}  (schema v{SCHEMA_VERSION})")
    print("PASS" if args.quiet else "")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    raise SystemExit(main(sys.argv[1:]))