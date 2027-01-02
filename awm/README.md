# AWM — Agentic Workspace Manager

Implementation of the AWM milestones in [`design-specs` PR #83](https://github.com/smaniktahla/design-specs/pull/83)
(merged companion to the ALM epic, PR #76). AWM extends AEG/ALM with workspace
identity, storage and lifecycle; it does not introduce a new scheduler, task
queue or messaging transport.

## AWM-0 — Read-only fleet audit (shipped)

`awm/scan.py` + `awm/awm0_audit.py` enumerate configured roots across
authorized hosts and classify what they find:

- `scan.py` runs **remotely via stdin pipe** (`ssh host "python3 - --roots=…" < scan.py`),
  touching nothing on the target host beyond reads. Git state uses
  `git --no-optional-locks` (never writes index/refs); sizes use `du -sk` under
  timeouts; processes via `ps -eo`. File contents are never read.
- `awm0_audit.py` dispatches scans, cross-checks git remotes against GitHub
  (`gh repo view`, read-only), and classifies: duplicates (same remote in
  multiple places), orphan candidates (remotes gone/archived/absent), protected
  work (dirty / unpushed / stashed / worktrees), and growth buckets by activity
  recency. Unreachable hosts are recorded as **unknown, never guessed**.
- Output: `awm0-results.json` (full data), `hosts/<host>.jsonl` (raw records),
  `report.md` (summary). Results contain host paths — **operator-private;
  keep them out of this public repo**.

### Usage

```sh
python3 -m awm.awm0_audit --config hosts.json --out results/ [--only ai1,ai2]
```

`hosts.json` maps host aliases (ssh-resolvable) to `roots`, `max_depth` and an
`enabled` flag. See `hosts.example.json` for the shape (placeholders only; the
real config lives outside this repo).

### Known limitations (honest, recorded)

- Repos with unreadable `.git/HEAD` land in the `unknown` mtime bucket rather
  than being dropped.
- Process-to-workspace attribution is path matching; active-session detection
  is approximate.
- No writes, no deletions, no credential reads — by design (AWM-0 acceptance:
  "no writes to inspected workspaces").

## Later milestones (not yet implemented)

- **AWM-1** provisioning (idempotent, stable workspace IDs, registries).
- **AWM-2** reconciliation (desired vs observed vs admission state).
- **AWM-3** preservation & retirement (policy-qualified, dry-run, protected
  classes, restore tests). No destructive operations until separately
  authorized.
- **AWM-4** AEG integration (workspace health in the existing dashboard).

Reuse map: filesystem discovery/metadata here is reusable by later milestones
and by Archive Search's source connectors; do not build a parallel service.
