"""Consumer side of the handoff schema (epic E6): resume from a handoff alone.

A *fresh* process — no conversation history, no prior session state — reads only
the handoff JSON (and optionally the repository it describes) and gets back
everything needed to continue the work:

- validity (the E1 validator, authoritative),
- ``resume.entry_point`` + ``resume.first_actions`` in order (the next action),
- unresolved blockers with their gates (what is NOT yet authorized),
- an honest comparison of the document's ``repository_state`` against the
  LIVE git state of the given repo (branch/commit/worktree/uncommitted paths).

Design rules (same posture as the rest of the package):

- **Read-only.** No writes to any file, database, or source system; git access
  is read-only (reuses ``producers.core.capture_repository_state``).
- **Advisory output.** ``first_actions`` are reported for the consuming agent
  to execute deliberately; this tool never executes them itself.
- **Deterministic.** Same input ⇒ same output; no clock-dependent text, no
  randomness.
- **Honest.** A repo mismatch is reported as a mismatch (never silently
  trusted), and an empty resume renders as an honest "(none recorded)" rather
  than a fabricated action.

CLI:
    python3 -m handoff_schema.consume <handoff.json> [--repo <path>] [--json]

Exit codes:
    0  document valid, and (if --repo given) repository state matches live git
    3  document valid, but repository state MISMATCHES live git (drift)
    1  document invalid (HandoffError) or unreadable
"""
from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from .producers.core import capture_repository_state
from .reassign import requires_owner_approval, reassignment_is_authorized
from .validate import HandoffError, load, validate

# Exit codes (documented in the module docstring and --help).
EXIT_OK = 0
EXIT_INVALID = 1
EXIT_DRIFT = 3


def _repo_match(live: Dict[str, Any], doc_rs: Dict[str, Any]) -> Dict[str, Any]:
    """Compare a live repository_state capture against the document's claim.

    ``match`` is strict on the fields that identify *where the work is*:
    branch + commit + worktree status + uncommitted path set. ``base_commit``
    drift is reported separately (main can legitimately move after the handoff
    was written) and never fails the strict match.
    """
    def _norm_paths(v: Any) -> List[str]:
        return sorted({str(p) for p in (v or [])})

    branch_match = bool(live.get("branch")) and live.get("branch") == doc_rs.get("branch")
    commit_match = _sha_matches(live.get("commit"), doc_rs.get("commit"))
    worktree_match = live.get("worktree") == doc_rs.get("worktree")
    paths_match = _norm_paths(live.get("uncommitted_paths")) == _norm_paths(
        doc_rs.get("uncommitted_paths"))
    base_match = live.get("base_commit") == doc_rs.get("base_commit")

    mismatches: List[str] = []
    if not branch_match:
        mismatches.append(f"branch: doc={doc_rs.get('branch')!r} live={live.get('branch')!r}")
    if not commit_match:
        mismatches.append(f"commit: doc={doc_rs.get('commit')!r} live={live.get('commit')!r}")
    if not worktree_match:
        mismatches.append(f"worktree: doc={doc_rs.get('worktree')!r} live={live.get('worktree')!r}")
    if not paths_match:
        doc_paths = _norm_paths(doc_rs.get("uncommitted_paths"))
        live_paths = _norm_paths(live.get("uncommitted_paths"))
        only_doc = sorted(set(doc_paths) - set(live_paths))
        only_live = sorted(set(live_paths) - set(doc_paths))
        detail = f"doc-only={only_doc} live-only={only_live}"
        mismatches.append(f"uncommitted_paths: doc={len(doc_paths)} live={len(live_paths)} ({detail})")

    return {
        "compared": True,
        "match": branch_match and commit_match and worktree_match and paths_match,
        "branch_match": branch_match,
        "commit_match": commit_match,
        "worktree_match": worktree_match,
        "uncommitted_paths_match": paths_match,
        "base_commit_match": base_match,
        "mismatches": mismatches,
        "live": live,
        "document": {k: doc_rs.get(k) for k in
                     ("branch", "commit", "base_commit", "worktree", "uncommitted_paths")},
    }


