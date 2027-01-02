#!/usr/bin/env python3
"""AWM-0 read-only workspace scanner (design-specs PR #83, AWM-0 milestone).

Piped over ssh into `python3 -` on the target host; emits one JSON object per
line (JSONL) on stdout. Touches nothing on the host beyond reads:

- git state via `git --no-optional-locks` (never writes index/refs)
- sizes via `du -sk` under timeouts
- processes via `ps -eo`
- metadata (stat) only; file contents are never read

Record kinds: git_repo, project_dir, cache_dir, log_file, process, mount,
scan_error, scan_summary.

Usage (orchestrator): ssh -nT host "python3 - --roots=/a --roots=/b --max-depth=6" < scan.py
"""
import fnmatch
import json
import os
import re
import subprocess
import sys
import time

GIT_OPTIONAL_LOCKS = "0"

PRUNE_DIRS = {
    "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "dist", "build", ".next", ".tox",
    "site-packages", ".gradle", ".cache", ".npm", ".snap", "snap",
}

CACHE_NAMES = {
    "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache",
    ".mypy_cache", ".ruff_cache", "dist", "build", ".next", ".tox",
    ".gradle", ".cache", ".npm", "target", ".yarn", ".turbo",
}

PROJECT_MARKERS = (
    "pyproject.toml", "package.json", "Cargo.toml", "go.mod",
    "Dockerfile", "compose.yaml", "docker-compose.yml",
)
PROJECT_MARKER_GLOBS = ("*.csproj", "*.sln")

GIT_DIR_TIMEOUT = 15
DU_TIMEOUT = 20
DU_BATCH_TIMEOUT = 120
DU_CAP = 100


def emit(**kw):
    print(json.dumps(kw, default=str), flush=True)


def run(cmd, timeout=GIT_DIR_TIMEOUT, env=None):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                           env=env or {**os.environ, "GIT_OPTIONAL_LOCKS": GIT_OPTIONAL_LOCKS})
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except subprocess.TimeoutExpired:
        return -1, "", "timeout"
    except FileNotFoundError:
        return -2, "", "missing:" + cmd[0]
    except Exception as e:  # noqa: BLE001
        return -1, "", type(e).__name__


