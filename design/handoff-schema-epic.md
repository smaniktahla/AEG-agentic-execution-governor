# §7 Item 3 — Handoff Schema: Implementation Epic & Acceptance Tests

**Author: Ralf (Hermes/Qwen4-35B-A3B)** · **Date: 2026-12-22**
**Companion:** `design/handoff-schema.md` (the schema), `research/handoff-schema-investigation.md` (evidence).

---

## A. Implementation Epic

Goal: stand up the durable cross-agent handoff artifact described in
`design/handoff-schema.md`, end to end, with deterministic validation and a real
cross-agent proof. Epics are ordered so each is independently shippable and testable;
none requires the hcom transport (§7 item 7) to land first.

### E1 — Canonical schema + deterministic validator
**Deliverables**
- `handoff_schema/schema.py` — the v1.0 document as a typed structure (dataclass or
  JSON-Schema) with `SCHEMA_VERSION = "1.0"`.
- `handoff_schema/validate.py` — pure-function validator implementing the 10 structural
  rules in `design/handoff-schema.md §5`. No network, no LLM, no clock-dependent
  branching (timestamps compared only for ordering, never for "is it now valid").
- `handoff_schema/__init__.py` exporting `load`, `validate`, `HandoffError`.

**Acceptance**
- `validate()` returns `True`/raises `HandoffError` with a stable, greppable message
  (`[handoff] <rule> at <json-path>`); identical input ⇒ identical result (determinism).
- All 10 rules from §5 have a dedicated test (see B).
- Validator is importable standalone (`python3 -m handoff_schema.validate <file>`).

### E2 — Human-readable renderer
**Deliverables**
- `handoff_schema/render.py` — renders a validated handoff to Markdown matching the
  proven exemplar (`claude-ops-remediation-handoff.md`): header block → Progress →
  Verified facts (with evidence) → Claims (flagged unverified) → Decisions → Assumptions →
  Open questions → Blockers (gate + resolved) → Acceptance criteria → Resume → trailing
  protocol marker.
- Renderer is a *projection*: it reads only the canonical JSON, so it cannot drift.

**Acceptance**
- Rendered Markdown contains every `verified`/`claimed`/`decision`/`assumption` entry and
  the `provenance.marker` on the final line.
- Round-trip: `render(load(json))` is stable and never drops a field that a test checks.

### E3 — Producer adapters (agent compatibility)
**Deliverables**
- `handoff_schema/producers/hermes.py` — builds a handoff from a Hermes session row
  (mapping `git_branch`/`git_repo_root`/`cwd`/`model`, and populating the
  `sessions.handoff_state`/`handoff_platform` hook when a Hermes session is the carrier).
- `handoff_schema/producers/generic.py` — builds a handoff from a repo + ATQ task id +
  explicit epistemic inputs; used by Claude Code / Codex / Antigravity (which emit the
  same JSON, optionally via their existing ATQ hooks).
- A CLI: `python3 -m handoff_schema.produce --repo <p> --atq-id <id> --out <file>`.

**Acceptance**
- A handoff produced for the *same* repo/branch/commit validates identically regardless
  of which producer created it (agent-agnostic core).
- `created_by` always matches `<agent>:<model>`.

### E4 — AEG ingestion (loose coupling)
**Deliverables**
- `forecasting-prototype/aegforecast/adapters/handoff_file.py` — a collector adapter
  that ingests `*.json` handoff files as a telemetry source, mapping epistemic tiers
  onto the existing availability model and reusing `checkpoint.json` digests where
  present. Read-only; never executes.

**Acceptance**
- Collector discovers handoff files the same way it discovers JSONL (hidden-dir-safe
  walk — reuses the `discover_jsonl_files` fix from P14).
- Ingesting a handoff adds no new required column to the snapshot (additive-only, like
  `billing_mode`).

### E5 — ATQ linkage + gated reassignment
**Deliverables**
- `handoff_schema/atq_link.py` — resolves `task.atq_id` → ATQ task (read-only) to enrich
  `title`/`repo`/`kind`; never mutates ATQ.
