# AEG Phase C — Deterministic Forecasting Prototype

- **Author:** Ralf (Hermes/Qwen4-35B-A3B)
- **Requested by:** Salil Maniktahla
- **Created:** 2026-12-19
- **Status:** Prototype (Phase C of the AEG initial engineering assignment); synthetic data only; not a product commitment
- **Parent:** [AEG brief](../../README.md) history entry 2026-12-19; [AIRD master plan](../../../specs/ai-infrastructure-rd/master-plan.md); QAAO proposal (PR #59, draft); [Phase A reconciliation](../../../../work-aeg/design/phase-a-reconciliation.md) (worktree-local)
- **License:** MIT

## What this is

A small, isolated, **deterministic** resource-forecasting library for the
Agentic Execution Governor (AEG): it answers "when will my quota windows run
out, what can this task safely claim, and what should I do about it" using
simple statistical methods only — no inference, no network, no randomness,
stdlib-only Python.

## Owner-directed modelling rules (2026-12-19)

1. **Availability is epistemic, not numeric.** Every resource attribute
   carries `Availability` (MEASURED / INFERRED / UNKNOWN), a confidence in
   [0,1] that decays with freshness, and a provenance timestamp. UNKNOWN is
   never treated as zero. Stale or contradictory telemetry degrades to
   INFERRED (contradictions halve trust); beyond the staleness horizon it
   becomes UNKNOWN.
2. **Protected reserves are continuity guarantees.** The reserve is sized to
   cover checkpoint + recovery + communicate + handoff operations. It shields
   capacity from *new task work* only — continuity operations may always run,
   and when they do they consume the reserve (the forecast re-plans around
   the draw). Reserves are not merely a task throttle.
3. **Spikes re-baseline, not average.** Context-expansion bursts are detected
   (latest interval > 2.5× baseline median) and the forecast uses the new
   regime's rate instead of averaging the burst into the old one.
4. **Shared pools are never summed.** Pool capacity = min remaining across
   member windows; concurrent claims aggregate per provider and must fit
   allocatable = remaining − reserve.

## Layout

```
aegforecast/
  types.py     # Observation, QuotaWindow, TaskAllocation, ContinuityOp, Availability
  engine.py    # classification, rate estimation, exhaustion, reserves, advisory ladder
  adapters/    # read-only telemetry adapters (capability-declared)
    base.py         # AdapterCapabilities / AdapterResult / protocol
    codex_jsonl.py  # ~/.codex/sessions rollout files (live rate_limits)
    claude_jsonl.py # ~/.claude/projects session files (usage + quota type/reset)
    hermes_state.py # state.db session_model_usage + message token_counts
fixtures/
  telemetry.json  # SYNTHETIC inputs (no real account data)
tests/
  test_forecast.py   # 23 tests; engine + six owner-mandated scenarios
  test_adapters.py   # 13 tests; capability gating, unknown-not-zero, determinism
run_example.py   # reproducible end-to-end demo
```

## Adapter layer (2026-12-20)

Read-only adapters map verified Phase B sources into the Observation
schema. Contract per the brief: every adapter declares its observation and
control capabilities; all current adapters are read-only (`control_actions`
empty, `supports("control:*")` is False); missing data yields None/UNKNOWN —
never zero-fill; no credential extraction, no commercial API calls.

Real-data validation (2026-12-20, read-only): Codex adapter parsed 6,708
observations + 960 percent-scaled quota windows from AI2 rollouts; Claude
adapter parsed 241,858 observations + 8 UNKNOWN-capacity quota windows
(usage genuinely absent from those records — represented honestly); Hermes
adapter read 147 observations from the live local state.db.

Known adapter gaps (honest list): Claude Code quota records carry reset/type
but not used percentage (statusline not configured on AI2); Codex windows
are percent-scaled and must not share pools with absolute-unit windows;
local inference has no quota windows (observations only); subagent
attribution available in principle (isSidechain) but unexercised.

## Run

```bash
python3 -m unittest discover -s tests -v   # 23/23 expected
python3 run_example.py                     # deterministic demo (md5-stable output)
```

## Advisory ladder (AEG-06, graduated)

continue → alert projected exhaustion → reduce concurrency → downgrade model
→ delegate local → defer task → migrate provider → checkpoint and resume.
Severity-ordered, deterministic; migration is recommended only when an
alternative provider's capacity exceeds the continuity reserve.

## Known limitations (honest list)

- Rates use per-interval deltas with a median baseline; no seasonality or
  time-of-day modelling yet (deliberately simple per AEG-03).
- `advise()` takes provider-level rates; per-task attribution refinement is
  Phase D+ work.
- No persistence: the prototype is stateless per invocation; the observation
  store design (QAAO capacity registry) is the next integration point.
- All fixture numbers are synthetic. Do not use them as capability profiles
  or consumption coefficients (AEG-05 prohibition honored).

## Relation to existing work

- Reuses the **checkpoint-recompute** pattern from PR #69
  (`integrations/agents/ralf/local/metrics.py`): raw per-call records in,
  derived summaries out — but implemented standalone per the brief's
  "standalone operation" principle.
- Absorbs and operationalizes the QAAO proposal (PR #59): provider adapters →
  observations → capacity registry → admission decisions; this prototype
  implements the forecasting and admission-arithmetic core only.
- Feeds AEG-09 (empirical capability profiles): the observation schema
  (`source`, `confidence`, `observed_at`, `field`, `unit`) is designed to
  accept measured outcomes from future experiment records.