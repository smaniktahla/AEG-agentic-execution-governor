# AEG Snapshot API Contract (schema v3)

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Binding contract for all AEG telemetry consumers — ralf-web cockpit,
the Hermes dashboard plugin (Salil), and any standalone Governor UI.

## What this document is for

Multiple consumers read AEG telemetry: the ralf-web backend (`aeg_status.py`,
merged), the Hermes dashboard plugin Salil is building, and a standalone
Governor UI (Track 1, deployment TBD). All of them must read **the same
backend** — the collector's store and snapshot — rather than each growing
their own ingestion. This document defines the snapshot document's shape,
the canonical semantics they must read, and the stability guarantees that
make parallel consumption safe.

## Sources of truth

| Artifact | Location (AI2) | Access |
|---|---|---|
| Normalized store | `/home/salil/aeg/state/telemetry.db` | SQLite `mode=ro`, fresh connection per query, bounded `busy_timeout` |
| Snapshot document | `/home/salil/aeg/state/snapshot.json` | Plain JSON, rewritten every collector run |
| Collector cadence | OS cron `*/15` on AI2 | Freshness/staleness must be derived from this, never browser polling intervals |

The collector is observation-only: it never writes to source systems and
never calls commercial inference. Consumers inherit that posture — GET-only,
read-only, advisory output.

## Canonical semantics (READ, never hard-code)

The collector persists authoritative thresholds in `ingest_state` every
run; they are also stamped into the snapshot's `semantics` block:

