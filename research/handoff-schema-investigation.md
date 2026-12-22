# §7 Item 3 — Durable Cross-Agent Handoff Schema: Investigation Findings

**Author: Ralf (Hermes/Qwen4-35B-A3B)**
**Date: 2026-12-22**
**Purpose:** Prerequisite investigation before designing the durable, agent-agnostic
handoff schema (§7 item 3). Requirement: *investigate existing implementations,
specifications and established patterns for cross-agent task continuity; reuse rather
than reinvent wherever practical.* This doc records what already exists, with evidence,
so the design reuses it instead of duplicating it.

---

## 1. What already exists (the reuse surface)

### 1.1 ATQ — task identity & lifecycle (authoritative for tasks)
- **Task record** (from `ralf_atq list` + `~/atq/atq_dispatcher.py`): every task has
  `id` (8-hex), `status` (`pending`/`queued`/`active`/`escalated`/`done`/`failed`),
  `kind` (`ralf_engineering`/`ralf_local`/`ralf_operations`), `title`, `repo`
  (`owner/name`), `not_before`, `priority`, `assigned_to`, `approval_gated`, and a
  `context` object carrying `depends_on` (list of task ids), `repo`, `base` (branch to
  build on).
- **Dispatcher contract** (`atq_dispatcher.py`): runs ONE approved task per agent,
  headless, in an isolated workspace; worktree on branch `atq/<task-id>`; the agent
  reports `{"status": "done"|"escalated"|"failed", "summary": ..., "needs": ...}`; the
  dispatcher (not the agent) pushes branches and opens PRs for allowlisted repos.
