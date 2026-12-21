# PR #69 review — Ralf local execution scaffolding (reuse assessment for AEG)

**Author: Ralf (Hermes/Qwen4-35B-A3B)**
**Reviewed: 2026-12-21** against design-specs main (merge commit 09f9132, PR head 1ff5916).
**Purpose:** the checkpoint flagged "PR 69 full diff review still required before AEG implementation reuses its scaffolding." This closes that item.

## Scope reviewed (full diff)

| File | Lines | Verdict |
|---|---|---|
| `integrations/agents/ralf/local/executor.py` | +399 | Core; strongest reusable piece |
| `integrations/agents/ralf/local/pickup.py` | +102 | Admission/pickup loop |
| `integrations/agents/ralf/local/admit.py` | +52 | Private-manifest binding |
| `integrations/agents/ralf/local/bridge.py` | +60 | Sandboxed Aider relay |
| `integrations/agents/ralf/local/metrics.py` | +39 | Direct AEG precursor |
| `integrations/agents/ralf/local/test_executor.py` | +44 | Isolation/budget tests |
| `integrations/agents/ralf/local/README.md` | +31 | Operating contract, rollback |
| `integrations/agents/ralf/lane.py` | +8 | Commercial dispatch fail-closed |
| `ralf-local.service` / `.timer` | +18 | systemd oneshot/timer |
| `experiments/local-inference/2026-12-18-ralf/*` | +953 | Real benchmark evidence |

## Findings relevant to AEG

1. **`metrics.py` is the closest existing artifact to AEG task-cost attribution (AEG-02).** It recomputes per-task usage from two private files: `checkpoint.json` (calls, tokens, elapsed, patch digest, outcome) and `gpu.csv` (nvidia-smi `-l 2` samples: VRAM MiB, util %, power draw → sampled GPU-Wh). This is exactly the empirical capability-profile / cost-attribution data shape AEG needs, produced by a real executor rather than a design sketch.
2. **`checkpoint.json` write-per-step is a durable, resumable state pattern** matching AEG's checkpoint discipline: every phase (isolated snapshot, search, local inference, validated, sealed) persists state atomically via tmp+replace, with peak child RSS recorded. AEG collector could ingest `local-runs/<task>/checkpoint.json` as a fourth telemetry source (task-level tokens + energy), complementing the existing Codex/Claude/Hermes adapters.
3. **Budget enforcement is explicit and layered** — wall time (1100 s executor / 1200 s SIGALRM pickup), call count (8), serialized request size (68 KB), generated tokens (6500), patch-size bound (100 KB), stall detection via patch-digest repetition, and `finish_reason != stop` → problems. These map directly onto AEG governor reserves and adaptive-concurrency decisions (AEG-04/AEG-06): PR 69 is a working reference implementation of "bounded, advisory-before-enforcement" execution.
4. **Isolation model is sound for untrusted-ish local jobs:** `git archive` of a pinned full SHA → tar extract → symlink removal → synthetic git history → detached worktree; bwrap `--unshare-all --clearenv` sandbox; loopback-only gate (127.0.0.1:8791) with `NoRedirect` + empty proxy handler; review mode consumes a frozen, sha256-verified diff and never mounts a writer checkout.
5. **Admission binding prevents remote-text privilege escalation:** pickup requires a locally written `.job` manifest whose `instructions` byte-match the ATQ task, type `ralf_local`, `assigned_to=human`, dependency tasks `done`, and 8-hex id validation. Remote task text alone cannot grant execution — consistent with AEG's "advisory records must be visually labeled; nothing in a status view executes."
6. **Commercial dispatch is fail-closed by default** (`lane.py` +8): every dispatch requires an owner-provisioned one-use permit file (`commercial-permits/<task>.<action>.<worker>`); absence raises "Commercial dispatch suspended." Matches the zero-commercial-budget standing rule.
7. **Real evidence exists:** `metrics.json` records completed runs (e.g. task 92e6ccc3: 171 s, 8 calls, 85.7k prompt tokens, 18.13 sampled GPU-Wh, outcome=candidate). These runs are a legitimate AEG historical corpus for capability profiles once local-runs dirs are reachable.

## Cautions for reuse (do NOT copy)

- Hardcoded constants in `executor.py`: gate port 8791, model alias `gemma4`, `enable_thinking: False`, Aider tool path. AEG adapters must stay provider-neutral (AEG architectural principle) — parameterize or re-derive these.
- `metrics.py` parses a 5-column CSV with positional indexing and no header validation; brittle. AEG's normalized store + content dedup is the better ingestion target.
- `pickup.py` processes exactly one job per tick and returns; fine for oneshot/timer but AEG concurrency governance would need queue-aware scheduling.
- The README's own caveat stands: "ATQ done means a candidate passed the specified checks. Acceptance depends on their adequacy." AEG forecasting should treat executor-reported outcomes as advisory, verified against independent checks.

## Verdict

PR #69 is **approved for scaffolding reuse** by AEG implementation, with the cautions above. The concrete next integration opportunity: extend the AEG collector with a `local_runs` adapter reading `checkpoint.json` + `gpu.csv` per completed local task — the only source in the system with per-task energy attribution. Not started; requires a branch + PR when prioritized.