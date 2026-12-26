# Durable Cross-Agent Handoff Schema — Design Proposal (§7 item 3)

**Author: Ralf (Hermes/Qwen4-35B-A3B)**
**Date: 2026-12-22**
**Status: APPROVED 2026-12-22 (Salil)** — schema v1.0, storage framework, canonical format, and promotion granularity all confirmed.
**Companion:** `research/handoff-schema-investigation.md` (the evidence base)

---

## 1. Goal

A **durable, agent-agnostic handoff artifact** that lets any qualified agent — Hermes,
Claude Code, Codex, or Antigravity — **resume, continue, or reassign** an in-flight task
**without reconstructing the original conversation history**. It is the formalized,
structured replacement for the ad-hoc prose handoffs that §7 item 3 calls out
(CHECKPOINT.md, the ops-remediation handoff, ATQ summaries).

It is **not** a new task system. ATQ remains the source of truth for task identity and
lifecycle; this schema is the *durable state envelope* that travels with a task across
agents, sessions, and interruptions.

## 2. Design principles (each maps to a brief requirement)

| # | Principle | Brief requirement it satisfies |
|---|---|---|
| P1 | **Reference, don't duplicate** — link ATQ task by id; git state by SHA | "Integration with ATQ and AEG without tightly coupling them" |
| P2 | **Epistemic separation** — every statement is `verified`/`claimed`/`decision`/`assumption` | "Explicit separation of verified facts, agent claims, decisions and assumptions" |
| P3 | **Durable-state alignment** — reuse the PR #69 `checkpoint.json` digest/vocabulary | "Reuse rather than reinvent" |
| P4 | **Self-contained resume** — a reader needs only this artifact + the repo | "Support interruption, resumption and reassignment without the original conversation history" |
| P5 | **Transport-agnostic** — a durable file/record; hcom may *carry* it, resumption never *requires* it | "Coordinate the interface [with hcom] but do not make durable handoffs dependent on the messaging transport" |
| P6 | **Authority-preserving** — handoffs convey existing authority + provenance, never expand it | `authorization-continuity.md`; "Leave autonomous reassignment gated on owner approval" |
| P7 | **Versioned + deterministically validatable** | "Versioned schema with deterministic validation" |
| P8 | **Lean & dual-readable** — compact JSON canonical, rendered to human prose | "Compact, token-efficient, machine-readable and human-readable" |

## 3. The schema (v1.0)

Canonical form is **JSON** (machine-readable, deterministic field order for hashing).
A renderer emits a **human-readable Markdown** view (see §6). Both derive from the same
document, so they can never drift.

```jsonc
{
  "schema_version": "1.0",
  "handoff_id": "a1b2c3d4",              // 8-hex, matches ATQ id convention
  "created_at": "2026-12-22T10:30:00Z",
  "created_by": "hermes:ralf",            // <agent>:<model> — reuses Observation.source convention
  "supersedes": null,                     // prior handoff_id, for lineage
  "status": "active",                     // active | superseded | closed

  "task": {                                // REFERENCE to ATQ — not a copy of its lifecycle
    "atq_id": "92e6ccc3",                  // null if no ATQ task exists yet
    "title": "…",
    "objective": "one-sentence goal",
    "repo": "smaniktahla/AEG-agentic-execution-governor",
    "kind": "ralf_engineering"             // ralf_engineering | ralf_local | ralf_operations | null
  },

  "repository_state": {                    // preserve repo/branch/commit/worktree (brief req)
    "branch": "ralf/aeg-handoff-schema",
    "commit": "aeffc36",
    "base_commit": "fcd509d",              // what the task started from (checkpoint.json "base")
    "worktree": "clean",                   // clean | dirty
    "uncommitted_paths": [],               // required if worktree == dirty
    "pr": null                             // number or URL, if one exists
  },

  "progress": {                            // outstanding tasks (brief req)
    "done": ["…"],
    "in_progress": ["…"],
    "pending": ["…"]
  },

  "epistemics": {                          // THE core separation (brief req)
    "verified": [                          // backed by evidence — the MEASURED tier
      { "claim": "…", "evidence": "research/handoff-schema-investigation.md", "verified_at": "2026-12-22T10:00:00Z" }
    ],
    "claimed": [                           // agent assertion, not yet independently verified — INFERRED tier
      { "claim": "…", "by": "hermes:ralf", "confidence": "high", "verified_at": null }
    ],
    "decisions": [                         // explicit choices, with rationale
      { "decision": "…", "by": "owner", "rationale": "…", "at": "2026-12-21T…" }
    ],
    "assumptions": [                       // unconfirmed presuppositions
      { "assumption": "…", "status": "needs_validation", "validation_path": "…" }
    ]
  },

  "open_questions": ["…"],                 // brief req: outstanding items
  "blockers": [                            // brief req: blockers
    { "reason": "…", "gate": "owner", "resolved": false }   // gate: owner | agent | external
  ],
  "acceptance_criteria": ["…"],            // brief req: acceptance criteria

  "resume": {                              // P4: self-contained pickup
    "entry_point": "read research/handoff-schema-investigation.md, then design/handoff-schema.md",
    "first_actions": ["…", "…"]
  },

  "authority": {                           // P6: authorization-continuity
    "scope": "…",                          // what the resuming agent is authorized to do
    "carried_from": "prior decision / session",
    "expands_authority": false,            // ALWAYS false — handoffs never grant new authority
    "stop_directives": ["…"]               // any explicit stop/suspension directives still in force
  },

  "provenance": {
    "author_label": "Author: Ralf (Hermes/Qwen4-35B-A3B)",
    "marker": "ENGINEERING_TEST_REQUEST request=a1b2c3d4 from=hermes next=claude"
  }
}
```

