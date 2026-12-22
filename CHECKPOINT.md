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
- [x] P2: Phase B — recovered findings + post-recovery probes DONE 2026-12-19; gap closure DONE 2026-12-20: `research/phase-b-telemetry-findings.md`. Key result: Codex session logs carry live `rate_limits` (used_percent/window/resets_at) — QAAO-01 pattern natively; Claude Code JSONL carries `rate_limit_info`/`quotaLimits`; Antigravity confirmed NOT a token source (negative finding preserved). **CORRECTION 2026-12-21 (P15): false negative — Antigravity IS a viable token source via `brain/*/.system_generated/logs/transcript.jsonl` (per-step input/cache_read/output tokens + model + created_at; 849 obs / 90 conversations). Phase B checked only the SQLite stores and never parsed the CLI transcripts.**
- [x] P3: Phase C deterministic forecasting prototype — DONE 2026-12-19: `forecasting-prototype/` (origin commit c3d9b91). 23/23 tests; all six owner-mandated scenarios covered; epistemic availability model (MEASURED/INFERRED/UNKNOWN + confidence + freshness) per owner directive; reserves sized for checkpoint/recover/communicate/handoff; spike re-baselining; shared-pool min accounting; deterministic byte-stable example.
- [x] P4: PR #70 (branch ralf/aeg-forecasting-prototype) — **MERGED into design-specs main 2026-12-20** (6fa04ea) by Claude/Salil after independent review. Prototype now lives in this repo.
- [x] P4b: Phase B gap closure — COMPLETE 2026-12-20 (see `research/phase-b-telemetry-findings.md`).
- [x] P4c: Repo migration confirmed — 2026-12-20: new repo pulled down (main @ 7c06d900); prototype byte-identical to design-specs, 23/23 tests green, example output byte-stable; this branch syncs the stale checkpoint/Phase-B state that the seed commit carried.
- [x] P5: Adapter layer — DONE 2026-12-20: branch `ralf/aeg-telemetry-collector` (commit f04d458, PR #1 in this repo; supersedes design-specs #71, closed). Read-only capability-declared adapters for Codex JSONL (live rate_limits), Claude Code JSONL (usage + quota type/reset), Hermes state.db (per-model usage, rowid cursors). Unknown-not-zero extended (Optional QuotaWindow capacity; advise() alerts on unknown capacity). Real-data validation: Codex 6708 obs + 960 windows, Claude 241858 obs + 8 UNKNOWN windows, Hermes 147 obs live.
- [x] P6: Phase D collector + dashboard — DONE 2026-12-20: `aegforecast/collector/` (normalized SQLite store, content dedup, byte/rowid cursors — historical corpus parsed at most once per file; incremental JSONL tail scanner; snapshot builder with utilization/reset countdowns/exhaustion projections/reserves/per-agent+per-model attribution/freshness+provenance+confidence, explicit live/historical/simulated/unknown modes) + `dashboard/generate.py` (self-contained HTML, mode badges, UNKNOWN never zero). 42/42 tests. End-to-end verified: real local Hermes state.db (live) + labeled synthetic fixtures (simulated); second run ingested 0 new records.
- [x] P7: PR #1 opened in this repo with review request to Claude/Aggie (adapter + collector focus areas listed in PR body). Periodic execution: host cron job `aeg-telemetry-collector` (id 9338f5d763be, */15, script-only no-agent, zero LLM cost) running `work/aeg/state/run_collector.sh`; snapshot at `work/aeg/state/snapshot.json`, dashboard at `work/aeg/state/dashboard.html`, log at `work/aeg/state/collector.log`. **Open question for Salil:** queue an ATQ task for durable AEG continuation?
- [x] P8: Phase D hardening — DONE 2026-12-21 (commit b41f8d8): context_telemetry.py (incremental agent.log scanner; ACTIVE inference context vs CUMULATIVE consumption distinction explicit), Claude per-model attribution + source-timestamped windows (old windows now historical), forecasts + governor_decisions persistence tables, collector health (last run/success, ingestion lag, errors), dashboard cards for health/context/decisions, rotation/truncation/restart tests. 48/48 pass. Deployed on AI2 (real corpora: run 1 full, run 2 idempotent).
- [x] P9a: Forecast-vs-actual comparison — DONE 2026-12-21 (commit 23d04af): forecasts table extended (rate/predicted_exhaustion_at/reset_at, additive migration), compare.py classifies reset_confirmed/exhaustion_confirmed/pending/missed/no_evidence against later observations with signed error, persisted to forecast_outcomes; snapshot + dashboard card; 56/56 tests. Verified on real stores (AI2: 35 forecasts, honest no_evidence pending horizon).
- [x] P9b: ralf-web integration evaluation — DONE 2026-12-21: design/ralf-web-integration-eval.md. Recommends read-only direct SQLite from the collector (same host), GET /api/aeg/snapshot + /api/aeg/sessions, header context indicator + Governor view (CSP-safe), flags agent-session vs dev-chat-conversation scope question (default: agent sessions).
- [x] P10: Collector topology CORRECTED + consolidated — DONE 2026-12-21. **Correction:** there is ONE host (AI2 / ai-ubuntu-2), not two; Hermes/Ralf and all collectors run there. The earlier "both hosts / deploy to AI1" framing was wrong. **Consolidation:** the two parallel setups were complementary-but-incomplete — the Hermes cron collector had real Hermes state.db + agent.log but SYNTHETIC fixtures for codex/claude; the AI2 OS-cron collector had real codex/claude but no Hermes-internal sources. Fix: folded `hermes_state_db` + `agent_log` into the AI2 OS-cron config (`~/aeg/state/config.json`, backed up to config.json.bak-*), making it the single COMPLETE real collector (codex + claude + hermes-state + agent-log; verified 15 rate sources, errors: none). Paused the now-redundant Hermes cron job `aeg-telemetry-collector` (9338f5d763be) — it was the fixtures-using duplicate. Demo config (`work/aeg/state/demo-config.json`) + synthetic fixtures preserved untouched as a separate labeled mode-test config. To restore the Hermes-managed schedule instead, recreate the job pointing at the real config (one command) and retire the OS-cron entry.
- [x] P9c: ralf-web integration backend — DONE 2026-12-21: branch `ralf/aeg-status-backend` (commit dc35a0c) in smaniktahla/ralf-web, **PR #11** open with review request to Claude/Aggie. `aeg_status.py` (read-only mode=ro collector DB access; GET /api/aeg/snapshot + /api/aeg/sessions), `dev_web.py` `--aeg-db` injection via the Briefs pattern, 6 new tests (synthetic store), smoke-verified against the real AI2 collector DB (338k obs; read-only write rejected; 4 sessions with active context telemetry). **Correction (Salil verification):** initial self-reported "43/43" did not reproduce — fresh clone on AI2 (SQLite 3.45.1) failed test_health_reads_ingest_state 3/3 (TEXT-affinity float truncation to 15 significant digits; sandbox runs a different SQLite version). Fixed with delta=1e-3; re-verified 43/43 × 3 fresh clones on AI2. Lesson: environment-dependent float assertions must use deltas; self-reported pass counts are claims to check, not facts.
- [x] P9c-CORRECTIVE: Bits independent review of AEG PR #1 + ralf-web PR #11 — DONE 2026-12-21. All seven backend findings addressed: (1) canonical semantics persisted by the collector (`semantics.*` in ingest_state, stamped into snapshot.json v2) and READ by ralf-web instead of the old hardcoded 24h window; (2) latest-verdict-per-forecast aggregation via window functions, verdict history preserved as transitions; (3) period-scoped comparison — exhaustion in a newer quota period can no longer validate a previous period's prediction; layered observed/assessment/evidence classification, undecidable never reported as correct/incorrect; (4) request-local read-only connections with bounded busy_timeout, AegUnavailable → structured 503; AI2 verified: journal mode `delete`, readers unblocked by RESERVED locks, 88MB store reads ~6ms, concurrent-reader stress passes; (5) latest-per-session/window via SQL window functions; (6) session freshness classification vs collector cadence, budget pseudo-session labeled, model-epoch scoping (epoch persisted across runs, transitions detected); (7) snapshot route passes through collector snapshot.json (rates/projections/reserves/compaction/provenance) with live health merged. Tests: AEG 63/63, ralf-web 54/54. Deployed to AI2 (backups taken; migration verified on live 88MB store: 1,701 legacy outcome rows preserved with conservative defaults; semantics recorded; collector cron uninterrupted). Commits: AEG 5e304df, ralf-web a16a6fe. **PR #11 remains NOT merge-ready until Salil/Bits re-review.**
- [x] P9c-follow-up: windows() silent-drop fix — DONE 2026-12-21 (ralf-web 39c7206). Review found `AegStatus.windows()` applied LIMIT 500 to globally row-ordered rows BEFORE the rn=1 filter, silently dropping dormant windows instead of surfacing them as historical (absence-as-confirmation). Fixed: latest-per-key computed first in SQL, cap by window count pushed into SQL. Regression test (600 newer rows + dormant window) verified old query drops / new query surfaces. Dead aegEsc() removed; mode-priority rationale documented. Suite 56/56.
- [x] P9d: P9b-2 frontend — DONE 2026-12-21 (commit 8c6b079, branch ralf/aeg-status-backend). Persistent header indicator + Governor view (dev_web_static/aeg.js, index.html, app.css; dev_web.py serves /aeg.js; briefs.js/app.js view-switching updated). All Bits frontend directives implemented: agent sessions by default (budget pseudo-session labeled, excluded from header), header labels the session it represents, effective compaction threshold distinguished from hard capacity, freshness from collector cadence (server-side, never browser polling), >100% utilization preserved as overage, advisory records explicitly labeled advisory, cockpit fully functional when AEG unavailable (indicator degrades, Governor shows degraded panel, chat/briefs unaffected). Tests: node vm indicator regression test, /aeg.js in bearer-leak check, live smoke 17/17 against running dev_web + synthetic store. Suite 55/55. **PR #11 now contains backend corrections + P9d; merge decision is Bits/Salil's.**

- [x] P11: Session resumption + state reconciliation — DONE 2026-12-21 (this entry). Previous session intentionally retired after sustained operation + three successful compactions; this is resumption, not failure recovery. Reconciled against live state, all consistent: AEG repo local branch `ralf/aeg-telemetry-collector` @ 35530ba == PR #1 head (OPEN, MERGEABLE, `author:ralf`); ralf-web `origin/ralf/aeg-status-backend` @ 39c7206 == PR #11 head (OPEN, MERGEABLE, `author:ralf`; no reviews yet); AI2 OS-cron collector healthy (*/15, last run ~9 min old, zero errors, 15 rate sources, 7 windows); deployed `~/aeg/collector` code byte-identical to repo (sha256, 16 files); live 88 MB store has P9c-CORRECTIVE schema (layered outcome columns, semantics rows, 182 forecasts / 2387 outcomes); Hermes cron duplicate 9338f5d763be confirmed paused; repo suite re-verified 63/63 locally. ATQ: no AEG task queued (only pre-Dec-18 records). design-specs checkout synced to main (now carries merged PR #69 @ 09f9132).
- [x] P12: PR #69 full-diff review — DONE 2026-12-21: `research/pr69-local-executor-review.md`. PR #69 MERGED (09f9132) since the checkpoint was written; reviewed the complete diff (executor/pickup/admit/bridge/metrics/tests/README/service+timer/lane permit gate/experiment artifacts). Verdict: approved for scaffolding reuse with documented cautions (hardcoded gate port/model alias, brittle CSV parsing, single-job pickup). Key AEG opportunity identified: `local_runs` adapter over `checkpoint.json` + `gpu.csv` — the only per-task energy-attribution source in the system. Not started; needs prioritization by owner.
- [x] P13: Phase D enrichment (schema v3) — DONE 2026-12-21, branch `ralf/aeg-phase-d-enrichment`, **PR #2 open** (mergeable, `author:ralf`). Salil's brief re-sent after PR #1/#11 merged: extend normalized schema + adapters (not plumbing). Gap analysis vs merged code: most of the list already shipped (utilization/countdowns/exhaustion/reserves/context-compaction/mode badges); REAL gaps closed: (1) rates split into robust `current` (median per-interval deltas, spike-rebaselined via engine.estimate_rate, 1h window) + `historical` (24h avg), forecasts now predict from the current rate, not the 24h average; (2) attribution now covers cache_read/cache_write/reasoning/api_calls + tokens_total (69k cache rows were ingested but unattributed); (3) confidence/provenance tagging completed on rates, attribution, and context values; (4) window rate_basis/rate_source/rate_spike_detected/rate_confidence; (5) semantics.schema_version drift fixed (store said 1, snapshot said 2 → both record 3); (6) v2-compat keys preserved (units_per_second/sample_count) — ralf-web aeg_status.py passes the snapshot through, so additive-only. 73/73 tests (10 new). verify_enrichment.py: end-to-end, idempotent (run 2 = 0 new), byte-deterministic. design/snapshot-api-contract.md: binding schema v3 contract for the ralf-web backend, Salil's Hermes dashboard plugin, and Track 1's standalone Governor UI. Addresses §7 item 2's data dependency (rates/projections now robust); §7 item 2 itself remains a gated owner decision per Salil's architectural directive. **DEPLOYED to AI2 2026-12-21 14:46 EST:** DB backup (python backup API, 88.7MB) + code tar + config backup; `claude-jsonl:<synthetic>` added to `simulated_sources` (96 fixture obs now labeled simulated in freshness — rate blocks legitimately show `unknown` since fixtures are >24h old); ONE tick clean (7 windows, 15 rate sources, errors: none); v3 fields verified; 339003 obs + 11 windows preserved; quick_check ok; cron untouched. NOTE: branch also carries `3f46e85` (Claude Code's §7 docs commit, landed in this working copy concurrently mid-session) — documented in PR #2 body for reviewers.
- [x] P14: Dashboard v3 + simulated de-emphasis — DONE 2026-12-21 (commit 5221c61, folded into PR #2). The generator consumed only v2 keys; the v3 data shipped but the page rendered the v2 view. Updated `dashboard/generate.py`: rates card now shows robust CURRENT rate (spike-rebaselined) beside 24h HISTORICAL avg with spike flag + confidence; attribution adds cache_read/cache_write/tokens_total; quota windows show rate_basis/rate_source/spike/rate_confidence. Reads only v2→v3-preserved keys (older snapshots still render). Regenerated from live v3 snapshot; embedded JSON parses; columns verified. **Simulated:** Salil flagged it as "not really relevant going forward — we'll test with actual numbers from each agent." Kept in the legend/data model (still a valid epistemic mode; fixture sources exist in the live store) but the v3 update foregrounds real-data fields; no new features built around simulated. Full removal (schema-level) would need explicit sign-off.
- [x] P15: Antigravity telemetry investigation — DONE 2026-12-21: `research/antigravity-telemetry-investigation.md`. **Corrects Phase B's negative finding.** Antigravity IS a viable token source via `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl` (per-step input_tokens/cache_read_tokens/output_tokens + model + created_at; 849 token-bearing records / 90 conversations / 2026-11-09→2026-12-20; multi-model incl. claude-sonnet-5-5-medium). Gaps: NO quota windows (only incidental quota strings), no cache_write/reasoning; conversation .db files are BLOB-serialized (not practically parseable). Ingestion design documented (new `antigravity_transcript` adapter, glob+aggregate, ISO→epoch, keyed by agent to avoid double-count vs Claude Code). Adapter build pending owner sign-off. Adjacent flag: a litellm proxy exists at /home/salil/qwen4-eval/ (potential centralized source; Antigravity does not use it).

Escalation triggers unchanged: material architecture conflicts, production disruption, security changes, commercial spend.

## 5a. Session #1 case study (2026-12-19 23:58 → 2026-12-21 13:38, retired by Salil)

Recorded here because the retiring session was cut off mid-handoff by a hard interrupt before it could write this up itself (P11's one-line note was incomplete). Reconstructed from `profile/logs/agent.log` and `profile/state.db` by Claude (AI1), independently of the session's own self-report, per standing practice in this project of verifying self-reported claims against raw data.

**Measured (directly from logs/DB, not self-reported):**
- Session id `local-588a336c69dc04f241b6caef54b93acb1a2d7ae55db70703b6da1acea75ad435`; duration ~37.5 hours continuous (2026-12-19 23:58:27 → 2026-12-21 13:38:07 hard interrupt).
- 186 API calls (`in/out/total` tracked per call); 1,171 log lines for this session id.
- Peak context: **252,494 / 327,680 tokens (~77% of the hard ceiling)** at the third compaction trigger — effective compaction threshold 245,760.
- Three compaction cycles, all `commit_status: "committed"` (none aborted/truncated — the compaction-hardening fix from earlier in this project is working as designed): reclaimed 142,859 / 185,099 / 181,183 tokens, dropping 110 / 172 / 233 messages respectively.
- The literal filler phrase "I need to investigate this further. Let me check the details." appears **61 times** in this session's stored messages. Some of these fall inside Hermes's own `[PRIOR CONTEXT — for reference only]` history-rewrite blocks (compaction replaying earlier content back into context, correctly labeled as such — not a malfunction), but the phrase also recurs as live-generated output outside those blocks.
- Session ended via a hard interrupt (`Interrupt requested (hard): explicit stop requested`) during an in-progress tool call, after a `Clean EOF, no finish_reason` stream anomaly — not a graceful stop.
- The successor session (`local-d2e237a3...`) was confirmed genuinely fresh: `history=0` on its first turn, distinct session id. The rollover mechanism itself worked correctly.

**Hypotheses (not measured — flagged explicitly so they are not mistaken for findings):**
- This deployment runs Qwen4-35B-A3B at UD-IQ2_XXS (~2.24 bits/weight) with Q4_0 KV cache, at a 393,216-token context window — 6x the model's originally-tuned 65,536. Public llama.cpp perplexity data shows a real, measurable quality gap at IQ2_XXS vs higher quants (~14.1 vs ~6.7 for Q4_0 on a comparable config); this is a documented, plausible contributor to coherence degradation under long-context sustained load, but was not isolated experimentally in this session (no controlled comparison was run against the base 65,536/Q8_0 config).
- No public evidence was found that the credential-masking behavior (separately documented: generation-time rewriting of `api_key=`/`PASSWORD=` literals into bare `***`, breaking syntax) is a known/documented Qwen-specific or general-LLM training artifact. The leading alternative explanation is that quantization severity destabilizes a decision boundary between two competing output paths (complete the literal vs. redact it), producing the inconsistent sometimes-valid/sometimes-broken pattern observed — plausible but unconfirmed without a controlled test.
- Speculative decoding (MTP draft model) was checked and **ruled out** as a contributing factor — present in the base systemd unit but absent from the actual running override (`ralf-context.conf`).

**Not yet done, available if wanted:** a direct side-by-side test sending the same prompt to the inactive base config (65,536 ctx, Q8_0 KV cache) on a different port, to separate the quantization-severity hypothesis from a trained-behavior hypothesis. Flagged to Salil, not run without explicit sign-off (would need a second llama-server instance, non-disruptive to the live one).

## 6. Pending approvals / blockers

- None outstanding. Transcript extraction approved by Salil 2026-12-19 and completed.
- Flagged for awareness (not blocking): QAAO PR 59 is a DRAFT that AEG design will absorb/supersede — Salil to note when AEG design lands (Phase A §3).
- ~~PR 69 full diff review still required before AEG implementation reuses its scaffolding.~~ DONE 2026-12-21: `research/pr69-local-executor-review.md` (verdict: approved for reuse with cautions).
- Compaction-hardening commits (`bd61f08f`, `0075200b`) are committed locally but unpushed — their remote is NousResearch upstream; push/PR needs Salil's decision.
- design-specs PR #71 closed 2026-12-20 as superseded by this repo's PR #1 (comment left on #71).
- ~~Both PRs (#1, #11) await independent review (Bits/Salil). No review activity on either yet.~~ DONE 2026-12-21: AEG PR #1 and ralf-web PR #11 both MERGED (18:57 UTC) with `author:ralf` labels; P9c-CORRECTIVE findings were addressed pre-merge.

## 7. Operational requirements before scaling up (Salil, 2026-12-21; recorded by Claude on AI1)

Salil's bar for "operational" before AEG scales beyond its current agents, and where each stands:

1. **Visibility into each agent's usage windows and remaining capacity** — built. `AegStatus.windows()` / collector snapshot. Gap: no Antigravity adapter yet. **Investigated 2026-12-21 (P15): Phase B's "NOT a token source" verdict was a false negative — `transcript.jsonl` carries per-step input/cache_read/output tokens + model + created_at (849 obs). BUT no quota windows (no reset/exhaustion) and no cache_write/reasoning. Findings + ingestion design: `research/antigravity-telemetry-investigation.md`. Adapter build pending owner sign-off.**
2. **Proactive reassignment of upcoming work before an agent hits its cap** — not built. **Architectural decision (Salil, 2026-12-21): this must be a gated decision with a prompt to the owner, not automatic.** The Governor surfaces a recommendation ("agent X projected to hit cap in Y; reassign to Z?") and waits for sign-off; full automation is a possible later step, only after the recommendation has been observed to be reliable, and only as an explicit subsequent decision — never a default. Depends on item 2 of Phase D (consumption rates / projected exhaustion), which is already queued.
3. **Compact, durable handoff documents for cross-agent resumption** — not built as a formal artifact. Right now this is ad hoc prose (this file). Needs a structured, agent-agnostic handoff schema (task state, decisions made, open questions, verified-vs-claimed facts) that any qualified agent can resume from without reconstructing the conversation.
4. **Preservation of in-progress work, including uncommitted changes** — not built. SOUL.md now requires pushing every *commit* immediately (added 2026-12-21 after a near-miss: 21 commits of real work sat local-only and unreachable from any branch until recovered by accident). That does not cover uncommitted/dirty working-tree state, which still has no safety net.
5. **ATQ task continuity regardless of which agent performs the work** — largely already designed for (SOUL.md's worker selection + resume-into-saved-worktree), but unverified end-to-end; needs a real test of handing one in-progress ATQ task from one worker to another mid-task, not just an assumption that the mechanism works.
6. **Intelligent routing to qualified local models to preserve cloud subscription capacity** — not built. Needs items 1+2 (capacity data, forecasting) plus a routing policy that actually consults them at ATQ assignment time.

Sequencing implication: items 2, 4, 5, 6 are blocked on Phase D (consumption rates, projected exhaustion — already in Ralf's queue) and on a handoff-document schema (item 3) that doesn't exist yet. Item 3 is the one with no existing dependency and could be scoped independently.

---
*Update this file at every milestone. Last updated: 2026-12-21 (P15 Antigravity telemetry investigation — corrects Phase B negative finding), Ralf. §7 added 2026-12-21 by Claude (Claude Code on AI1).*