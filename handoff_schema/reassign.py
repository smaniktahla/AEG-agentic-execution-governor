"""Gated reassignment for handoff documents (epic E5).

Reassignment is expressed *only* by creating a NEW handoff document that
``supersedes`` the previous one — never by mutating ATQ or the prior document
(design/handoff-schema.md §7: "it does **not** mutate ATQ"). The new document:

- ``supersedes`` = previous handoff id
- ``created_by`` = ``<next_agent>:<next_model>`` (the accepting agent authors it)
- carries a ``blockers[]`` entry ``{reason, gate: "owner", resolved: False}``
  until the owner approves
- ``authority.expands_authority`` is False (hard-pinned by ``assemble_handoff``
  and validator rule 8 — a reassignment can never widen authority)
- ``provenance.marker`` follows the agent-handoff-protocol grammar
  ``ENGINEERING_TEST_REQUEST request=<handoff_id> from=<prev_agent> next=<next_agent>``

The marker is a **signal, not authorization** (T16/T20): ``requires_owner_approval()``
detects a reassignment by the marker's ``next=`` naming an agent other than
``from=``. Validator rule 11 requires a ``gate: "owner"`` blocker on any
reassignment; ``reassignment_gating_errors()`` mirrors that structural check, and
``reassignment_is_authorized()`` is the consumer-side gate — a reassignment is
consumable only once the owner flips the blocker to ``resolved: True``.
"""
from __future__ import annotations

import re
from dataclasses import asdict
from typing import Any, Dict, List, Optional

from .producers.core import assemble_handoff, new_handoff_id, normalize_created_by, utc_now_iso
from .schema import Handoff

MARKER_PREFIX = "ENGINEERING_TEST_REQUEST"
_MARKER_RE = re.compile(
    r"^ENGINEERING_TEST_REQUEST\s+request=(\S+)\s+from=(\S+)\s+next=(\S+)$"
)


def parse_marker(marker: str) -> Optional[Dict[str, str]]:
    """Parse the protocol marker; ``None`` when it does not match the grammar.

    Deterministic: the same marker string always yields the same result.
    """
    if not isinstance(marker, str):
        return None
    match = _MARKER_RE.match(marker.strip())
    if match is None:
        return None
    return {"request": match.group(1), "from": match.group(2), "next": match.group(3)}


def make_marker(request_id: str, from_agent: str, next_agent: str) -> str:
    """Build a protocol-conformant marker (signal only — never authorization)."""
    return f"{MARKER_PREFIX} request={request_id} from={from_agent} next={next_agent}"


def agent_of(created_by: str) -> str:
    """Extract the agent portion of a ``<agent>:<model>`` id ('' if malformed)."""
    if isinstance(created_by, str) and ":" in created_by:
        return created_by.split(":", 1)[0]
    return ""


