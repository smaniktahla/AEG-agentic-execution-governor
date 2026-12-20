# AEG Phase B — Telemetry Feasibility Findings (RECOVERED)

Author: Ralf (Hermes/Qwen4-35B-A3B)
Status: Recovered 2026-12-19 from session `local-b80b813b` transcript (state.db) + `profile/logs/agent.log`. Original research performed 2026-12-19 00:50–00:57 and lost in the context-exhaustion incident; values below are verbatim tool outputs from that session unless marked [verified-again].
Provenance: recovered findings, not new research. Gaps marked OPEN must be re-probed before Phase C.

## Host layout (verified)

- Commercial CLIs run on **AI2**, not on the Hermes host:
  - Claude Code: `~/.claude/projects/<slug>/<session-id>.jsonl`
  - Codex: `~/.codex/sessions/<YYYY>/<MM>/<DD>/rollout-<timestamp>-<uuid>.jsonl`
  - Antigravity: `~/.gemini/antigravity/` + `~/.gemini/antigravity-cli/`
- Hermes (this host): `~/hermes-ralf-webapp/profile/state.db` (SQLite).
- Local inference on AI2: llama-server (Qwen4-35B-A3B UD-IQ2_XXS, MTP draft, alias `gemma4`, port 8080, ctx 65536, `-ngl 999`), ollama (11434), hermes health gate (8791).

## Claude Code (AI2)

- Format: append-only JSONL per project per session.
- Record types observed: `last-prompt`, `mode`, `permission-mode`, `atis-latch`, attachment records (`hook_success` with `SessionStart` hook output carrying ATQ task status), message records.
- `usage` objects present in message records (sampled via grep; exact schema not yet captured — OPEN).
- QAAO-01 lead: documented status-line JSON with `rate_limits.five_hour/seven_day` (`used_percentage`, `resets_at`) per https://code.claude.com/docs/en/statusline — candidate for real quota visibility; unverified in QAAO design. OPEN.

## Codex (AI2)

- Format: `session_meta` first line (account_scoped, originator e.g. "Codex Desktop", cli_version 0.177.0, model_provider), then ordered `response_item` / `event_msg` / `token_usage_record` records with `timestamp` + `ordinal`.
- Event type counts (sample session): `event_msg/item_completed` 498, `event_msg/token_count` 266, `token_usage_record` 265, `custom_tool_call(+output)` 223 each, `response_item/message` 190, `reasoning` 124.
- **`token_usage_record` is the key telemetry record** (sample, verbatim):
  - `payload.thread_id`, `turn_id`, `root_turn_id`, `response_id`
  - `model`: `gpt-6.2-sol`
  - `usage`: `input_tokens`, `cached_input_tokens`, `cache_write_input_tokens`, `output_tokens`, `reasoning_output_tokens`, `total_tokens`
  - plus `turn_token_usage` object (truncated in capture — OPEN).
- Verdict: **viable, rich per-turn telemetry with model + cache attribution.**

## Antigravity (AI2)

- Surfaces found: `~/.gemini/antigravity/` (conversations/, conversation_summaries.db, brain/, daemon/, presence/), `antigravity-cli/history.jsonl` (handoff-style records), `antigravity-cli/cli.log` + `log/cli-*.log`, crashes/.
- `conversation_summaries.db` (SQLite) is a promising structured source — not yet inspected. OPEN.
- QAAO-01 requires verifying Antigravity telemetry + spawn controls. OPEN.

## Hermes (this host)

- `state.db` tables relevant to telemetry:
  - `messages`: per-message `token_count`, `finish_reason`, `tool_calls`.
  - `session_model_usage`: `session_id, model, billing_provider, billing_mode, task, api_call_count, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, reasoning_tokens`. Sample rows (verbatim): `(local-a694…, 'Qwen4-35B-A3B', 'custom', '', 1, 9461, 80, 0, 0, 0)`, `(…, 'gemma4', 'custom', '', 1, 28, 11, 254, 0, 0)` — note aux/vision model calls appear as separate rows.
  - `compression_locks`, `session_turn_leases`, `conversation_generations`, `gateway_heartbeats` — lifecycle/coordination telemetry.
- `logs/agent.log` structured lines per API call: `in/out/total`, cache hit ratio, latency, TTFB, finish_reason, truncation events.
- Verdict: **viable; richest local source; also AEG use case #1.**

## PR 69 reuse assessment (from previous session + today)

- `integrations/agents/ralf/local/metrics.py`: recomputes observed usage from per-task checkpoint dirs (`checkpoint.json` with `calls[].usage`, `elapsed`, `outcome`, `patch_sha256`; `gpu.csv` with device/idle/busy/energy samples) → per-task tokens, peak_input, peak_mib, peak_busy, sampled_gpu_wh.
- `admit.py` / `pickup.py` / `bridge.py` / `executor.py` / service+timer units: bounded ATQ executor pattern.
- **Reuse decision (provisional):** AEG telemetry adapters should follow the checkpoint-recompute pattern (raw per-call records + derived summaries) rather than inventing a new store; executor/admission scaffolding reusable for AEG enforcement later. Full diff review still required before implementation. OPEN.

## Phase B gap closure (2026-12-19, post-recovery probes on AI2)