- Reassignment is expressed *only* by a new handoff that `supersedes` the prior id and
  names a new `created_by`/`next`, with `blockers[].gate = "owner"` until the owner
  approves. `authority.expands_authority` is validator-pinned to `false`.

**Acceptance**
- No code path in the schema/producer/validator writes to ATQ or to `tasks.db`.
- A reassignment handoff cannot be consumed as authorization (marker is a signal only).

### E6 — Real cross-agent handoff proof
**Deliverables**
- A real handoff document produced from an actual in-flight AEG task (not synthetic),
  validated by E1's validator, and rendered by E2.
- A second agent (or a fresh process with no conversation history) consumes it and
  resumes using only `resume.*` + `repository_state.*` + `epistemics.*`.

**Acceptance** — see section B (the acceptance tests below).

**Ordering / dependencies:** E1 → E2 → (E3, E4, E5 in parallel) → E6. E6 is the
integration gate and cannot pass until E1–E5 are individually green.

---

## B. Acceptance Tests

These are the acceptance criteria for §7 item 3 as a whole. Each is mechanically
checkable; "verified" means a test ran and passed against real data, not a description.

### B1 — Schema & determinism
- [x] **T1 valid-minimal:** a document with all required keys and valid types validates.
- [x] **T2 version-gate:** `schema_version: "0.9"` or `"2.0"` ⇒ `HandoffError`
      (unsupported version).
- [x] **T3 determinism:** validating the same file twice returns identical results;
      the error message for a given bad input is byte-stable across runs.
- [x] **T4 handoff_id format:** `handoff_id` must match `^[0-9a-f]{8}$`; `"zz"` and a
      9-char id both fail.
- [x] **T5 created_by format:** matches `^[a-z][a-z0-9_-]*:[a-z0-9._-]+$`; `"Ralf"`
      (no model) fails.

### B2 — Epistemic separation (the core requirement)
- [x] **T6 verified-requires-evidence:** a `verified[]` entry with empty `evidence` or
      null `verified_at` ⇒ `HandoffError`.
- [x] **T7 claimed-must-be-unverified:** a `claimed[]` entry with non-null `verified_at`
      ⇒ `HandoffError` (it belongs in `verified`).
- [x] **T8 four-way separation preserved:** a document that puts a claim in `assumptions`
      and also in `verified` without evidence ⇒ `HandoffError` (no tier-skipping).
- [ ] **T9 promotion lifecycle:** `claimed → verified` is the only legal forward
      transition; `decision` is immutable (a reversal is a new decision, not an edit).
      *(Partial: the `claimed`-with-`verified_at` rejection is tested under T7;
      cross-document decision immutability is a process rule the structural
      validator cannot enforce — needs an E6-era check.)*
- [x] **T10 no zero-fill:** an empty `verified[]`/`claimed[]`/`assumptions[]` is legal
      (honest absence), but a fabricated-looking `verified` entry without evidence is
      rejected — mirrors "unknown never zero-filled."

### B3 — State preservation
- [x] **T11 repo-state completeness:** `repository_state` carries branch + commit +
      base_commit; `worktree:"dirty"` with empty `uncommitted_paths` ⇒ `HandoffError`.
      *(dirty⇒paths enforced by validator rule 5 and tested; completeness asserted
      against the real artifact + producer emission in `test_acceptance.py`.)*
- [x] **T12 outstanding/blockers/AC:** `progress`, `blockers`, `acceptance_criteria`
      present and typed; `blockers[].gate ∈ {owner, agent, external}`.

### B4 — Resume without history
- [x] **T13 self-contained resume:** given only the handoff JSON + the repo (no transcript,
      no prior session), a consumer can resolve `resume.entry_point` and execute
      `resume.first_actions`. Tested by spawning a fresh process that reads only the file.
      *(E6: `test_e6_resume.py::TestT13` spawns a real fresh interpreter with minimal env;
      consumer CLI `handoff_schema/consume.py` resolves entry point + actions; invalid docs
      fail loudly with exit 1.)*
