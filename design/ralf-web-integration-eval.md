# AEG × Ralf-Web Integration Evaluation

Author: Ralf (Hermes/Qwen4-35B-A3B)
Date: 2026-12-21
Status: EVALUATION — implementation pending review
Scope: read-only integration of the AEG telemetry dashboard and a persistent
per-session context utilization indicator into the ralf-web cockpit.

## 1. What ralf-web is (verified against the repo, 2026-12-21)

- Pure-stdlib WSGI app (`dev_web.py`): session-cookie auth (`PasswordSessions`,
  8h TTL, scrypt verifier for LAN mode), SQLite conversation store, SSE relay to
  a loopback dev_chat worker on 8643, static files via a fixed `STATIC_FILES` map.
- Strict security posture: `Content-Security-Policy: default-src 'self';
  frame-ancestors 'none'`, `no-store`, `nosniff`, origin checks on POST,
  per-conversation ownership checks, message dedup by browser message ID.
- **Established extension pattern**: subsystems are injected as callables into
  `web_app(...)` (see `briefs=briefs` + `brief_route`). A new subsystem follows
  the same shape: a module exposing a `*_route(subsystem, principal, method,
  path, environ)` handler, wired in `main()` behind a flag. No architectural
  friction — this is exactly how Briefs was added.
- Views are toggled via the header `#views` div (Chat / Briefs / Sign out) with
  `hidden` main sections; a new "Governor" view follows the same DOM pattern.

## 2. Data source options

| Option | Mechanism | Verdict |
|---|---|---|
| A. Direct read-only SQLite | ralf-web opens the collector's `telemetry.db` (same host: AI2) with `mode=ro` | **RECOMMENDED** — single source of truth, zero network, zero new auth surface, read-only guarantee enforced at the SQLite layer |
| B. HTTP proxy to collector | Collector would need to become a service | REJECTED — collector is a cron script; adding a daemon expands the attack/operational surface for no benefit |
| C. Re-implement collection in ralf-web | Duplicate scanner logic | REJECTED — violates single-source-of-truth and doubles the correctness surface |

Option A constraints: the collector must run on the same host as the browser
server (true today on AI2; the local Hermes host runs its own copy). If the
browser server ever moves off-host, A degrades to a read-only file share or
B — noted as an operational constraint, not a blocker.

## 3. Proposed integration surface

### Backend (new module `aeg_status.py`, injected like `briefs`)

```
GET /api/aeg/snapshot   → collector health, window summary (live/historical/
                          simulated/unknown counts), reserves, forecast-vs-actual
                          summary. Reads telemetry.db read-only; falls back to
                          snapshot.json mtime for freshness.
GET /api/aeg/sessions   → per-session context telemetry: active inference
                          context (current_estimated_tokens / effective_threshold
                          / utilization), latest compaction event, cumulative
                          session tokens, mode + observed_at per field.
```

Both routes: session-authenticated (existing `verify_session`), principal-scoped
(no cross-principal data exists — telemetry is host-wide, so any authenticated
owner sees the same read-only view), JSON only, `no-store`.

### Frontend

1. **Persistent context indicator** (the user-facing ask): a small element in
   the header, next to the view buttons, showing the utilization of the most
   recently active observed session, e.g. `ctx 62% · 247.7k/327.7k · 3m ago`,
   color-ramped by threshold ratio, with `UNKNOWN` rendered explicitly when no
   observation is fresh. Polls `/api/aeg/sessions` every 30s (matches the
   collector's 15-min cadence generously; a 30s poll is cheap on loopback).
2. **"Governor" view**: a compact re-render of the dashboard from the same JSON
   (windows, rates, projections, decisions, forecast-vs-actual). Deliberately
   NOT an iframe of `dashboard.html` — the app CSP (`default-src 'self';
   frame-ancestors 'none'`) forbids framing, and re-rendering keeps one
   styling system and honors the existing CSP without exceptions.

### Honesty rules carried over verbatim from the collector

- Unknown capacity → `UNKNOWN`, never 0.
- Stale observations labeled historical with age; simulated sources labeled.
- `no_evidence` ≠ confirmation; `missed` flagged, never dropped.
- All timestamps UTC with `observed_at` distinct from ingest time.

## 4. Security & privacy analysis

- **No new write paths**: both endpoints are GET-only; the SQLite connection is
  opened `mode=ro` (write attempts fail at the driver, not by convention).
- **No new secrets**: no bearer, no chat key, no password material touched.
- **No new network listeners**: same WSGI server, same auth.
- **Data classification**: the telemetry contains provider names, token counts,
  window IDs and session IDs — no raw prompts, no credentials, no message
  content. The agent.log scanner extracts only numeric/structural fields
  (verified: no message text is persisted). This is why the collector already
  passed review for the same data class.
- **Residual risk**: the browser server runs as the owner user; read-only DB
  access is within that trust boundary. If multi-principal access is ever added,
  the indicator must be scoped per-principal at that time (today: single owner).

## 5. The "individual sessions" question (open decision for Salil)

The collector observes **Hermes agent sessions** (agent.log / state.db). ralf-web
conversations are a different object (dev-chat turns). Two readings of "persistent
context utilization indicator for individual sessions":

- **(a) Indicator over observed Ralf/agent sessions** (recommended): the header
  shows live context health of the agent sessions AEG observes — this is the
  operational signal the product exists for, and it is what the collector
  already produces per-session.
- **(b) Indicator over ralf-web conversations**: would require adding context
  accounting to the dev-chat relay (per-turn token budgets against the worker's
  context) — a new measurement surface, not a reuse of existing telemetry.

Recommendation: build (a) first (pure reuse, ships this cycle), design (b) as a
later AEG feature (context capacity governance applied to the web relay itself).

## 6. Phased plan

1. **P9b-1 (this cycle, needs review)**: `aeg_status.py` + routes + tests
   (synthetic read-only DB fixtures, following `test_dev_web.py` patterns);
   PR to smaniktahla/ralf-web with independent review (Claude/Aggie).
2. **P9b-2**: header indicator + Governor view in `dev_web_static/`; CSP-safe
   re-render; `aeg.js` module.
3. **P9b-3** (optional, later): per-conversation context accounting (option b)
   as an AEG feature, not a ralf-web patch.

## 7. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Collector DB grows unbounded | Collector already prunes observations older than the 24h rate window; add a retention note to the schema doc |
| Browser server off-host someday | Option A → read-only file share or B; documented in §2 |
| Indicator flicker on stale data | Age-aware rendering (age > 2× poll interval → "stale" styling, data still shown with age) |
| ralf-web repo ownership/review flow | PR-based with independent review; no direct push |

## 8. Decision request

None blocking. Implementation (P9b-1) proceeds autonomously under standing
authorization; the (a)/(b) session question in §5 is the only item flagged for
Salil's preference — default is (a).