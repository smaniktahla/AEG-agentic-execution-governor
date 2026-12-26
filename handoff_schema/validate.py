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
        CONFIDENCE_VALUES,
        Handoff,
        REQUIRED_TOP_FIELDS,
        SCHEMA_VERSION,
        STATUS_VALUES,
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
        CONFIDENCE_VALUES,
        Handoff,
        REQUIRED_TOP_FIELDS,
        SCHEMA_VERSION,
        STATUS_VALUES,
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
    Raises HandoffError on the first violation (deterministic order).

    H6: structural enforcement covers the full §3 shape — status enum, created_at,
    supersedes lineage, repository_state completeness, progress/epistemics/blockers
    field types, strict-bool ``resolved``, and marker grammar. The validator never
    judges truth, only structure.
    """
    # M6: accept a typed Handoff as well as a raw dict (render/reassign already
    # do; validate was the odd one out).
    if isinstance(doc, Handoff):
        doc = doc.to_dict()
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

    # H6.1 — status enum + created_at + supersedes lineage.
    st = doc.get("status")
    _require(st in STATUS_VALUES, "status-enum", "$.status",
             f"must be one of {sorted(STATUS_VALUES)}, got {st!r}")
    created_at = doc.get("created_at")
    _require(isinstance(created_at, str) and created_at.strip(),
             "created-at", "$.created_at", "must be a non-empty string")
    sup = doc.get("supersedes")
    _require(sup is None or (isinstance(sup, str) and _HANDOFF_ID_RE.match(sup) is not None
                             and sup != hid),
             "supersedes", "$.supersedes",
             f"must be null or a valid handoff_id different from this document's, got {sup!r}")

    # Rule 4 — created_by <agent>:<model>.
    cb = doc.get("created_by")
    _require(isinstance(cb, str) and _CREATED_BY_RE.match(cb) is not None,
             "created-by", "$.created_by", f"must be <agent>:<model>, got {cb!r}")

    # Rule 5 — dirty worktree requires listed uncommitted paths; H6.1 adds the
    # reverse (clean ⇒ no listed paths) and repository_state completeness.
    rs = doc["repository_state"]
    for key in ("branch", "commit"):
        val = rs.get(key)
        _require(isinstance(val, str) and val.strip(), "repo-state",
                 f"$.repository_state.{key}", "must be a non-empty string")
    base = rs.get("base_commit")
    _require(base is None or (isinstance(base, str) and base.strip()),
             "repo-state", "$.repository_state.base_commit",
             "must be null or a non-empty string")
    wt = rs.get("worktree")
    _require(wt in WORKTREE_VALUES, "worktree-enum", "$.repository_state.worktree",
             f"must be 'clean' or 'dirty', got {wt!r}")
    up = rs.get("uncommitted_paths")
    _require(_is_list(up), "type", "$.repository_state.uncommitted_paths",
             "must be a list")
    if wt == "dirty":
        _require(len(up) > 0, "dirty-worktree",
                 "$.repository_state.uncommitted_paths",
                 "dirty worktree requires a non-empty uncommitted_paths list")
    else:
        _require(len(up) == 0, "clean-worktree",
                 "$.repository_state.uncommitted_paths",
                 "clean worktree cannot list uncommitted paths")

    # H6.1 — progress sections must be lists of strings.
    prog = doc["progress"]
    for key in ("done", "in_progress", "pending"):
        items = prog.get(key)
        _require(_is_list(items) and all(isinstance(i, str) for i in items),
                 "progress-shape", f"$.progress.{key}",
                 "must be a list of strings")

    # Rules 6/7/9 — epistemic separation (+ H6.1 field shapes).
    ep = doc["epistemics"]
    for key in ("verified", "claimed", "decisions", "assumptions"):
        _require(_is_list(ep.get(key)), "type", f"$.epistemics.{key}", "must be a list")
    for i, v in enumerate(ep["verified"]):
        _require(isinstance(v, dict), "verified-shape", f"$.epistemics.verified[{i}]",
                 "must be an object")
        _require(isinstance(v.get("claim"), str) and v.get("claim").strip(),
                 "verified-shape", f"$.epistemics.verified[{i}]",
                 "verified entry requires non-empty claim")
        _require(v.get("evidence") and v.get("verified_at"),
                 "verified-evidence", f"$.epistemics.verified[{i}]",
                 "verified entry requires non-empty evidence AND verified_at")
    for i, c in enumerate(ep["claimed"]):
        _require(isinstance(c, dict), "claimed-shape", f"$.epistemics.claimed[{i}]",
                 "must be an object")
        _require(isinstance(c.get("claim"), str) and c.get("claim").strip(),
                 "claimed-shape", f"$.epistemics.claimed[{i}]",
                 "claimed entry requires non-empty claim")
        _require(isinstance(c.get("by"), str) and c.get("by").strip(),
                 "claimed-shape", f"$.epistemics.claimed[{i}]",
                 "claimed entry requires non-empty by")
        conf = c.get("confidence")
        _require(conf in CONFIDENCE_VALUES, "claimed-confidence",
                 f"$.epistemics.claimed[{i}]",
                 f"confidence must be one of {sorted(CONFIDENCE_VALUES)}, got {conf!r}")
        _require(c.get("verified_at") is None,
                 "claimed-unverified", f"$.epistemics.claimed[{i}]",
                 "claimed entry must have verified_at == null (otherwise promote to verified)")
    for i, d in enumerate(ep["decisions"]):
        _require(isinstance(d, dict), "decision-shape", f"$.epistemics.decisions[{i}]",
                 "must be an object")
        _require(isinstance(d.get("decision"), str) and d.get("decision").strip()
                 and isinstance(d.get("by"), str) and d.get("by").strip(),
                 "decision-shape", f"$.epistemics.decisions[{i}]",
                 "decision requires decision + by")
    for i, a in enumerate(ep["assumptions"]):
        _require(isinstance(a, dict), "assumption-shape", f"$.epistemics.assumptions[{i}]",
                 "must be an object")
        _require(isinstance(a.get("assumption"), str) and a.get("assumption").strip(),
                 "assumption-shape", f"$.epistemics.assumptions[{i}]",
                 "assumption requires assumption text")
        _require(isinstance(a.get("status"), str) and a.get("status").strip(),
                 "assumption-shape", f"$.epistemics.assumptions[{i}]",
                 "assumption requires non-empty status")

    # Rule 9 — blocker gate enum (+ H6.1 reason/shape/strict-bool resolved).
    for i, b in enumerate(doc["blockers"]):
        _require(isinstance(b, dict), "blocker-shape", f"$.blockers[{i}]",
                 "must be an object")
        _require(isinstance(b.get("reason"), str) and b.get("reason").strip(),
                 "blocker-shape", f"$.blockers[{i}]",
                 "blocker requires non-empty reason")
        gate = b.get("gate")
        _require(gate in BLOCKER_GATE_VALUES, "blocker-gate", f"$.blockers[{i}]",
                 f"gate must be one of {sorted(BLOCKER_GATE_VALUES)}, got {gate!r}")
        _require(isinstance(b.get("resolved"), bool), "blocker-resolved",
                 f"$.blockers[{i}]", "resolved must be a JSON boolean, got "
                 f"{type(b.get('resolved')).__name__}")

    # H6.1 — string-list fields.
    for key in ("open_questions", "acceptance_criteria"):
        _require(all(isinstance(i, str) for i in doc[key]), "type", f"$.{key}",
                 "must be a list of strings")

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
    marker = prov.get("marker", "") if isinstance(prov, dict) else ""
    # H5.2 — a non-empty marker must be grammatical; a malformed marker used to
    # silently bypass rule 11 (parse_marker returns None → no reassignment seen).
    _require(not marker or parse_marker(marker) is not None, "marker-grammar",
             "$.provenance.marker",
             f"non-empty marker must match the protocol grammar, got {marker!r}")
    parsed = parse_marker(marker)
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
    except (OSError, ValueError) as exc:  # M6: missing file / malformed JSON
        print(f"ERROR: cannot read/parse {args.file}: {exc}")
        print("FAIL")
        return 1
    if not args.quiet:
        print(f"OK  {args.file}  (schema v{SCHEMA_VERSION})")
    print("PASS" if args.quiet else "")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    raise SystemExit(main(sys.argv[1:]))