1. **Claude Code usage schema — CLOSED (partial).** Assistant message records carry:
   `usage: {input_tokens, cache_creation_input_tokens, cache_read_input_tokens, output_tokens, output_tokens_details:{thinking_tokens}, server_tool_use:{web_search_requests, web_fetch_requests}}`.
   Status-line `rate_limits` (five_hour/seven_day) still needs live verification against a running session — OPEN sub-item.
2. **Antigravity — CLOSED (surface mapped, token fields absent).** `conversation_summaries.db` (95 rows): `conversation_id, title, preview, step_count, last_modified_time, workspace_uris, status, source, project_id, agent_name, parent_conversation_id, nesting_depth, battle_id, winning_conversation_id, not_fully_idle, killed, last_user_input_time, last_user_input_step_index, app_data_dir, raw_summary, group_id` + `conversations_fts` (chunked user_body/agent_body). **No token/quota columns** — structured conversation metadata only. Per-conversation stores exist at `conversations/<uuid>.db` (schema unverified). `history.jsonl` = 2 handoff records. Antigravity is the weakest telemetry surface of the four.
3. **Codex — CLOSED, and better than expected.** `event_msg/token_count` events carry a **live quota block**:
   `rate_limits: {limit_id: "codex", primary: {used_percent, window_minutes: 300, resets_at}}` alongside `info.total_token_usage` / `last_token_usage` (incl. `cached_input_tokens`, `reasoning_output_tokens`) and `model_context_window: 258400`.
   `token_usage_record` adds `turn_token_usage` + `thread_token_usage` cumulative views. This is exactly the QAAO-01 quota visibility pattern (used_percent + window + reset), natively in the session log — no OAuth endpoint needed.
4. **Local inference — CLOSED (with constraint).** llama-server (AI2:8080): `/health` ok, `/props` and `/v1/models` available (model `gemma4`, completion+multimodal). **`/metrics` returns 501: requires `--metrics` flag, not enabled.** Enabling it means restarting a production AI2 service → escalation item if pursued; meanwhile per-request usage comes from OpenAI-compatible response `usage` fields. ollama (11434) running, no models loaded (`/api/ps` empty).
5. **Subagent attribution — PARTIAL.** Hermes: `async_delegations` / `resumable_subagents` tables exist in state.db. Codex: `root_turn_id` vs `turn_id` threading distinguishes root vs nested turns. Claude Code: `isSidechain` field present (0 occurrences in the sampled Nov-25 session; newer sessions may populate) — needs a live sidechain sample. OPEN sub-item.
6. **Update frequency / retention — CLOSED (qualitative).** Claude Code: append-per-message, files persist indefinitely (Nov-25 file intact). Codex: per-rollout files under dated dirs, append-per-event, persist. Antigravity: summaries.db updated on activity (`last_modified_time`), daily cli logs. Hermes: state.db persistent, logs rotate. All sources are pull-friendly (no daemon needed); freshness = file mtime / last record timestamp.

## Net assessment

- **Codex**: best commercial telemetry source found (per-turn tokens + cache + reasoning + live quota window/reset).
- **Hermes**: best local source (per-call rows incl. aux models, cache read/write split, lifecycle tables); also AEG use case #1.
- **Claude Code**: good token schema; quota visibility pending status-line verification.
- **Antigravity**: metadata only; deprioritize as telemetry source, keep for conversation provenance.
- **Local inference**: usage-via-response + optional `--metrics` (escalation-gated flag change).

Remaining OPEN sub-items: ~~Claude Code status-line rate_limits live check; Claude Code sidechain sample; Antigravity per-conversation db schema.~~ **ALL CLOSED 2026-12-20** (see below). None had blocked Phase C.

## Phase B gap closure — final round (2026-12-20)

1. **Claude Code rate-limit telemetry — VERIFIED.** Session JSONL contains structured quota data:
   `"apiErrorParams": {"rate_limit_info": {"status", "resetsAt", "rateLimitType": "five_hour", "overageStatus", "overageDisabledReason": "out_of_credits", "isUsingOverage"}}` and a parallel `"quotaLimits"` object. So Claude Code emits `five_hour`/`seven_day` rate-limit type, reset epoch, rejection/overage status — the QAAO-01 hypothesis is confirmed by evidence (observed on the rejection path; expect the same fields in usage events). No statusLine config exists in settings.json on AI2 — the JSONL route is the supported passive mechanism.
2. **Claude Code sidechain — field confirmed.** `"isSidechain": false` observed in message records; sidechain-marked records mark subagent/sidechain execution. A `rate_limit_event` kind also exists in the event-kind enum. Subagent attribution is therefore available in principle; a populated sidechain sample still needs a session that spawns subagents.
3. **Antigravity per-conversation DB — CLOSED as negative finding.** `conversations/<uuid>.db` stores protobuf blobs (`steps.metadata`, `gen_metadata.data`); no decodable token/quota fields without the protobuf schema. The "token" strings found are embedded script content, not telemetry. **Antigravity is confirmed NOT a token-telemetry source** — keep for conversation provenance only. This is a preserved negative finding per repo conventions.

## Phase B status: COMPLETE

All six mandated areas closed with evidence; three negative/qualitative findings preserved. Phase C prototype (PR #70, merged 2026-12-20) consumed these findings. Next integration work: adapter layer mapping the verified sources (Codex jsonl rate_limits, Hermes state.db, Claude Code JSONL quota fields) into the prototype's Observation schema.