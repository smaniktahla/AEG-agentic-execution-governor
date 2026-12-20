# AEG (Agentic Execution Governor) — Durable Project Checkpoint

Author: Ralf (Hermes/Qwen4-35B-A3B)
Established: 2026-12-19 (post-recovery)
Status: Active — primary engineering ownership held by Ralf
Purpose: Project state that survives context exhaustion. Update at every milestone; never rely on conversational memory.

> **Repo migration (2026-12-20, Claude on AI1, approved by Salil; pull-down
> confirmed by Ralf 2026-12-20):** AEG has its own dedicated public repo —
> this one. It carries over this file, `research/phase-a-reconciliation.md`,
> `research/phase-b-telemetry-findings.md`, and the Phase C forecasting
> prototype (from design-specs PR #70, merged).
> `previous-session-transcript.md` was deliberately left out of this public
> repo (raw/uncurated) and lives only at
> `~/hermes-ralf-webapp/work/aeg/recovery/previous-session-transcript.md`.
> **All new AEG work belongs in this repo.** The old `work/aeg/` directory
> (checkpoint, design/, recovery/) is historical/superseded.

---

## 1. Mission and scope (unchanged)

Standalone commercial product helping developers manage compute consumed by agentic coding tools. Extends QAAO concept and AIRD program.

Requirements AEG-01..09 (resource visibility, workload awareness, predictive consumption, interactive controls, model comparison/simulation, adaptive recommendations, capacity calendar, portfolio awareness, empirical capability profiles) and architectural principles (local-first, provider-neutral adapters, explicit uncertainty, advisory-before-enforcement, standalone operation) are recorded verbatim in:
- `profile/.hermes_history` entry 2026-12-19 00:49:48 (full brief, host-local)
- Recovered transcript: local-only (see migration note above)

Budget: zero commercial inference without explicit authorization.

## 2. Recovery assessment (2026-12-19)

### What survived
| Artifact | Location | State |
|---|---|---|
| Original AEG brief | `profile/.hermes_history` (entry 00:49:48) | Complete (host-local) |
| Previous session transcript (63 msgs) | `work/aeg/recovery/previous-session-transcript.md` (host-local; deliberately not public) | Extracted and complete |
| Phase A reconciliation | `research/phase-a-reconciliation.md` (this repo) | Complete |
| Phase B telemetry findings | `research/phase-b-telemetry-findings.md` (this repo) | Complete incl. 2026-12-20 gap closure |
| Phase C forecasting prototype | `forecasting-prototype/` (this repo; origin design-specs commit c3d9b91) | 23/23 tests, byte-deterministic example |
| Compaction-hardening work | `work/compaction-hardening/repo` — branch `fix/compression-truncation-recovery`, commits `bd61f08f`, `0075200b` | Committed locally; unpushed (upstream is NousResearch — push is Salil's call) |
| design-specs checkout | `work/aeg/design-specs` on main, tracking origin | Clean (host-local; prototype now lives in this repo) |
| ATQ records | live via ralf_atq; no AEG task queued yet | — |

### What was LOST in the 2026-12-19 context-exhaustion incident (now RECOVERED)
Previous session timeline (from `profile/logs/agent.log`, session b80b813b):
- 00:49–00:57: Phase A nearly complete (repos mapped, PRs 56/59/68/69 reviewed, master plan + evaluation contract + capability registry + inference-availability proposal read, authorship standards checked). Phase B started: AI2 telemetry surfaces probed (Claude Code, Codex, Antigravity, Hermes session logs, local inference endpoints); Claude Code telemetry confirmed; Hermes/Codex token-event record structures sampled.
- 00:57: turn failed mid-work ("This turn did not complete").
- 00:58–08:04+: session stuck at ~65k tokens against the 65,536 window. Preflight compression repeatedly skipped (compression-lock contention, "another path is compressing"), session-hygiene compression abandoned on 10s turn-hold budget, API calls truncated (`finish_reason=length`, outputs of 88/54/20 tokens). Every "continue" rejected with "Your request was not processed."

Lost work status (recovery approved by Salil 2026-12-19, extracted from `profile/state.db`):
1. Phase A reconciliation notes → **recovered**, in `research/phase-a-reconciliation.md` (this repo).
2. Phase B telemetry findings (Claude Code/Codex/Antigravity/Hermes formats, samples, PR 69 metrics.py review) → **recovered**, in `research/phase-b-telemetry-findings.md` (this repo); all six gaps closed 2026-12-20 (see that file).
3. Full transcript → host-local only (648 lines, 168K chars).

Nothing was committed or pushed during the previous AEG session — no code loss, only research loss.

## 3. Existing related work (reconciled 2026-12-19)

| PR | Branch | State | Relevance |
|---|---|---|---|
| 56 | chatgpt/aird-master-plan-v0.1 | MERGED | AIRD master plan → `specs/ai-infrastructure-rd/master-plan.md` |
| 59 | chatgpt/aird-resilience-quota-memory | DRAFT | Inference availability + quota-aware orchestration (QAAO ancestor) |
| 66 | chatgpt/aird-emergent-specialization | DRAFT | Empirical agent allocation (AEG-09 precursor) |
| 68 | codex/aird-quota | MERGED | Local coding agent evaluation vs accepted work |
| 69 | codex/aird-local-executor | OPEN | Ralf local execution + commercial dispatch controls; `integrations/agents/ralf/local/{admit,bridge,executor,metrics,pickup}.py` + tests — directly reusable telemetry/executor scaffolding |
| 70 | ralf/aeg-forecasting-prototype | MERGED (design-specs, 2026-12-20, 6fa04ea) | Phase C forecasting prototype — now `forecasting-prototype/` in this repo |

No AEG-named branch or PR exists anywhere except PR #70 (merged). AEG is greenfield on top of AIRD assets.

Key design-specs docs to reconcile (host-local checkout `work/aeg/design-specs`):
- `specs/ai-infrastructure-rd/master-plan.md`
- `specs/ai-infrastructure-rd/evaluation-and-benchmark-contract.md`
- `specs/ai-infrastructure-rd/shared-lab-infrastructure-matrix.md`
- `research/ai-infrastructure-rd/local-engineering.md`
- `standards/authorship.md`, `standards/engineering-ideals.md`, `AGENTS.md`

## 4. First-hand AEG telemetry (use case #1 — my own runtime)

Observed from `profile/logs/agent.log` + live config (evidence for design):
- Context window: 65,536 tokens (pre-hardening session); compaction threshold 55,705 (~85%).
- Failure modes witnessed: compression-lock contention (parallel compression paths skipping each other), hygiene-compression turn-hold budget abandonment (10s), truncated generations (`finish_reason=length`), gateway rejecting follow-ups while context pinned at limit.
- Token accounting available per API call: `in/out/total`, cache hit ratio (82–97% observed), latency, TTFB — a natural AEG telemetry source.
- Session state persisted in `state.db` (messages, session_model_usage, compression_locks, session_turn_leases) — durable, queryable.
- Post-hardening (compaction branch, committed locally, unpushed): bounded truncation-recovery ladder + `compression_max_tokens` ceiling; context expanded to 320K in current session config.

## 5. Execution plan

- [x] P0: durable state established (this checkpoint).
- [x] P1: Phase A reconciliation — DONE 2026-12-19: `research/phase-a-reconciliation.md` (replaces lost notes; recovered + re-verified against main).
- [x] P2: Phase B — recovered findings + post-recovery probes DONE 2026-12-19; gap closure DONE 2026-12-20: `research/phase-b-telemetry-findings.md`. Key result: Codex session logs carry live `rate_limits` (used_percent/window/resets_at) — QAAO-01 pattern natively; Claude Code JSONL carries `rate_limit_info`/`quotaLimits`; Antigravity confirmed NOT a token source (negative finding preserved).
- [x] P3: Phase C deterministic forecasting prototype — DONE 2026-12-19: `forecasting-prototype/` (origin commit c3d9b91). 23/23 tests; all six owner-mandated scenarios covered; epistemic availability model (MEASURED/INFERRED/UNKNOWN + confidence + freshness) per owner directive; reserves sized for checkpoint/recover/communicate/handoff; spike re-baselining; shared-pool min accounting; deterministic byte-stable example.
- [x] P4: PR #70 (branch ralf/aeg-forecasting-prototype) — **MERGED into design-specs main 2026-12-20** (6fa04ea) by Claude/Salil after independent review. Prototype now lives in this repo.
- [x] P4b: Phase B gap closure — COMPLETE 2026-12-20 (see `research/phase-b-telemetry-findings.md`).
- [x] P4c: Repo migration confirmed — 2026-12-20: new repo pulled down (main @ 7c06d900); prototype byte-identical to design-specs, 23/23 tests green, example output byte-stable; this branch syncs the stale checkpoint/Phase-B state that the seed commit carried.
- [ ] P5: Next — adapter layer mapping verified telemetry sources (Codex jsonl `rate_limits`, Hermes `state.db`, Claude Code JSONL `quotaLimits`) into the Observation schema (bridging Phase B → Phase C prototype), then Phase D dashboard prototype (stretch). **Open question for Salil:** queue an ATQ task for durable AEG continuation?

Escalation triggers unchanged: material architecture conflicts, production disruption, security changes, commercial spend.

## 6. Pending approvals / blockers

- None outstanding. Transcript extraction approved by Salil 2026-12-19 and completed.
- Flagged for awareness (not blocking): QAAO PR 59 is a DRAFT that AEG design will absorb/supersede — Salil to note when AEG design lands (Phase A §3).
- PR 69 full diff review still required before AEG implementation reuses its scaffolding.
- Compaction-hardening commits (`bd61f08f`, `0075200b`) are committed locally but unpushed — their remote is NousResearch upstream; push/PR needs Salil's decision.

---
*Update this file at every milestone. Last updated: 2026-12-20, Ralf.*