### 3.1 Epistemic field semantics (P2 — the novel part)

This is the task-level analogue of the collector's `MEASURED`/`INFERRED`/`UNKNOWN` model:

| Tier | Meaning | Required fields | Promotion rule |
|---|---|---|---|
| `verified` | Backed by evidence a third party can re-check | `claim`, `evidence`, `verified_at` | — (terminal, unless evidence is retracted) |
| `claimed` | Agent asserted it; not independently checked | `claim`, `by`, `confidence`, `verified_at=null` | `claimed → verified` when `evidence` + `verified_at` are added |
| `decision` | An explicit choice was made | `decision`, `by`, `rationale`, `at` | immutable record; a reversal is a *new* decision |
| `assumption` | A presupposition not yet confirmed | `assumption`, `status`, `validation_path` | `assumption → verified/claimed/refuted` once checked |

**Invariant:** nothing may appear in `verified` without an `evidence` string a reader can
re-run. This is the direct extension of AEG's "unknown never zero-filled" rule to task
state, and it is what makes "verified facts vs agent claims" machine-checkable.

### 3.2 Marker & authorship conformance

`provenance.marker` follows `standards/agent-handoff-protocol.md` verbatim
(`ENGINEERING_TEST_REQUEST request=<id> from=<agent> next=<agent>`), and
`provenance.author_label` follows `standards/authorship.md`. Per the protocol, **the
marker is a signal, not authorization** — the schema enforces this with
`authority.expands_authority` pinned to `false` (validator rejects `true`).

## 4. Requirement-by-requirement coverage

| Brief requirement | How the schema satisfies it |
|---|---|
| Compatible with Hermes, Claude Code, Codex, Antigravity | Neutral JSON envelope; agent identity via `<agent>:<model>` (already the `Observation.source` convention). Each agent maps it to its native store: Hermes → `sessions.handoff_state`; Claude Code/Codex/Antigravity → the JSON file + ATQ link. No agent-specific fields in the core. |
| Compact, token-efficient | Lean state only (no transcript). Progress/epistemics are bounded lists. Canonical JSON is hash-stable; the human view is generated, not stored twice. |
| Machine- AND human-readable | JSON canonical (machine) + Markdown renderer (human, modeled on `claude-ops-remediation-handoff.md`). Single source of truth ⇒ no drift. |
| Explicit verified/claimed/decision/assumption | §3.1 — four separate, typed arrays with a promotion lifecycle. |
| Preserve repo/branch/commit/worktree/tasks/blockers/AC | `repository_state` (branch/commit/base/worktree/uncommitted/PR), `progress`, `blockers`, `acceptance_criteria`. |
| Resume/reassign w/o conversation history | `resume.entry_point` + `first_actions` + complete `repository_state` + epistemics ⇒ a fresh agent needs only this file + the repo. |
| Versioned + deterministic validation | `schema_version`; validator (§5) is pure structure-check, no model inference. |
| ATQ + AEG integration w/o tight coupling | `task.atq_id` is a reference; AEG can ingest the file as a telemetry source (next to `checkpoint.json`) using the same digests. |

## 5. Deterministic validation

A validator (`handoff_schema.validate`) is a **pure function** — same input ⇒ same
output, no network, no LLM, no clock beyond optional timestamp checks. It enforces:

