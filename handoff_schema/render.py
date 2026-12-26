"""Human-readable Markdown renderer for the §7 item 3 handoff schema (v1.0).

A *projection*: it reads only the canonical handoff document (a typed ``Handoff``
or a parsed dict) and emits Markdown — it never mutates the source, so the rendered
view can never drift from the data. Structure follows the proven exemplar
(``infra/public-deployment/claude-ops-remediation-handoff.md``): header block →
task → progress → verified facts (with evidence) → claims (flagged unverified) →
decisions → assumptions → open questions → blockers (gate + resolved) → acceptance
criteria → resume instructions → trailing protocol marker on the final line.

Deterministic: same document ⇒ byte-identical Markdown.
"""
from __future__ import annotations

from typing import Any, Union

try:  # package context
    from .schema import Handoff
    from .validate import HandoffError, load, validate
except ImportError:  # direct-script context
    import os as _os
    import sys as _sys

    _sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))
    from handoff_schema.schema import Handoff
    from handoff_schema.validate import HandoffError, load, validate

HandoffLike = Union[Handoff, dict]

_NONE = "_none_"


def _coerce(handoff: HandoffLike) -> Handoff:
    """Accept a typed Handoff or a parsed dict; return a typed Handoff."""
    if isinstance(handoff, Handoff):
        return handoff
    if isinstance(handoff, dict):
        return Handoff.from_dict(handoff)
    raise TypeError(f"expected Handoff or dict, got {type(handoff).__name__}")


def _bullets(items: list[str], indent: str = "") -> str:
    if not items:
        return f"{indent}{_NONE}"
    return "\n".join(f"{indent}- {item}" for item in items)