def _unresolved_blockers(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    # Strict: a blocker is unresolved unless ``resolved`` is literally True.
    # A truthy non-bool (e.g. the string "false") must NOT hide the blocker.
    return [b for b in (doc.get("blockers") or [])
            if isinstance(b, dict) and b.get("resolved") is not True]


def _sha_matches(a: Optional[str], b: Optional[str]) -> bool:
    """Commit comparison tolerant of short-vs-full SHA representations.

    A document may legitimately carry a full 40-char SHA (or an 8-char one)
    while the live capture reports 7 chars. Two SHAs match when one is a
    prefix of the other — for genuinely different commits a shared 7-char
    prefix is not a practical collision risk, and this keeps the comparison
    honest rather than reporting false drift (PR #13 review item 7).
    """
    if not a or not b:
        return False
    return a == b or a.startswith(b) or b.startswith(a)


def _next_action(doc: Dict[str, Any]) -> str:
    """The single next action, derived honestly from the document.

    Preference order: first recorded first_action → entry_point → honest empty
    notice. Never fabricates an action the document does not contain.
    """
    resume = doc.get("resume") or {}
    actions = [a for a in (resume.get("first_actions") or []) if a]
    if actions:
        return str(actions[0])
    entry = resume.get("entry_point")
    if entry:
        return str(entry)
    return "(none recorded — read the handoff document itself)"


def consume_file(path: str, repo: Optional[str] = None) -> Dict[str, Any]:
    """Load + validate a handoff, resolve its resume info, optionally compare
    against the live git state of *repo*.

    Raises HandoffError on an invalid document (validation is authoritative);
    returns a structured result dict otherwise. Read-only throughout.

    The result surfaces everything a fresh consumer needs (PR #13 review #1):
    resume info, unresolved blockers, the full ``authority`` block (scope +
    stop_directives — a consumer must never resume without seeing the standing
    stop directives), reassignment authorization status, progress, and
    epistemics.
    """
    doc = load(path)
    validate(doc)  # raises HandoffError on the first violation

    task = doc.get("task") or {}
    result: Dict[str, Any] = {
        "valid": True,
        "path": path,
        "handoff_id": doc.get("handoff_id"),
        "status": doc.get("status"),
        "schema_version": doc.get("schema_version"),
        "created_by": doc.get("created_by"),
        "task": {
            "atq_id": task.get("atq_id"),
            "title": task.get("title"),
            "objective": task.get("objective"),
            "repo": task.get("repo"),
            "kind": task.get("kind"),
        },
        "resume": {
            "entry_point": (doc.get("resume") or {}).get("entry_point", ""),
            "first_actions": list((doc.get("resume") or {}).get("first_actions") or []),
        },
        "next_action": _next_action(doc),
        "unresolved_blockers": _unresolved_blockers(doc),
        "authority": {
            "scope": (doc.get("authority") or {}).get("scope", ""),
            "carried_from": (doc.get("authority") or {}).get("carried_from", ""),
            "expands_authority": (doc.get("authority") or {}).get("expands_authority", False),
            "stop_directives": list((doc.get("authority") or {}).get("stop_directives") or []),
        },
        "reassignment": {
            "requires_owner_approval": requires_owner_approval(doc),
            "authorized": reassignment_is_authorized(doc),
        },
        "progress": doc.get("progress") or {"done": [], "in_progress": [], "pending": []},
        "epistemics": doc.get("epistemics") or {},
        "repo_check": None,
    }

    if repo is not None:
        live = capture_repository_state(repo)
        result["repo_check"] = _repo_match(live, doc.get("repository_state") or {})

    return result


def _text_report(result: Dict[str, Any]) -> str:
    """Deterministic, greppable line-oriented report (no timestamps/randomness)."""
    lines: List[str] = []
    lines.append(f"[consume] handoff={result['handoff_id']} status={result['status']} "
                 f"schema={result['schema_version']}")
    lines.append(f"[consume] created_by={result['created_by']}")
    title = result["task"]["title"] or "(no title recorded)"
    lines.append(f"[consume] task={title}")
    lines.append(f"[consume] entry_point={result['resume']['entry_point'] or '(none recorded)'}")
    lines.append(f"[consume] next_action={result['next_action']}")
    actions = result["resume"]["first_actions"]
    if actions:
        lines.append("[consume] first_actions:")
        for i, action in enumerate(actions, 1):
            lines.append(f"[consume]   {i}. {action}")
    else:
        lines.append("[consume] first_actions: (none recorded)")
    blockers = result["unresolved_blockers"]
    if blockers:
        lines.append("[consume] unresolved_blockers:")
        for b in blockers:
            lines.append(f"[consume]   - [{b.get('gate', '?')}] {b.get('reason', '?')}")
    else:
        lines.append("[consume] unresolved_blockers: none")

    # Authority + reassignment status (PR #13 review #1): a fresh consumer must
    # see the standing stop directives and whether this document is an
    # unauthorized reassignment — never resume blind.
    authority = result["authority"]
    lines.append(f"[consume] authority.scope={authority['scope'] or '(none recorded)'}")
    lines.append(f"[consume] authority.carried_from={authority['carried_from'] or '(none recorded)'}")
    lines.append(f"[consume] authority.expands_authority={authority['expands_authority']}")
    if authority["stop_directives"]:
        lines.append("[consume] authority.stop_directives:")
        for sd in authority["stop_directives"]:
            lines.append(f"[consume]   - {sd}")
    else:
        lines.append("[consume] authority.stop_directives: none")
    reassign = result["reassignment"]
    if reassign["requires_owner_approval"]:
        state = "AUTHORIZED" if reassign["authorized"] else "NOT AUTHORIZED (owner gate unresolved)"
        lines.append(f"[consume] reassignment: {state} — do NOT act on this document "
                     f"as authorization until the owner resolves the gate")

    rc = result["repo_check"]
    if rc is None:
        lines.append("[consume] repo_check: not requested (no --repo given)")
    elif rc["match"]:
        lines.append(f"[consume] repo_check=MATCH branch={rc['live'].get('branch')} "
                     f"commit={rc['live'].get('commit')} base_match={rc['base_commit_match']}")
    else:
        lines.append("[consume] repo_check=MISMATCH")
        for m in rc["mismatches"]:
            lines.append(f"[consume]   - {m}")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(
        description="Resume from a handoff document: validate, resolve the next "
                    "action, and compare its repository_state against live git.",
    )
    ap.add_argument("handoff", help="path to the handoff JSON document")
    ap.add_argument("--repo", default=None,
                    help="repository path to compare repository_state against LIVE git")
    ap.add_argument("--json", action="store_true", help="machine-readable JSON output")
    args = ap.parse_args(argv)

    def _fail(message: str) -> int:
        # PR #13 review #4: errors are reported cleanly (no traceback), and
        # --json consumers always get a parseable JSON payload — even on error.
        if args.json:
            print(json.dumps({"valid": False, "error": message}, sort_keys=True))
        else:
            print(f"[consume] ERROR: {message}")
        return EXIT_INVALID

    try:
        result = consume_file(args.handoff, repo=args.repo)
    except FileNotFoundError:
        return _fail(f"no such file: {args.handoff}")
    except json.JSONDecodeError as exc:
        return _fail(f"malformed JSON in {args.handoff}: {exc}")
    except OSError as exc:
        return _fail(f"unreadable {args.handoff}: {exc}")
    except HandoffError as exc:
        if args.json:
            print(json.dumps({"valid": False, "error": str(exc),
                              "rule": exc.rule, "path": exc.path}, sort_keys=True))
        else:
            print(str(exc))
            print("[consume] INVALID")
        return EXIT_INVALID

    if args.json:
        print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    else:
        print(_text_report(result))

    if result["repo_check"] is not None and not result["repo_check"]["match"]:
        return EXIT_DRIFT
    return EXIT_OK


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))