- **Pickup manifests**: `~/.hermes/profiles/ralf/local-runs/<task-id>.job` carry
  `repo`, `base` (commit SHA), `prompt`, `outputs[]`, `search[]`, `read[]`. Admission
  requires the manifest `instructions` to byte-match the ATQ task (privilege-escalation
  guard, PR #69 review finding #5).
- **Verdict:** ATQ already owns task identity, dependencies, assignment, and result
  reporting. **The handoff schema must REFERENCE an ATQ task by id, never duplicate or
  re-own the task lifecycle.**

### 1.2 PR #69 `checkpoint.json` — the proven durable-state shape
Real artifact at `~/.hermes/profiles/ralf/local-runs/<task>/checkpoint.json`
(inspected `92e6ccc3`). Top-level keys:
`author`, `host`, `model`, `task`, `base`, `calls[]` (each: `usage{completion/prompt/
total/cached_tokens}`, `seconds`, `fingerprint`, `finish`), `commercial_calls`,
`steps[]`, `started`, `archive_sha256`, `elapsed`, `tree`, `patch_sha256`, `problems[]`,
`outcome`, `artifacts`.
- Write-per-step, atomic tmp+replace, digests for archive/tree/patch, explicit
  `problems[]`, terminal `outcome`.
- **Verdict:** this is the established durable/resumable-state pattern in this
  infrastructure. The handoff schema should **align its state/digest vocabulary with
  it** (base/tree/patch digests, problems, outcome) so AEG telemetry can ingest both.

### 1.3 Hermes `state.db` — session-level continuity primitives (reuse, not rebuild)
Schema inspected directly. Relevant existing columns/tables:
- **`sessions`** already carries **`handoff_state`, `handoff_platform`, `handoff_error`**
  (all NULL in current rows — defined but unused) plus `git_branch`, `git_repo_root`,
  `cwd`, `parent_session_id`, `end_reason`, `model`, and full token accounting
  (input/output/cache_read/cache_write/reasoning).
- **`session_admissions`** (51 rows): `intent ∈ {queue, steer, redirect}`, `lineage_json`
  (list of session ids), `payload_json`, `status ∈ {queued,started,unknown,terminal}`,
  `outcome`, `transcript_mark`. This is the live admission/steering channel.
- **`async_delegations`**, **`resumable_subagents`**, **`delivery_obligations`**,
  **`worker_executions`/`worker_receipts`**: delegation state, resumable subagent state
  (`record_json`, `stop_cause`, `expires_at`), delivery-with-retry, and execution
  receipts (`payload_digest`, `result_json`). All schema-present (mostly empty).
- **Verdict:** Hermes already models handoff *at the session layer*. The handoff schema
  should **map onto / populate `sessions.handoff_state`** where a Hermes session is the
  carrier, and reuse `session_admissions` lineage semantics for reassignment.

### 1.4 design-specs standards — the established handoff conventions (build on, don't fork)
- **`standards/agent-handoff-protocol.md`** (ChatGPT, 2026-12-01): actionable handoffs
  start with an explicit author label and end with a machine-readable marker on the final
  line — `ENGINEERING_TEST_REQUEST request=<unique-id> from=<agent> next=<agent>` (or
  `REVIEW_COMPLETE request=<id> revision=<sha> from=<agent> next=<agent>`). "A marker is
  a signal, not authorization." Consolidate pending instructions into one request;
  require acknowledgment + evidence. *GitHub posting success does not prove execution.*
- **`standards/authorization-continuity.md`** (ChatGPT, 2026-12-01, operator directive):
  authorization flows through delegated work within original scope; **a blocker pauses,
  never revokes**; "Agent handoffs convey existing authority and provenance, not
  independent authority to expand it"; preserve dedup + stop directives; don't bypass
  denials.
- **`standards/authorship.md`**: every agent labels itself; "Authorship is never
  authorization"; delegation must carry the rule.
- **Real exemplar — `infra/public-deployment/claude-ops-remediation-handoff.md`**
  (Antigravity): a *working* cross-agent handoff doc. Structure to emulate: header
  (Author / Requested-by / Created / Last revised by / Scope / Safety posture) →
  deduplication summary (live ATQ audit) → defect→ATQ-task mapping table with a
  **verification command per row** → approval-gated vs autonomous split → cross-referenced
  existing tasks. This is the human-readable shape a handoff doc should take.
- **Verdict:** the schema's marker/authorship/authorization semantics must **conform to
  these three standards**, and its human rendering should follow the remediation-handoff
  exemplar.

### 1.5 Antigravity — a real (display-oriented) handoff artifact
`~/.gemini/antigravity-cli/history.jsonl` contains records like
`{"display": "Handoff: Nina -> HA Dashboard Manager ...\n1. Problem & Root Cause Summary\n..."}`
— i.e. Antigravity already emits handoff-style prose blocks. Only 2 lines exist (one
real handoff, one `/help`), so it's thin, but it confirms the *pattern* is native to
Antigravity too. Its conversation `.db` is BLOB-serialized (not queryable), so
`transcript.jsonl` remains the parseable source (per P15).

### 1.6 Claude Code — ATQ hooks already exist
`~/.claude/hooks/atq-session-start.py`, `atq_post.py`, `atq-stop-delegate.py` (+ `.bak`s)
show Claude Code is already wired into ATQ at session start/stop/delegation. Claude Code
session JSONL (`~/.claude/projects/<slug>/*.jsonl`) carries usage + `quotaLimits`/
`rate_limit_info` (P2/P13). So a Claude Code handoff can be produced from session state
without a new transport.

### 1.7 AEG's own epistemic model (must carry through)
The collector/snapshot already enforce: `MEASURED`/`INFERRED`/`UNKNOWN` availability +
confidence + provenance + freshness; "unknown never zero-filled"; `Observation.source`
stays `<agent>:<model>`; advisory records are labeled and never execute. The handoff
schema's verified/claimed/decision/assumption split is the **task-level analogue** of
this MEASURED/INFERRED/UNKNOWN model.

---

## 2. Gap analysis — what does NOT exist yet
1. **No structured, versioned, machine-readable handoff artifact.** Today continuity is
   ad hoc prose (CHECKPOINT.md, the remediation-handoff doc, ATQ summaries). §7 item 3
   is explicit that this needs formalizing.
2. **No verified-vs-claimed-vs-decision-vs-assumption separation** in any existing
   artifact. `checkpoint.json` records facts but doesn't label epistemic status; the
   prose handoffs don't either. This is the schema's core novel contribution.
3. **No deterministic validator** for handoff docs.
4. **No cross-agent resume contract** that works without conversation history — the
   pieces exist (ATQ, checkpoint.json, sessions.handoff_*) but are not unified into one
   agent-agnostic envelope.
5. **`sessions.handoff_state` is defined but unused** — a ready hook, not yet populated.

## 3. Reuse decisions (carry into the design)
| Concern | Reuse | Do NOT reinvent |
|---|---|---|
| Task identity / deps / assignment | ATQ task record (reference by `id`) | A new task store |
| Durable per-step state + digests | PR #69 `checkpoint.json` shape | A new state file format |
| Session-level handoff fields | `sessions.handoff_state/platform/error`, `git_*` | New session columns |
| Reassignment / steering | `session_admissions` (queue/steer/redirect) + lineage | A new routing table |
| Handoff markers / authorship | `agent-handoff-protocol.md` + `authorship.md` | New marker syntax |
| Authority model | `authorization-continuity.md` | Expanding authority in handoffs |
| Human-readable shape | `claude-ops-remediation-handoff.md` exemplar | Freeform prose |
| Epistemic tagging | AEG MEASURED/INFERRED/UNKNOWN model | A new confidence scheme |
| Agent identity | `<agent>:<model>` source convention | Per-agent id formats |

## 4. Coordination note (§7 item 7 / hcom)
Aggie and Codex are investigating **hcom** separately for the *live messaging channel*
(§7 item 7). Per the brief: **coordinate the interface but do not make durable handoffs
depend on the messaging transport.** Design consequence: the handoff is a **durable
artifact** (file/record + optional ATQ/session linkage) that is *transport-agnostic*;
hcom (or any future channel) may *deliver/notify* about a handoff, but resumption must
work from the artifact alone. The schema therefore exposes a stable `handoff_id` +
`marker` that a transport can carry, while remaining fully functional without one.

---
*Evidence: all findings above were read directly from live state this session (state.db
schemas, atq_dispatcher.py, a real .job + checkpoint.json, Antigravity history.jsonl,
design-specs standards + exemplar). No synthetic data.*