| Key | Default | Meaning |
|---|---|---|
| `semantics.live_window_s` | 3600.0 | Observations newer than this are `live`; older are `historical` |
| `semantics.observe_cadence_s` | 900.0 | Expected collector interval; data older than ~2× this is suspect |
| `semantics.current_rate_window_s` | 3600.0 | Lookback for the robust `current` rate |
| `semantics.historical_rate_window_s` | 86400.0 | Lookback for the `historical` rate |
| `semantics.schema_version` | 3 | Snapshot document version (store-side; kept in sync with the document's `schema_version`) |

Consumers MUST read these (with the canonical defaults as fallback only for
pre-v3 stores). Hardcoded per-consumer windows drift and break the
live/historical boundary — this was a Bits review finding against the first
ralf-web integration.

## Mode legend (mandatory on every displayed value)

`live` | `historical` | `simulated` | `unknown`

- **unknown is never zero-filled** and never silently omitted; it renders as
  UNKNOWN.
- **simulated** covers fixture/demo corpora; the collector config's
  `simulated_sources` decides. Consumers display the badge, never infer it.
- Utilization > 100% is a real state (overage) — preserve it, never clamp.

## Snapshot document (v3)

Top level:

| Key | Shape | Notes |
|---|---|---|
| `schema_version` | int (3) | Bump only additively; v2 keys are kept (see stability) |
| `collected_at` | float | Epoch of the run |
| `semantics` | object | As above — the consumer's threshold source |
| `windows[]` | array | Latest quota window per (provider, window_id, kind) |
| `rates{}` | map source → rate block | See below |
| `reserves` | object or null | `total` + per-op breakdown (continuity guarantee) |
| `attribution{}` | map agent → model → stats | See below |
| `context` | object | `active` per-field readings + cumulative note |
| `freshness{}` | map source → freshness | last_observed_at, is_stale, mode |
| `errors` | string | Empty string = clean run |
| `health` | object | last_run_at, last_success_at, ingestion_lag_s, error_count |
| `forecast_vs_actual` | object | summary + latest verdicts + transitions |
| `hypothetical_decisions` | array | ADVISORY ONLY — never executed, must be labeled advisory |
| `ingested_this_run` | map | Diagnostics |

### `windows[]` entry

Identity + state: `window_id`, `provider`, `kind`, `billing_mode`, `mode`,
`limit`, `used`, `utilization` (null when limit unknown), `remaining`,
`reset_at`, `reset_countdown_s`, `observed_at`, `freshness_s`, `confidence`,
`provenance`.

`billing_mode` (additive, v3) is the explicit billing-model discriminator:

| Value | Billing model | How to read usage |
|---|---|---|
| `"token_metered"` | API-key accounts — continuous per-token metering, **no** quota reset window | usage accrues without a window; there is no clock reset to count down |
| `"rolling_window"` | subscription / Pro-plan accounts — a fixed 5h/7d window that **resets on a clock** | provider tracks used% against the window; absent a statusline-equivalent call, used% is only inferable, never ground truth |
| `null` | source did not declare a billing model | render UNKNOWN — never guess, never default, never infer from utilization |

Codex `rate_limits` and Claude `quotaLimits`/`rate_limit_info` windows are
`rolling_window`; an API-key-metered source would be `token_metered`. Do not
infer billing from utilization: the two models have different reset
semantics, and a rolling window's used% means something different from a
token-metered account's accumulation.

Forecast: `time_to_exhaustion_s`, `resets_before_exhaustion` (null when rate
≤ 0 or capacity unknown — never fabricated).

Rate basis (v3): `rate_basis` = `"current_robust"`, `rate_source`,
`rate_spike_detected`, `rate_confidence`. Exhaustion projections use the
robust CURRENT rate (median of per-interval deltas, spike-rebaselined via
`engine.estimate_rate`), never a 24h average that a recent burst has already
invalidated.

### `rates[source]` block

| Key | Meaning |
|---|---|
| `units_per_second` | **v2-compat**: 24h first-to-last average. Kept so v2 consumers keep working; NOT the basis for forecasts |
| `sample_count` | v2-compat: historical sample count |
| `historical` | `{units_per_second, window_s, sample_count}` — 24h average |
| `current` | `{units_per_second, window_s, sample_count, spike_detected}` — robust 1h estimate; `spike_detected` means the latest delta re-baselined the rate |
| `confidence` | Mean freshness-decayed confidence of the backing observations (0 when none) |
| `provenance` | The source string |
| `first_observed_at`, `last_observed_at`, `freshness_s`, `mode` | As usual |

### `attribution[agent][model]` entry

`tokens_in`, `tokens_out`, `cache_read`, `cache_write`, `reasoning`,
`api_calls` (24h sums), `tokens_total` (sum of token fields; excludes
api_calls), `observations`, `last_observed_at`, `freshness_s`, `mode`,
`confidence`, `provenance`. Cache fields matter: on real workloads cache
hits dominate cost.

### `context.active[field].by_source[source]`

`value`, `observed_at`, `freshness_s`, `confidence` (v3), `provenance` (v3).
Active context (instantaneous) is distinct from cumulative consumption (in
`attribution`) — never mix them.

### `forecast_vs_actual`

Layered outcome classification (Bits review): `status`
(pending/evaluated/superseded) ≠ `observed` (reset_confirmed/
exhaustion_confirmed/nothing_observed) ≠ `assessment`
(correct/incorrect/undecidable) ≠ `evidence` (sufficient/insufficient).
Undecidable is never reported as correct or incorrect. Current-state views
must use the latest verdict per forecast (the store exposes this; do not
re-aggregate raw outcome rows, which double-count re-comparisons).

## Stability guarantees

1. **Additive-only evolution.** New fields may appear; existing v2 keys keep
   their meaning (`rates[].units_per_second`, `rates[].sample_count`,
   `windows[]` v2 fields). Breaking changes require a major bump and owner
   sign-off.
2. **No silent disappearance.** A dormant window/source stays in the document
   with `mode: historical`/`unknown` — absence is never confirmation (the
   ralf-web windows() silent-drop fix, 39c7206, is the canonical cautionary
   tale).
3. **Semantics are data, not constants.** Thresholds live in `semantics`.
4. **Determinism.** For a fixed store state and `now`, the snapshot is
   byte-stable (verified; acceptance check for any engine/snapshot change).

## Version history

| Version | Introduced | Changes |
|---|---|---|
| v1 | Phase D initial | windows, rates, reserves, attribution, freshness |
| v2 | P9c corrective | semantics block; layered forecast outcomes; health; context telemetry |
| v3 | 2026-12-21 (this work) | current/historical rate split with spike flags; window rate_basis; attribution cache/reasoning/api_calls; confidence/provenance on rates, attribution, context; store-side schema_version synced |
| v3 | 2026-12-22 (billing_mode) | additive `windows[].billing_mode` (`token_metered` / `rolling_window` / null=undeclared) per owner schema requirement; schema_version unchanged at 3 (purely additive) |

## Consumer checklist (ship gate)

Before a consumer is considered done:

1. Read thresholds from `semantics` (fallback to canonical defaults only for
   pre-v3 stores).
2. Render every value with its `mode`; UNKNOWN as UNKNOWN, never 0.
3. Derive staleness from the collector cadence, not from page load.
4. Treat `hypothetical_decisions` as advisory, visually labeled.
5. Read-only store access: `mode=ro`, fresh connection per query, bounded
   `busy_timeout`; map unavailability to a structured degradation, not a
   crash.
6. Regression-test against a synthetic store whose fixtures use
   `time.time()`-relative timestamps (fixed epochs drift and silently flip
   live/historical classifications).