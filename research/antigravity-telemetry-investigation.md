# Antigravity telemetry investigation (2026-12-21)

**Author:** Ralf (Hermes/Qwen4-35B-A3B)
**Ask:** Salil — "investigate antigravity" as a potential real-token telemetry source
for AEG, after Phase B had recorded it as *not* a token source.

## Verdict

**Antigravity IS a viable per-agent token/usage source** — via its CLI
`transcript.jsonl` files, not the SQLite conversation stores. Phase B's negative
finding was a false negative: it inspected `conversation_summaries.db` and the
`conversations/<uuid>.db` files and concluded "protobuf, no decodable token data,"
but it never parsed the per-conversation `brain/<id>/.system_generated/logs/`
transcripts.

## Where the data lives (AI2, user `salil`)

| Surface | Path | What it holds |
|---|---|---|
| **Transcripts (PRIMARY)** | `~/.gemini/antigravity-cli/brain/<conv-id>/.system_generated/logs/transcript.jsonl` | Per-step JSON records with token usage |
| Conversation stores | `~/.gemini/antigravity-cli/conversations/*.db` (93) and `~/.gemini/antigravity/conversations/*.db` (2) | SQLite, but content serialized in BLOB columns (`steps.metadata`, `steps.step_payload`, `trajectory_metadata_blob`) — not SQL-queryable |
| CLI logs | `~/.gemini/antigravity-cli/log/cli-*.log`, `cli.log` | Go klog-format language-server logs; no per-request token counts |
| Hub server | `~/.antigravity-hub-server/bin/2.41.1-x64/language_server` | Process connects directly to `https://generativelanguage.googleapis.com` (Google Gemini API) |

## Transcript record structure (measured)

90 transcript files, **2,209 records, 849 carrying token fields**. Token-bearing
records (`type=PLANNER_RESPONSE`) have:

```
step_index, source, type, status, created_at (ISO-8601 Z),
model, input_tokens, cache_read_tokens, output_tokens,
tool_calls[], thinking, truncated_fields, media
```

- `input_tokens`, `cache_read_tokens`, `output_tokens` — present on all 849
  token-bearing records. **No `cache_write_tokens`, no `reasoning_tokens`, no
  `api_calls`.**
- `created_at` range: `2026-11-09T16:29:52Z` → `2026-12-20T04:51:24Z`.
- `source`: MODEL (2037), USER_EXPLICIT (99), SYSTEM (73).
- `status`: DONE (2111), CANCELED (46), RUNNING (31), ERROR (21).

**Multi-model routing** (important for attribution): models observed include
`gemini-4-neon-high` (398), `gemini-3.8-flash-high` (311), `gemini-4-argon-medium`
(68), **`claude-sonnet-5-5-medium` (19)**, `gemini-4-hydrogen-medium` (1). Antigravity
is not purely Gemini — it routes to Claude models too. Attribution must therefore be
keyed by **agent** (`antigravity`), with `model` as a separate tag, so it does not
double-count against a separate Claude Code source.

## What is NOT available (honest gaps)

1. **No quota windows.** No `rate_limits`-style table (no `used_percent`/`resets_at`/
   `time_to_exhaustion`). The ~93 "quota/rate/billing/credits" string hits in the
   transcripts are incidental file content (network/VLAN configs, litellm proxy source
   the agent was reading, task-payload JSON with `billingCode: null`) — not usage
   telemetry. → Antigravity can feed **rates + attribution**, but **not** window-based
   exhaustion projections.
2. **No `cache_write_tokens` / `reasoning_tokens`.** Only `cache_read`. Attribution
   will show cache_read but cache_write/reasoning as absent (not zero — unknown).
3. **Conversation `.db` files are not practically parseable.** SQLite with BLOB-serialized
   payloads; they may contain more (rate_limit strings appear in them) but decoding the
   protobuf/JSON blobs is a larger effort with no confirmed payoff over the transcripts.
4. **Timestamps are ISO strings**, not epoch — adapter must convert.
5. **Data is per-conversation** (90 files) — collector must glob + aggregate.

## Recommended ingestion path

New adapter `aegforecast/adapters/antigravity_transcript.py` (read-only):

- Glob `~/.gemini/antigravity-cli/brain/*/.system_generated/logs/transcript.jsonl`.
- Parse each line as JSON; keep records where `input_tokens` or `output_tokens` is set.
- Emit one `Observation` per token field:
  - `antigravity.tokens.input` ← `input_tokens`
  - `antigravity.tokens.cache_read` ← `cache_read_tokens`
  - `antigravity.tokens.output` ← `output_tokens`
  - tags: `model`, `conversation_id` (from the brain dir name), `status`
  - `observed_at` = epoch from `created_at` (`datetime.fromisoformat`, handles `Z` on 3.12)
- Mode: `live` (real data). No quota windows emitted → Antigravity contributes to
  rate/attribution blocks only; windows stay sourced from Codex/Hermes.

## Comparison to existing sources

| Source | Tokens | Cache | Quota windows | Notes |
|---|---|---|---|---|
| Codex (`session_index.jsonl` + logs) | in/out | cache_read | **yes** (`rate_limits`: used_percent/resets_at) | Best for quota forecasting |
| Hermes (`state.db` token_usage) | in/out | cache_read + **cache_write** + reasoning | partial (snapshots) | Richest attribution |
| **Antigravity (transcript.jsonl)** | in/out | cache_read | **no** | New; multi-model; per-step |

## Adjacent finding (not Antigravity, flagged for separate investigation)

Transcripts reference a **litellm proxy** at `/home/salil/qwen4-eval/`
(`router.py`, `proxy_server.py`, `litellm/proxy/hooks/dynamic_rate_limiter.py`, with
`priority`/`queue`/`rate_limit`/`rpm`/`tpm` per virtual key/team). If any agents route
through it, the proxy is a candidate **centralized** telemetry source (per-request
usage across all models/keys). Antigravity itself does **not** use it (it connects
directly to Google's API), so this is a separate thread — worth a follow-up only if a
central router is in the request path.

## Reproducibility

Probes used (read-only, run on AI2): `probe_antigravity.py`, `probe_antigrav_db.py`,
`probe_antigrav_transcript.py` (in
`/home/salil/hermes-ralf-webapp/profile/cache/scratch/`). No credentials were read or
exposed (the `antigravity-oauth-token` file was deliberately not touched).