# AEG Phase A — Repository & Architecture Reconciliation

Author: Ralf (Hermes/Qwen4-35B-A3B)
Created: 2026-12-19 (recovered findings + re-verified against current main)
Status: Phase A complete
Provenance: recovered from session `local-b80b813b` (2026-12-19 00:49–00:57, lost in context-exhaustion incident); every claim re-verified against origin/main and live GitHub on 2026-12-19.

## 1. Landscape (reconciled 2026-12-19)

### No prior AEG artifacts exist
- design-specs: 63 remote branches; zero matching `aeg|governor` (only `chatgpt/aird-resilience-quota-memory`, `codex/aird-quota`, `codex/aird-local-executor`). No stashes, no local branches.
- GitHub: no AEG PR or issue in smaniktahla/design-specs or ralf-web.
- AEG is greenfield on top of AIRD assets; first durable artifacts are this recovery set.

### Upstream documents AEG must build on or reconcile with
| Document | Location | Status | AEG relevance |
|---|---|---|---|
| AIRD master plan v0.1 | `specs/ai-infrastructure-rd/master-plan.md` (PR 56, merged) | Proposed draft | Charter; maximize useful work per unit hardware/energy/time/money; prefer adopting existing implementations; Tracks A–I |
| QAAO proposal | `specs/ai-infrastructure-rd/quota-aware-agent-orchestration.md` on branch `chatgpt/aird-resilience-quota-memory` (PR 59, DRAFT) | Proposed | **Direct ancestor.** "Autonomy bounded by observable capacity." Architecture: provider adapters → sanitized observations → capacity registry/history → deterministic admission controller → ATQ-authorized execution → dashboard. Canonical provider/account/quota-pool identity; never sum percentages across sessions for one pool; no invented conversions between subscription allowance / API spend / local GPU time / concurrency |
| Minimum Viable Inference Availability | `minimum-viable-inference-availability.md`, same PR 59 branch | Proposed | Local-inference-as-utility contract; recovery manifests; lease namespaces (relevant to local delegation economics) |
| Evaluation contract v2 (AIRD-09) | `specs/ai-infrastructure-rd/evaluation-and-benchmark-contract.md` (merged) | Proposed | Backward-compatible superset of MR-1 benchmark contract v1; feeds MR-1 capability registry — reuse for AEG-09 capability profiles |
| Model router & capability registry | `experiments/local-inference/model-router/` (PR 45 merged; MR-0–MR-7) | Merged | `profiles/*.json` per model/host capability profiles; `benchmark-contract.md` v1 |
| Ralf local execution | `integrations/agents/ralf/local/` (PR 69, OPEN) + `experiments/local-inference/2026-12-18-ralf/` | Engineering evaluation | Checkpoint-recompute metrics pattern; bounded executor; **reuse-first candidate for AEG adapters/enforcement** |
| Emergent specialization | branch `chatgpt/aird-emergent-specialization` (PR 66, DRAFT) | Draft | AEG-09 precursor (empirical allocation) |
| Authorship standard | `standards/authorship.md` | **Mandatory** | Every AEG artifact: `author:ralf` label on PRs, `Author: Ralf` headers, metadata blocks |
| Portfolio | `portfolio/master-portfolio.yaml` | Active | AEG has no initiative entry yet; add when it becomes a portfolio initiative (Salil decision) |

## 2. Architectural decisions carried forward (from QAAO + master plan + brief)

1. **Telemetry is passive and inference-free.** No commercial model calls to collect data (brief §4 Phase B; QAAO "No inference required to collect or enforce telemetry").
2. **Quota-pool identity is canonical.** Overlapping windows and shared pools modeled explicitly; no cross-provider percentage arithmetic.
3. **Deterministic forecasting first** (brief AEG-03: simple statistical methods until evidence shows sophistication helps).
4. **Advisory before enforcement** (brief principle; QAAO admission controller is a separate component from execution).
5. **Standalone operation** — AEG must not require Ralf/ATQ/homelab; optional integration with AIRD/QAAO/ATQ/model-routing.
6. **Component separation** (brief §3): telemetry collection / resource registry / observation store / workload tracking / forecasting / policy / dashboard / control adapters — matches QAAO pipeline; adapters declare supported observation+control capabilities; unsupported ≠ functional.
7. **Reuse-first**: extend QAAO/MRIA/MR-1 contracts rather than duplicating; PR 69 checkpoint pattern for usage recomputation.

## 3. Conflicts / risks identified

- **QAAO is a DRAFT PR (59), not merged.** AEG will effectively supersede or absorb it; needs Salil's awareness before AEG design lands (architectural change, low risk, flagged per management-by-exception).
- **Hermes `session_model_usage` bills aux/vision calls as separate rows** (observed: `gemma4` rows alongside `Qwen4-35B-A3B`) — AEG attribution model must treat model rows as first-class, matching brief's "model, provider, harness, reasoning effort independently represented."
- **PR 69 executor is "no migration authorized"** — AEG may reuse its patterns but must not depend on it being merged.
- Context-capacity governance (brief scope item, added after the original 12-19 brief) now has first-hand evidence: the compaction-hardening branch (`fix/compression-truncation-recovery`, commits `bd61f08f`, `0075200b`, unpushed) is the implementation reference; the exhaustion incident (65K wall, compression-lock contention, truncated generations) is the failure-mode catalog.

## 4. Phase A deliverables

This document + `recovery/recovered-research-phase-b.md` + `recovery/previous-session-transcript.md` + `CHECKPOINT.md` under `work/aeg/`. Next: close the six Phase B gaps (see recovered-research-phase-b.md §Gaps), then Phase C forecasting prototype on synthetic fixtures.