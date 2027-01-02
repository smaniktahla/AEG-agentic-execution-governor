# AEG — Agentic Execution Governor

Resource-aware forecasting and advisory controls for agentic coding workloads:
quota/capacity visibility across providers and local inference, deterministic
forecasting of exhaustion/completion, and a graduated advisory ladder
(alert → reduce concurrency → downgrade model → delegate local → defer →
migrate → checkpoint-and-resume) — advisory-first, no enforcement without
explicit support, no commercial inference spent on telemetry collection.

This repo is the implementation home for AEG. Design lineage and the broader
AIRD/QAAO program live in [`smaniktahla/design-specs`](https://github.com/smaniktahla/design-specs)
(see `specs/ai-infrastructure-rd/` and merged PR #70 for the forecasting
prototype this repo starts from).

## Layout

- `CHECKPOINT.md` — durable project state (status, recovery history, open
  items). Read this first.
- `research/` — Phase A (repository/architecture reconciliation) and Phase B
  (telemetry feasibility across Claude Code, Codex, Antigravity, Hermes, and
  local inference) findings.
- `forecasting-prototype/` — Phase C: a deterministic, stdlib-only forecasting
  engine validated against synthetic fixtures (23 tests, byte-deterministic
  example output). See its own README for details.
- `awm/` — Agentic Workspace Manager (design-specs PR #83): AWM-0 read-only
  fleet workspace audit. See its own README for usage and limitations.

## Status

Active development. Primary engineering ownership held by Ralf (Hermes
agent, local Qwen4-35B-A3B), with Claude Code and Antigravity available for
review. See `CHECKPOINT.md` for the current phase and what is still open.