def make_reassignment(
    previous: Handoff,
    *,
    next_agent: str,
    next_model: str,
    reason: str,
    handoff_id: Optional[str] = None,
    created_at: Optional[str] = None,
    atq_id: Optional[str] = None,
    title: Optional[str] = None,
    objective: Optional[str] = None,
    repo: Optional[str] = None,
    kind: Optional[str] = None,
    resume: Optional[Dict[str, Any]] = None,
    progress: Optional[Dict[str, List[str]]] = None,
    epistemics: Optional[Dict[str, List[Dict[str, Any]]]] = None,
    open_questions: Optional[List[str]] = None,
    acceptance_criteria: Optional[List[str]] = None,
    authority: Optional[Dict[str, Any]] = None,
    extra_blockers: Optional[List[Dict[str, Any]]] = None,
    carry_previous_state: bool = True,
) -> Handoff:
    """Build the reassignment handoff that supersedes *previous*.

    Carries the previous document's task/repository state, progress, epistemics,
    open questions, blockers and acceptance criteria forward (that is the point
    of reassignment — continuity without conversation history), then adds the
    owner-gate blocker for this reassignment. Explicit non-``None`` overrides
    (``progress``, ``epistemics``, ``open_questions``, ``acceptance_criteria``,
    ``resume``, ``authority``) are honored in BOTH carry modes (H4). Authority
    — scope, carried_from and especially ``stop_directives`` — is ALWAYS carried
    forward (authorization continuity, P6); ``carry_previous_state=False`` only
    empties the *work-state* sections (repository_state, progress, resume), never
    the standing authority.

    The returned document always has ``authority.expands_authority=False``
    (pinned by ``assemble_handoff``) and a conformant marker naming ``from``
    (previous author's agent) and ``next`` (the accepting agent).
    """
    if not reason:
        raise ValueError("reassignment requires a non-empty reason")

    prev = asdict(previous)
    prev_task = prev["task"]
    task = {
        "atq_id": atq_id if atq_id is not None else prev_task.get("atq_id"),
        "title": title if title is not None else prev_task.get("title", ""),
        "objective": objective if objective is not None else prev_task.get("objective", ""),
        "repo": repo if repo is not None else prev_task.get("repo"),
        "kind": kind if kind is not None else prev_task.get("kind"),
    }

    blockers: List[Dict[str, Any]] = [
        {"reason": reason, "gate": "owner", "resolved": False}
    ]
    if carry_previous_state:
        for b in prev.get("blockers", []):
            if b.get("reason") and b.get("reason") != reason:
                # H1: preserve the raw resolved flag — bool("false") is True,
                # which would silently authorize the reassignment.
                resolved = b.get("resolved")
                blockers.append({"reason": b["reason"], "gate": b["gate"],
                                 "resolved": resolved if isinstance(resolved, bool) else False})
    for b in extra_blockers or []:
        if isinstance(b, dict) and b.get("reason"):
            blockers.append(dict(b))

    request_id = handoff_id or new_handoff_id()
    # H5: normalize next_agent through the same slug rules as created_by so the
    # marker's next= can never diverge from created_by (which made parse_marker
    # return None and silently bypassed rule 11 for spaced names like
    # "claude code").
    next_created_by = normalize_created_by(next_agent, next_model)
    marker = make_marker(
        request_id,
        agent_of(previous.created_by) or "unknown",
        agent_of(next_created_by),
    )

    prev_progress = prev.get("progress") or {"done": [], "in_progress": [], "pending": []}
    prev_resume = prev.get("resume") or {"entry_point": "", "first_actions": []}
    prev_authority = prev.get("authority") or {}
    prev_epistemics = prev.get("epistemics") or {}

    # H4: honor explicit non-None overrides regardless of carry mode; authority
    # (scope/carried_from/stop_directives) is ALWAYS carried forward —
    # authorization continuity (P6) — even in --fresh mode. Work-state sections
    # (progress/resume/epistemics/open_questions/acceptance) keep the fresh-mode
    # empty default unless an explicit override is supplied.
    def _pick(override, carried, empty):
        if override is not None:
            return override
        return carried if carry_previous_state else empty

    use_progress = _pick(progress, prev_progress, {"done": [], "in_progress": [], "pending": []})
    use_resume = _pick(resume, prev_resume, {"entry_point": "", "first_actions": []})
    use_epistemics = _pick(epistemics, prev_epistemics, {})
    use_open_questions = _pick(open_questions, list(prev.get("open_questions") or []), [])
    use_acceptance = _pick(acceptance_criteria, list(prev.get("acceptance_criteria") or []), [])
    use_authority = authority if authority is not None else dict(prev_authority)

    return assemble_handoff(
        created_by=next_created_by,
        repository_state=(
            prev["repository_state"] if carry_previous_state
            else {
                "branch": "", "commit": "", "base_commit": None,
                "worktree": "clean", "uncommitted_paths": [], "pr": None,
            }
        ),
        handoff_id=request_id,
        created_at=created_at or utc_now_iso(),
        supersedes=previous.handoff_id,
        status="active",
        task=task,
        progress=dict(use_progress),
        epistemics=dict(use_epistemics),
        open_questions=list(use_open_questions),
        blockers=blockers,
        acceptance_criteria=list(use_acceptance),
        resume=dict(use_resume),
        authority=use_authority,
        provenance={
            "author_label": f"Author: {next_agent} ({next_model})",
            "marker": marker,
        },
    )


def _as_doc(doc: Any) -> Any:
    """Accept a ``Handoff`` or an already-parsed dict."""
    if isinstance(doc, dict):
        return doc
    to_dict = getattr(doc, "to_dict", None)
    return to_dict() if callable(to_dict) else doc


def requires_owner_approval(doc: Any) -> bool:
    """True when the document's marker names a ``next`` agent other than ``from``.

    Marker-only detection (the schema has no dedicated reassignment field);
    unparseable or absent markers are not treated as reassignments.
    """
    doc = _as_doc(doc)
    provenance = doc.get("provenance") if isinstance(doc, dict) else None
    if not isinstance(provenance, dict):
        return False
    parsed = parse_marker(provenance.get("marker", ""))
    if parsed is None:
        return False
    return parsed["next"] != parsed["from"]