1. `schema_version` ∈ supported set (currently `{1.0}`).
2. Required keys present; correct types.
3. `handoff_id` matches `^[0-9a-f]{8}$`.
4. `created_by` matches `^[a-z][a-z0-9_-]*:[a-z0-9._-]+$` (the `<agent>:<model>` form).
5. `repository_state` is complete and self-consistent: `branch`/`commit` are
   non-empty, `base_commit` is null or non-empty, `worktree` ∈ `{clean, dirty}`,
   and `worktree == "dirty"` ⇒ `uncommitted_paths` non-empty (and `clean` ⇒ empty).
6. Every `verified[]` entry has a non-empty `claim`, `evidence`, and `verified_at`.
7. Every `claimed[]` entry has a non-empty `claim`/`by`, a `confidence` ∈
   `{low, medium, high}`, and `verified_at == null` (else it belongs in `verified`).
8. `authority.expands_authority == false` (hard invariant).
9. `blockers[].gate` ∈ `{owner, agent, external}`; each blocker has a non-empty
   `reason` and a JSON-boolean `resolved` (never a truthy non-bool such as `"false"`).
10. No duplicate `handoff_id` within a handoff set (when validating a directory).
11. **Reassignment gate:** if the protocol marker is present and grammatical, and
    its `next` differs from `from`, the document must carry a `gate: "owner"`
    blocker. The marker is a *signal*, never authorization; the validator only
    checks the gate *exists* — resolution is the consumer's authorization check
    (`reassign.reassignment_is_authorized`, which requires *every* owner gate to be
    `resolved: true`). A non-empty marker that fails the grammar is rejected, so a
    malformed marker can never silently bypass this rule.

Validation is **structural only** — it never tries to judge whether a claim is true.
That judgment stays human/owner, consistent with "authorship is never authorization."

## 6. Human-readable rendering

The renderer produces Markdown matching the proven exemplar
(`claude-ops-remediation-handoff.md`): header block (Author / Requested-by / Created /
Scope), then **Progress**, **Verified facts** (with evidence), **Claims** (flagged
unverified), **Decisions**, **Assumptions**, **Open questions**, **Blockers** (gate +
resolved), **Acceptance criteria**, **Resume instructions**, and the trailing protocol
marker. This keeps the human view consistent with what other agents already read.

## 7. Integration & coordination

- **ATQ (loose coupling):** the handoff links `task.atq_id`; ATQ keeps owning
  `status`/`depends_on`/`assigned_to`. Reassignment is expressed by *creating a new
  handoff* that `supersedes` the old one and names a new `created_by`/`next` — it does
  **not** mutate ATQ. Autonomous reassignment stays **gated on owner approval** (the
  `gate: owner` blocker + `expands_authority:false`), per the brief and
  `authorization-continuity.md`.
- **AEG (loose coupling):** the collector can gain a `handoffs` adapter that ingests
  these files as a telemetry source (tokens/energy already come from `checkpoint.json`);
  the epistemic tiers map onto the existing availability model. No schema change to AEG
  is required to *produce* handoffs.
- **hcom (§7 item 7):** the handoff exposes a stable `handoff_id` + `marker` that a
  messaging transport (hcom, now being investigated by Aggie/Codex) *may* carry for
  notification. Resumption reads the **durable artifact**, never the transport. The two
  efforts intersect only at the `handoff_id`/`marker` interface — deliberately minimal
  so neither blocks the other.

## 8. Design decisions — RESOLVED (approved by Salil, 2026-12-22)

1. **Storage location — APPROVED:** repo-local `.aeg/handoffs/<id>.json`, versioning with
   the code, plus an ATQ link (`task.atq_id`) for discovery. No dedicated external store.
2. **Canonical format — APPROVED:** JSON (deterministic, hash-stable). The Markdown human
   view is a generated projection of the same document, never stored separately.
3. **Promotion audit — APPROVED:** `verified_at` + `evidence` are sufficient; no separate
   `promotion_log`. A `claimed → verified` promotion is recorded by adding `evidence` and
   setting `verified_at` on the entry itself.

*All three were proposed with recommendations and confirmed by Salil on 2026-12-22. The
schema is no longer a draft; epics E1–E6 are unblocked to implement.*

---
*This proposal reuses the surfaces catalogued in `research/handoff-schema-investigation.md`
and conforms to `standards/agent-handoff-protocol.md`, `standards/authorization-continuity.md`,
and `standards/authorship.md`. It intentionally leaves autonomous reassignment gated on
owner approval and does not depend on the hcom messaging transport.*