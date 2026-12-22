"""CLI: emit a schema-valid handoff document from a repo (epic E3).

Usage:
    python3 -m handoff_schema.produce --repo <path> --out <file>
                                      [--atq-id <id>] [--agent <agent>] [--model <model>]
                                      [--title <title>] [--objective <objective>]

The produced document is validated before it is written, so a successful run is
always a handoff that ``handoff_schema.validate`` accepts. ``created_by`` is
always ``<agent>:<model>``.
"""
from __future__ import annotations

import json
import sys
from typing import List

from .producers.generic import produce_generic
from .validate import HandoffError, validate


def main(argv: List[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description="Produce a handoff JSON document.")
    ap.add_argument("--repo", required=True, help="path to the repository")
    ap.add_argument("--out", required=True, help="path to write the handoff JSON")
    ap.add_argument("--atq-id", default=None, help="ATQ task id to reference (optional)")
    ap.add_argument("--agent", default="ralf", help="agent name for created_by (default: ralf)")
    ap.add_argument("--model", default="local", help="model name for created_by (default: local)")
    ap.add_argument("--title", default="", help="task title")
    ap.add_argument("--objective", default="", help="task objective")
    args = ap.parse_args(argv)

    handoff = produce_generic(
        args.repo,
        args.agent,
        args.model,
        atq_id=args.atq_id,
        title=args.title,
        objective=args.objective,
    )
    doc = handoff.to_dict()

    try:
        validate(doc)
    except HandoffError as exc:
        print(str(exc))
        print("FAIL")
        return 1

    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
        fh.write("\n")

    print(f"OK  {args.out}  (handoff_id={doc['handoff_id']}, created_by={doc['created_by']})")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))