def git_info(path):
    """Read-only git state for a repository/worktree directory."""
    info = {}
    rc, out, _ = run(["git", "-C", path, "remote", "get-url", "origin"])
    if rc == 0 and out:
        info["remote"] = out
    else:
        rc2, out2, _ = run(["git", "-C", path, "remote"])
        if rc2 == 0 and out2:
            first = out2.splitlines()[0].split()[0]
            rc3, url, _ = run(["git", "-C", path, "remote", "get-url", first])
            info["remote"] = url if rc3 == 0 else None
            info["remote_name"] = first
    rc, out, _ = run(["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"])
    info["branch"] = out if rc == 0 else None
    rc, out, _ = run(["git", "-C", path, "rev-parse", "--short", "HEAD"])
    info["head"] = out if rc == 0 else None
    rc, out, _ = run(["git", "-C", path, "log", "-1", "--format=%cI"])
    info["last_commit"] = out if rc == 0 else None
    rc, out, err = run(["git", "-C", path, "status", "--porcelain=v1", "--untracked-files=all"])
    if rc == 0:
        lines = [l for l in out.splitlines() if l.strip()]
        info["dirty"] = sum(1 for l in lines if not l.startswith("??"))
        info["untracked"] = sum(1 for l in lines if l.startswith("??"))
    else:
        info["dirty"] = -1
        info["untracked"] = -1
        info["status_error"] = err[:120]
    rc, out, _ = run(["git", "-C", path, "stash", "list"])
    info["stash"] = len(out.splitlines()) if rc == 0 and out else 0
    rc, out, _ = run(["git", "-C", path, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"])
    if rc == 0 and out:
        info["upstream"] = out
        rc, out2, _ = run(["git", "-C", path, "rev-list", "--left-right", "--count", "HEAD..." + out])
        if rc == 0 and out2:
            parts = out2.split()
            if len(parts) == 2:
                info["ahead"], info["behind"] = int(parts[0]), int(parts[1])
    else:
        info["upstream"] = None
    rc, out, _ = run(["git", "-C", path, "branch", "-vv"])
    if rc == 0:
        info["branches_no_upstream"] = [
            l.split()[1] for l in out.splitlines()
            if ": [no upstream" in l and len(l.split()) > 1
        ]
    rc, out, _ = run(["git", "-C", path, "worktree", "list", "--porcelain"])
    if rc == 0:
        paths = [l[8:] for l in out.splitlines() if l.startswith("worktree ")]
        info["worktrees"] = paths
    # .git as a file => this directory is a linked worktree (or submodule)
    gitfile = os.path.join(path, ".git")
    info["is_worktree_file"] = os.path.isfile(gitfile)
    if info["is_worktree_file"]:
        try:
            with open(gitfile, "r", encoding="utf-8", errors="replace") as f:
                info["gitdir_ref"] = f.read().strip()[:200]
        except OSError:
            info["gitdir_ref"] = None
    return info


def du_size(path, timeout=DU_TIMEOUT):
    rc, out, _ = run(["du", "-sk", path], timeout=timeout)
    if rc == 0 and out:
        return int(out.split()[0])
    return None


def walk_roots(roots, max_depth):
    """Yield (path, depth) for every directory within max_depth of each root,
    pruning nothing except the .git internals (we handle markers ourselves)."""
    for root in roots:
        if not os.path.isdir(root):
            emit(kind="scan_error", scope="root", root=root, error="not-a-directory")
            continue
        for dirpath, dirnames, _filenames in os.walk(root):
            depth = dirpath.count(os.sep) - root.count(os.sep)
            if depth > max_depth:
                dirnames[:] = []
                continue
            dirnames[:] = [d for d in dirnames if d != ".git"]
            yield dirpath, depth


def main():
    argv = sys.argv[1:]
    roots = [a.split("=", 1)[1] for a in argv if a.startswith("--roots=")]
    max_depth = 6
    for a in argv:
        if a.startswith("--max-depth="):
            max_depth = int(a.split("=", 1)[1])
    if not roots:
        emit(kind="scan_error", scope="args", error="no --roots supplied")
        return 2
    started = time.time()
    emit(kind="scan_start", host=os.uname().nodename, roots=roots,
         max_depth=max_depth, pid=os.getpid())

    git_seen = set()
    project_dirs = {}   # dir -> marker
    cache_dirs = []     # (path, name)
    logs = []           # (path, size, mtime)
    file_count = 0
    truncated = False

    for dirpath, depth in walk_roots(roots, max_depth):
        if file_count > 250000:
            truncated = True
            break
        try:
            entries = os.scandir(dirpath)
            names = []
            for e in entries:
                names.append(e.name)
                file_count += 1
                if file_count > 250000:
                    truncated = True
                    break
            entries.close()
        except OSError:
            continue

        if ".git" in names:
            gpath = dirpath
            if gpath not in git_seen:
                git_seen.add(gpath)
                rec = {"kind": "git_repo", "path": gpath}
                rec.update(git_info(gpath))
                rec["size_kb"] = du_size(gpath)
                try:
                    rec["mtime"] = int(os.stat(os.path.join(gpath, ".git", "HEAD")).st_mtime)
                except OSError:
                    rec["mtime"] = None
                emit(**rec)
            continue

        for marker in PROJECT_MARKERS:
            if marker in names:
                if dirpath not in project_dirs:
                    project_dirs[dirpath] = marker
                break
        else:
            for pat in PROJECT_MARKER_GLOBS:
                if any(fnmatch.fnmatch(n, pat) for n in names):
                    if dirpath not in project_dirs:
                        project_dirs[dirpath] = pat
                    break

        for name in names:
            if name in CACHE_NAMES:
                cache_dirs.append((os.path.join(dirpath, name), name))
            elif name.endswith(".log"):
                lp = os.path.join(dirpath, name)
                try:
                    st = os.stat(lp)
                    if st.st_size >= 1048576:
                        logs.append((lp, st.st_size, int(st.st_mtime)))
                except OSError:
                    pass

    # Batch du for cache dirs (capped; one timeout covers the batch)
    cache_results = {}
    batch = cache_dirs[:DU_CAP]
    if batch:
        rc, out, _ = run(["du", "-sk"] + [p for p, _ in batch], timeout=DU_BATCH_TIMEOUT)
        if rc == 0 and out:
            for line in out.splitlines():
                parts = line.split(None, 1)
                if len(parts) == 2:
                    try:
                        cache_results[parts[1]] = int(parts[0])
                    except ValueError:
                        pass
    for path, name in batch:
        emit(kind="cache_dir", path=path, name=name, size_kb=cache_results.get(path),
             truncated=len(cache_dirs) > DU_CAP)
    if len(cache_dirs) > DU_CAP:
        emit(kind="cache_dir_note", found=len(cache_dirs), measured=len(batch))

    for path, size, mtime in logs[:200]:
        emit(kind="log_file", path=path, size_bytes=size, mtime=mtime)

    # Active processes referencing any scanned root
    rc, ps_out, _ = run(["ps", "-eo", "pid,user,etime,args"], timeout=10)
    if rc == 0:
        root_prefixes = [r.rstrip("/") + "/" for r in roots]
        for line in ps_out.splitlines()[1:]:
            for rp in root_prefixes:
                if rp in line:
                    emit(kind="process", pid=line.split()[0],
                         user=line.split()[1], etime=line.split()[2],
                         cmdline=line.split(None, 3)[3] if len(line.split(None, 3)) > 3 else "")
                    break

    # Mount/df per root
    for root in roots:
        rc, out, _ = run(["df", "-k", root], timeout=10)
        if rc == 0 and out:
            lines = out.splitlines()
            try:
                emit(kind="mount", root=root, filesystem=lines[1].split()[0],
                     size_kb=int(lines[1].split()[1]), used_kb=int(lines[1].split()[2]),
                     use_pct=lines[1].split()[4])
            except (IndexError, ValueError):
                pass

    emit(kind="scan_summary", host=os.uname().nodename, elapsed_s=round(time.time() - started, 1),
         git_repos=len(git_seen), project_dirs=len(project_dirs),
         cache_dirs=len(cache_dirs), logs=len(logs[:200]), truncated=truncated)
    return 0


if __name__ == "__main__":
    sys.exit(main())