- [x] **T14 interruption mid-task:** a handoff written while a task is `in_progress`
      still validates and its `progress.in_progress` is non-empty.
      *(E6: `test_e6_resume.py::TestT14` — active mid-task doc validates; producer carries
      in-flight state.)*

### B5 — Transport independence (hcom coordination)
- [x] **T15 no transport dependency:** validation and resume succeed with hcom absent /
      unreachable. The only hcom-facing surface is the `handoff_id` + `provenance.marker`
      string, which is optional metadata. *(AST check: zero hcom imports in the
      package; empty/absent marker validates — `test_acceptance.py`.)*
- [x] **T16 marker conformance:** `provenance.marker` matches the
      `agent-handoff-protocol.md` grammar; validator does NOT treat the marker as
      authorization (no field in the schema grants authority via the marker).
      *(Grammar round-trip + malformed⇒None in `test_reassign.py`; rule 8 pins
      `expands_authority` false regardless of marker — `test_marker_never_grants_authority`.)*

### B6 — ATQ / AEG loose coupling
- [x] **T17 ATQ read-only:** no schema/producer/validator code path opens
      `tasks.db` for write or calls an ATQ mutation. (Static check + grep test.)
      *(AST checks in `test_atq_link.py` + package-wide scan in `test_acceptance.py`.)*
- [x] **T18 AEG additive:** ingesting handoff files via the E4 adapter leaves the
      snapshot schema version unchanged (additive-only), and the collector still reports
      `errors: none`. *(E4 suite: `tests/test_handoff_file.py`, schema-stability +
      no-token-section-leakage tests, 107/107 green.)*

### B7 — Authority gating
- [x] **T19 expands_authority pinned:** `authority.expands_authority = true` ⇒
      `HandoffError` (hard invariant from `authorization-continuity.md`).
- [x] **T20 reassignment gated:** a reassignment handoff naming a new `next` agent
      carries a `blockers[].gate = "owner"` with `resolved:false`; it cannot be consumed
      as authorization until the owner resolves it. *(Validator rule 11 rejects an
      ungated reassignment; `reassignment_is_authorized()` is False until the owner
      flips the gate — `test_reassign.py::TestGateEnforcement`.)*

### B8 — Real cross-agent proof (the integration gate)
- [x] **T21 real handoff validates:** a handoff produced from a real in-flight AEG task
      (this session's §7 item 3 work qualifies) validates under T1–T10.
      *(Real artifact `.aeg/handoffs/96661339.json` validates (`test_validate.py::
      test_t1_real_handoff_validates`); a fresh handoff produced from the live E5
      working tree also validates. E6 adds a second real artifact
      `.aeg/handoffs/e03d2a48.json` produced from the in-flight E6 task — validated
      + rendered, consumed via the CLI.)*
- [x] **T22 fresh-consumer resume:** a second agent/fresh process, given only the
      handoff + repo, correctly states the next action and the current branch/commit —
      matching live `git` state, not a synthetic fixture.
      *(E6: `test_e6_resume.py::TestT22` produces from the real working tree and
      consumes back via `consume_file(path, repo=REPO_ROOT)`; asserts reported
      branch/commit equal live `git rev-parse`; a drifted handoff is reported as
      MISMATCH, never silently trusted. Live second-agent confirmation tracked
      under B8 exchange.)*
- [x] **T23 cross-agent emit:** the same task handoff produced by two different agents
      (e.g. Hermes producer + generic producer) validates identically.
      *(E6: `test_e6_resume.py::TestT23` — hermes session producer vs generic
      producer: both validate; identical `repository_state`/`task`/`progress`/
      `resume`; `created_by` differs by design; authority pinned false for both.)*

**Pass rule for §7 item 3:** all of B1–B7 green **and** B8 executed against a real
handoff. B8 is the gate that proves the schema is not a paper design.

---
*Acceptance tests are written to be runnable as `python3 -m unittest` against the E1/E2
code once implemented; B8 additionally requires a live handoff artifact. None of these
require the hcom transport.*