def render(handoff: HandoffLike) -> str:
    """Render a handoff (typed or dict) to Markdown. Ends with the protocol marker."""
    h = _coerce(handoff)

    lines: list[str] = []
    add = lines.append

    # --- Title + header block -------------------------------------------------
    add(f"# Handoff: {h.task.title or h.handoff_id}")
    add("")
    add(f"**Handoff ID:** `{h.handoff_id}`")
    add(f"**Created:** `{h.created_at}`")
    # H2: author_label may already start with "Author: " (producers emit that
    # shape); strip a leading duplicate instead of rendering "**Author:** Author: ...".
    author = h.provenance.author_label or h.created_by
    if author.startswith("Author: "):
        author = author[len("Author: "):]
    add(f"**Author:** {author}")
    add(f"**Agent:** `{h.created_by}`")
    add(f"**Schema:** v{h.schema_version}")
    add(f"**Status:** {h.status}")
    add(f"**Supersedes:** {h.supersedes or _NONE}")
    add("")

    # --- Authority (H2: scope + stop directives must never be dropped) --------
    add("## Authority")
    add(f"- **Scope:** {h.authority.scope or _NONE}")
    add(f"- **Carried from:** {h.authority.carried_from or _NONE}")
    add(f"- **Expands authority:** {h.authority.expands_authority}")
    if h.authority.stop_directives:
        add("- **Stop directives:**")
        for sd in h.authority.stop_directives:
            add(f"  - {sd}")
    else:
        add("- **Stop directives:** none")
    add("")

    # --- Task -----------------------------------------------------------------
    add("## Task")
    add(f"- **ATQ ID:** {h.task.atq_id or _NONE}")
    add(f"- **Repo:** {h.task.repo or _NONE}")
    add(f"- **Kind:** {h.task.kind or _NONE}")
    add(f"- **Objective:** {h.task.objective or _NONE}")
    add("")

    # --- Repository state (preserve repo/branch/commit/worktree) --------------
    add("## Repository state")
    add(f"- **Branch:** `{h.repository_state.branch}`")
    add(f"- **Commit:** `{h.repository_state.commit}`")
    add(f"- **Base commit:** {h.repository_state.base_commit or _NONE}")
    add(f"- **Worktree:** {h.repository_state.worktree}")
    if h.repository_state.uncommitted_paths:
        add("- **Uncommitted paths:**")
        for p in h.repository_state.uncommitted_paths:
            add(f"  - `{p}`")
    else:
        add("- **Uncommitted paths:** none")
    add(f"- **PR:** {h.repository_state.pr or _NONE}")
    add("")

    # --- Progress -------------------------------------------------------------
    add("## Progress")
    add("### Done")
    add(_bullets(h.progress.done))
    add("")
    add("### In progress")
    add(_bullets(h.progress.in_progress))
    add("")
    add("### Pending")
    add(_bullets(h.progress.pending))
    add("")

    # --- Verified facts (with evidence) --------------------------------------
    add("## Verified facts")
    if h.epistemics.verified:
        for v in h.epistemics.verified:
            add(f"- {v.claim} — *evidence:* `{v.evidence}` (verified `{v.verified_at}`)")
    else:
        add(_NONE)
    add("")

    # --- Claims (flagged unverified) -----------------------------------------
    add("## Claims (unverified)")
    if h.epistemics.claimed:
        for c in h.epistemics.claimed:
            add(f"- {c.claim} — *by:* `{c.by}`, *confidence:* {c.confidence}, *verified:* no")
    else:
        add(_NONE)
    add("")

    # --- Decisions ------------------------------------------------------------
    add("## Decisions")
    if h.epistemics.decisions:
        for d in h.epistemics.decisions:
            at = f" ({d.at})" if d.at else ""
            add(f"- {d.decision} — *by:* `{d.by}`, *rationale:* {d.rationale}{at}")
    else:
        add(_NONE)
    add("")

    # --- Assumptions ----------------------------------------------------------
    add("## Assumptions")
    if h.epistemics.assumptions:
        for a in h.epistemics.assumptions:
            vp = f" — *validation:* `{a.validation_path}`" if a.validation_path else ""
            add(f"- {a.assumption} — *status:* {a.status}{vp}")
    else:
        add(_NONE)
    add("")

    # --- Open questions -------------------------------------------------------
    add("## Open questions")
    add(_bullets(h.open_questions))
    add("")

    # --- Blockers (gate + resolved) ------------------------------------------
    add("## Blockers")
    if h.blockers:
        for b in h.blockers:
            resolved = "yes" if b.resolved else "no"
            add(f"- {b.reason} — *gate:* `{b.gate}`, *resolved:* {resolved}")
    else:
        add(_NONE)
    add("")

    # --- Acceptance criteria -------------------------------------------------
    add("## Acceptance criteria")
    add(_bullets(h.acceptance_criteria))
    add("")

    # --- Resume ---------------------------------------------------------------
    add("## Resume")
    add(f"**Entry point:** {h.resume.entry_point or _NONE}")
    add("**First actions:**")
    if h.resume.first_actions:
        for i, action in enumerate(h.resume.first_actions, start=1):
            add(f"{i}. {action}")
    else:
        add(_NONE)
    add("")

    # --- Trailing protocol marker (final line) --------------------------------
    # L2: an empty marker must not leave a dangling '---' separator; the marker
    # is the final line only when one is actually recorded.
    if h.provenance.marker:
        add("---")
        add(h.provenance.marker)

    return "\n".join(lines) + "\n"


def render_file(path: str) -> str:
    """Load + validate a handoff JSON file, then render it to Markdown."""
    doc = load(path)
    validate(doc)  # render only validated documents
    return render(doc)


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Render a validated handoff JSON to Markdown.")
    ap.add_argument("file", help="path to handoff JSON")
    ap.add_argument("-o", "--output", help="write Markdown here instead of stdout")
    args = ap.parse_args(argv)
    try:
        md = render_file(args.file)
    except HandoffError as exc:
        print(str(exc))
        print("FAIL")
        return 1
    except (OSError, ValueError) as exc:  # M6: missing file / malformed JSON
        print(f"ERROR: cannot read/parse {args.file}: {exc}")
        print("FAIL")
        return 1
    if args.output:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write(md)
        print(f"wrote {args.output}")
    else:
        print(md, end="")
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    raise SystemExit(main(sys.argv[1:]))