def reassignment_gating_errors(doc: Any) -> List[str]:
    """Structural gating checks for a reassignment handoff (deterministic).

    Returns a list of stable error strings — empty when the reassignment is
    properly gated: a ``blockers[]`` entry with ``gate == "owner"`` must be
    present (mirrors validator rule 11). Producers issue it with
    ``resolved: False``; the owner's approval flips it to ``True``. Whether
    the gate is resolved is the *consumer's* authorization check — see
    ``reassignment_is_authorized()`` — never this validator's judgment.
    """
    doc = _as_doc(doc)
    errors: List[str] = []
    if not requires_owner_approval(doc):
        return errors
    blockers = doc.get("blockers") if isinstance(doc, dict) else None
    if not isinstance(blockers, list):
        errors.append("[handoff] reassignment-gate at $.blockers: must be a list")
        return errors
    has_owner_gate = any(
        isinstance(b, dict) and b.get("gate") == "owner"
        for b in blockers
    )
    if not has_owner_gate:
        errors.append(
            "[handoff] reassignment-gate at $.blockers: reassignment requires a "
            "gate='owner' blocker; the handoff is not consumable as authorization "
            "until the owner resolves it"
        )
    return errors


def reassignment_is_authorized(doc: Any) -> bool:
    """True when a reassignment handoff may be consumed as authorization.

    A reassignment (marker ``next != from``) is authorized only once EVERY
    ``gate == "owner"`` blocker is resolved with a strict boolean ``True``
    (``resolved is True`` — never a truthy non-bool like the string ``"false"``).
    H1: requiring *all* owner gates (not ``any``) closes the bypass where a
    single stale resolved owner blocker from an earlier handoff silently
    authorized a new reassignment whose own gate was still ``resolved: False``.
    Non-reassignments are always authorized (subject to the other schema rules).
    This is the consumer-side check; the validator only enforces that the gate
    exists.
    """
    doc = _as_doc(doc)
    if not requires_owner_approval(doc):
        return True
    blockers = doc.get("blockers") if isinstance(doc, dict) else None
    if not isinstance(blockers, list):
        return False
    owner_gates = [b for b in blockers if isinstance(b, dict) and b.get("gate") == "owner"]
    if not owner_gates:
        return False
    return all(b.get("resolved") is True for b in owner_gates)


def main(argv: List[str]) -> int:
    """CLI: emit a gated reassignment handoff superseding a previous document.

    Usage:
        python3 -m handoff_schema.reassign --from <prev.json> --next-agent <agent> \\
            --next-model <model> --reason <text> --out <file.json> [--carry-state / --fresh]

    Best-effort: enriches ``title``/``repo``/``kind`` from ATQ (read-only GET)
    when the previous handoff carries an ``atq_id`` and any of those fields is
    empty. The emitted document is validated (including rule 11) before write.
    """
    import argparse
    import json as _json

    from .atq_link import resolve_and_enrich
    from .validate import HandoffError, load, validate

    ap = argparse.ArgumentParser(description="Produce a gated reassignment handoff.")
    ap.add_argument("--from", dest="prev", required=True, help="previous handoff JSON path")
    ap.add_argument("--next-agent", required=True, help="accepting agent name")
    ap.add_argument("--next-model", required=True, help="accepting agent model")
    ap.add_argument("--reason", required=True, help="why this reassignment is proposed")
    ap.add_argument("--out", required=True, help="path to write the new handoff JSON")
    ap.add_argument("--carry-state", action="store_true", default=True,
                    help="carry previous task/state forward (default)")
    ap.add_argument("--fresh", action="store_true",
                    help="start state sections empty instead of carrying forward")
    args = ap.parse_args(argv)

    try:
        prev_doc = load(args.prev)
        previous = Handoff.from_dict(prev_doc)
    except HandoffError as exc:
        print(str(exc))
        print("FAIL")
        return 1
    except (OSError, ValueError) as exc:  # M6: missing file / malformed JSON
        print(f"ERROR: cannot read/parse {args.prev}: {exc}")
        print("FAIL")
        return 1

    handoff = make_reassignment(
        previous,
        next_agent=args.next_agent,
        next_model=args.next_model,
        reason=args.reason,
        carry_previous_state=not args.fresh,
    )
    doc = handoff.to_dict()
    if doc["task"].get("atq_id"):
        doc = resolve_and_enrich(doc)

    try:
        validate(doc)
        with open(args.out, "w", encoding="utf-8") as fh:
            _json.dump(doc, fh, indent=2, ensure_ascii=False)
            fh.write("\n")
    except HandoffError as exc:
        print(str(exc))
        print("FAIL")
        return 1
    except OSError as exc:  # M6: unwritable output path
        print(f"ERROR: cannot write {args.out}: {exc}")
        print("FAIL")
        return 1

    print(f"OK  {args.out}  (supersedes={doc['supersedes']}, handoff_id={doc['handoff_id']})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    raise SystemExit(main(sys.argv[1:]))