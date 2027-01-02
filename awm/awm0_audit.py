#!/usr/bin/env python3
"""AWM-0 fleet audit orchestrator (design-specs PR #83).

Read-only across the fleet: dispatches awm/scan.py over ssh into each
authorized host, cross-checks git remotes against GitHub, and produces a
classified report:

- duplicates (same remote cloned/worktree'd in multiple places)
- orphan candidates (remotes gone/archived on GitHub, or remotes-less repos)
- protected work (dirty trees, unpushed commits/stashes, worktrees)
- growth buckets (activity recency + size)
- unreachable hosts recorded as unknown (never guessed)

No writes happen on any audited host. Nothing is deleted. Results contain
host paths and are operator-private: keep them out of public repos.

Usage:
    python3 -m awm.awm0_audit --config awm/hosts.json --out results/
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCAN = HERE / "scan.py"
GH_TIMEOUT = 30
GITHUB_RE = re.compile(r"github\.com[:/](?:([\w.-]+)/([\w.-]+?))(?:\.git)?$")


def sh(cmd, timeout):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except FileNotFoundError:
        return -2, "", "missing:" + cmd[0]


def scan_host(host, roots, max_depth, ssh_timeout):
    """Run the scanner on one host; return (status, records, error)."""
    cmd = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", "-T", host,
           "python3 - " + " ".join("--roots=" + r for r in roots) +
           " --max-depth=" + str(max_depth)]
    t0 = time.time()
    try:
        r = subprocess.run(cmd, stdin=open(SCAN, "rb"), capture_output=True,
                           text=True, timeout=ssh_timeout)
    except subprocess.TimeoutExpired:
        return "timeout", [], f"scan exceeded {ssh_timeout}s"
    except FileNotFoundError as e:
        return "unknown", [], str(e)
    if r.returncode != 0:
        return "unreachable", [], (r.stderr.strip()[:300] or f"exit {r.returncode}")
    records = []
    saw_summary = False
    for line in r.stdout.splitlines():
        line = line.strip()
        if not line or not line.startswith("{"):
            continue
        try:
            rec = json.loads(line)
        except json.JSONDecodeError:
            continue
        records.append(rec)
        if rec.get("kind") == "scan_summary":
            saw_summary = True
    if not saw_summary:
        # ssh connected but the scanner produced no summary — treat as failure,
        # never as a clean empty result.
        return "no-summary", [], (r.stderr.strip()[:300] or "scanner emitted no scan_summary")
    return "ok", records, None


def github_state(slug):
    """Read-only gh lookup: returns dict or None on lookup failure."""
    rc, out, err = sh(["gh", "repo", "view", slug, "--json",
                       "nameWithOwner,isArchived,visibility,pushedAt,updatedAt,url"],
                      timeout=GH_TIMEOUT)
    if rc == 0:
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            pass
    return None


def classify_hosts(host_results, gh_cache):
    git_repos = {}      # path -> record (per host)
    remotes = {}        # normalized remote -> [locations]
    for host, recs in host_results.items():
        for r in recs:
            if r.get("kind") != "git_repo":
                continue
            r["host"] = host
            git_repos[r["path"]] = r
            remote = r.get("remote")
            if remote:
                remotes.setdefault(remote, []).append({"host": host, "path": r["path"]})

    # GitHub cross-check (unique remotes only)
    unique = set(remotes)
    for remote in sorted(unique):
        m = GITHUB_RE.search(remote)
        if not m:
            gh_cache[remote] = {"state": "non-github", "slug": remote}
            continue
        slug = m.group(1) + "/" + m.group(2)
        if remote in gh_cache:
            continue
        state = github_state(slug)
        if state is None:
            gh_cache[remote] = {"state": "not-found-or-private", "slug": slug}
        elif state.get("isArchived"):
            gh_cache[remote] = {"state": "archived", "slug": slug, "url": state.get("url")}
        else:
            gh_cache[remote] = {"state": "active", "slug": slug, "url": state.get("url"),
                                "visibility": state.get("visibility"),
                                "pushed_at": state.get("pushedAt")}

    # Duplicates: same remote, multiple locations
    duplicates = []
    for remote, locs in remotes.items():
        if len(locs) > 1:
            duplicates.append({"remote": remote, "locations": locs,
                               "github": gh_cache.get(remote, {})})

    # Orphan candidates: repos whose remote is gone on GitHub, plus no-remote repos
    orphans = []
    for path, r in git_repos.items():
        remote = r.get("remote")
        if not remote:
            orphans.append({"host": r["host"], "path": path, "reason": "no-remote",
                           "dirty": r.get("dirty", 0)})
        elif gh_cache.get(remote, {}).get("state") in ("not-found-or-private", "archived"):
            orphans.append({"host": r["host"], "path": path,
                            "reason": gh_cache[remote]["state"], "remote": remote,
                            "dirty": r.get("dirty", 0)})

    # Protected: dirty, unpushed, stashed, or worktree
    protected = []
    for r in git_repos.values():
        flags = []
        if (r.get("dirty") or 0) > 0:
            flags.append(f"dirty:{r['dirty']}")
        if (r.get("untracked") or 0) > 0:
            flags.append(f"untracked:{r['untracked']}")
        if (r.get("ahead") or 0) > 0:
            flags.append(f"ahead:{r['ahead']}")
        if (r.get("stash") or 0) > 0:
            flags.append(f"stash:{r['stash']}")
        if r.get("branches_no_upstream"):
            flags.append(f"no-upstream-branches:{len(r['branches_no_upstream'])}")
        if r.get("worktrees") and len(r["worktrees"]) > 1:
            flags.append("multi-worktree")
        if flags:
            protected.append({"host": r["host"], "path": r["path"],
                              "flags": flags, "size_kb": r.get("size_kb"),
                              "remote": r.get("remote")})

    # Growth buckets by last-commit/HEAD mtime recency
    now = time.time()
    buckets = {"active_lt_30d": [], "recent_lt_90d": [], "stale_lt_1y": [],
               "old_ge_1y": [], "unknown": []}
    total_kb = 0
    for r in git_repos.values():
        kb = r.get("size_kb") or 0
        total_kb += kb
        mtime = r.get("mtime")
        if not mtime:
            buckets["unknown"].append(r)
            continue
        age = now - mtime
        key = ("active_lt_30d" if age < 30 * 86400 else
               "recent_lt_90d" if age < 90 * 86400 else
               "stale_lt_1y" if age < 365 * 86400 else "old_ge_1y")
        buckets[key].append({"host": r["host"], "path": r["path"],
                             "size_kb": kb, "mtime": mtime,
                             "remote": r.get("remote")})
    return {"git_repos": git_repos, "remotes": remotes, "duplicates": duplicates,
            "orphans": orphans, "protected": protected, "buckets": buckets,
            "total_git_kb": total_kb, "gh_cache": gh_cache}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True, help="hosts JSON")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--ssh-timeout", type=int, default=1800)
    ap.add_argument("--only", default=None, help="comma-separated host subset")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    hosts = cfg.get("hosts", {})
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    only = set(args.only.split(",")) if args.only else None
    host_results = {}
    errors = {}
    for host, hcfg in hosts.items():
        if only and host not in only:
            continue
        if not hcfg.get("enabled", True):
            errors[host] = "disabled"
            continue
        print(f"[awm0] scanning {host} (roots={hcfg.get('roots')})", flush=True)
        status, recs, err = scan_host(host, hcfg.get("roots", []),
                                      hcfg.get("max_depth", 6), args.ssh_timeout)
        host_results[host] = recs if status == "ok" else []
        if status != "ok":
            errors[host] = f"{status}: {err}"
        print(f"[awm0] {host}: {status}, {len(recs)} records", flush=True)

    analysis = classify_hosts(host_results, {})
    analysis["errors"] = errors
    analysis["generated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.gmtime())
    (out / "awm0-results.json").write_text(json.dumps(analysis, indent=2, default=str))

    # Per-host raw records for deeper drill-down
    (out / "hosts").mkdir(exist_ok=True)
    for host, recs in host_results.items():
        (out / "hosts" / f"{host}.jsonl").write_text(
            "\n".join(json.dumps(r, default=str) for r in recs))

    # Markdown summary
    md = ["# AWM-0 Fleet Audit", "",
          f"Generated: {analysis['generated_at']}  ",
          f"Hosts scanned: {len(host_results)}  ",
          f"Git repositories found: {len(analysis['git_repos'])}  ",
          f"Total git worktree size: {analysis['total_git_kb'] / 1048576:.1f} GiB", ""]
    if errors:
        md.append("## Unreachable / unknown hosts (recorded honestly, never guessed)")
        for h, e in sorted(errors.items()):
            md.append(f"- `{h}`: {e}")
        md.append("")
    if analysis["protected"]:
        md.append("## Protected work (dirty / unpushed / stashed / worktrees)")
        for p in sorted(analysis["protected"], key=lambda x: -(x["size_kb"] or 0)):
            md.append(f"- `{p['host']}` `{p['path']}` — {', '.join(p['flags'])}"
                      + (f" ({(p['size_kb'] or 0) / 1048576:.1f} GiB)" if p["size_kb"] else ""))
        md.append("")
    if analysis["duplicates"]:
        md.append("## Duplicate candidates (same remote, multiple locations)")
        for d in analysis["duplicates"]:
            md.append(f"- `{d['remote']}`: " + ", ".join(
                f"`{l['host']}`:`{l['path']}`" for l in d["locations"]))
        md.append("")
    if analysis["orphans"]:
        md.append("## Orphan candidates (verify before any retirement)")
        for o in analysis["orphans"][:100]:
            md.append(f"- `{o['host']}` `{o['path']}` — {o['reason']}"
                      + (f" ({o.get('remote', '')})" if o.get("remote") else ""))
        md.append("")
    md.append("## Growth buckets (git worktrees)")
    for name, items in analysis["buckets"].items():
        kb = sum(i["size_kb"] or 0 for i in items)
        md.append(f"- {name}: {len(items)} repos, {kb / 1048576:.1f} GiB")
    md.append("")
    (out / "report.md").write_text("\n".join(md))
    print(f"[awm0] wrote {out / 'report.md'} and {out / 'awm0-results.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
