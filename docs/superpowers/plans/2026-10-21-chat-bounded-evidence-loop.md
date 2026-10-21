# Chat Bounded Evidence-Gap Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add bounded, recoverable targeted evidence retrieval only when a structured verifier identifies a material, authorized gap.

**Architecture:** Define a strict Gap contract and verifier output; extend ResearchExecutor with a bounded iterative state machine that schedules only approved gap-resolution steps; reuse frozen Scope/ToolPolicy/SourceRuntime and persisted evidence; stop on no gain, duplicate request, user cancellation or any shared run budget limit.

**Tech Stack:** Python 3 dataclasses/state machine, existing SourceRuntime, ResearchExecutor/ResearchRun persistence, offline pytest/SSE harness.

**Spec:** `docs/superpowers/specs/2026-10-21-chat-bounded-evidence-loop.md`; shared architecture: `docs/superpowers/chat-loop-design-overview.md`.

## Global Constraints

- Existing source policy, frozen Scope, ToolPolicy, per-run physical call budgets, timeouts and overall deadlines are authoritative; loop cannot raise them.
- No unbounded model reflection, no new provider, no automatic authorization expansion.
- A loop iteration persists gap ID, requested source kind, expected evidence, result IDs, call count, elapsed time and stop reason; never persist raw model reasoning or raw tool arguments.
- Duplicate or no-gain iterations stop; completed source side effects are never replayed during resume.
- Partial evidence remains available but cannot be mislabeled a completed research result.

---

### Task 1: Define strict Gap and iteration records

**Files:**
- Modify: `webapp/research_models.py`
- Test: `tests/unit/test_research_models.py`

**Interfaces:**
- `ResearchGap`: `id`, `claim_ids`, `reason_code`, `required`, `allowed_source_kinds`, `acceptance`, `status`.
- `ResearchIteration`: `number`, `gap_id`, `step_id`, `new_fact_ids`, `new_artifact_ids`, `calls_used`, `elapsed_seconds`, `decision`, `stop_reason`.
- Add optional versioned `gaps` and `iterations` to ResearchRun; historical run loads with empty tuples.

- [x] **Step 1: Write failing tests** for schema validation, unique IDs, non-negative counters, status enum, historical JSON compatibility and rejection of private/raw argument fields.
- [x] **Step 2: Run `python3 -m pytest -q tests/unit/test_research_models.py`** and confirm failures (pre-implementation collection failed because `ResearchGap` was not yet defined).
- [x] **Step 3: Implement** immutable records and strict serialization under schema version 1.
- [x] **Step 4: Re-run model tests** and confirm old fixtures remain readable (`17 passed`).

### Task 2: Emit deterministic evidence gaps from verification

**Files:**
- Create: `webapp/research_gaps.py`
- Modify: `webapp/chat_verifier.py` only if a structured verification result can be added compatibly
- Test: `tests/unit/test_research_gaps.py`
- Test: `tests/unit/test_chat_verifier.py`

**Interfaces:**
- `identify_research_gaps(run: ResearchRun, verification: VerificationReport) -> tuple[ResearchGap, ...]` derives gaps only from explicit unsupported/missing evidence codes and unsatisfied step acceptance.
- Each gap maps to an allowlisted source kind and frozen request scope; unknown verification errors produce no auto-retrieval gap.

- [x] **Step 1: Write tests** for missing required period evidence, unsupported fact claim, conflict, unknown verifier code and already-supported claim.
- [x] **Step 2: Run targeted tests** and confirm gap classification failures (pre-implementation collection failed because `webapp.research_gaps` did not exist).
- [x] **Step 3: Implement** deterministic mapping from stable verification/error codes; do not use a free-form model summary as authority.
- [x] **Step 4: Test** that gap source kinds derive only from source families in the persisted validated plan and gaps never alter Scope (`tests/unit/test_research_gaps.py` and `test_research_models.py`: 23 passed).

### Task 3: Implement bounded loop executor and no-gain stop

**Files:**
- Modify: `webapp/research_executor.py`
- Modify: `webapp/research_agent.py`
- Test: `tests/unit/test_research_executor.py`
- Test: `tests/unit/test_research_agent.py`

**Interfaces:**
- Add `ResearchLoopBudget(max_iterations, max_source_calls, max_elapsed_seconds)`; derive limits from the stricter active ToolPolicy, SourceRuntime and run deadline, then persist the selected limits once on ResearchRun. Persist the live SourceRuntime usage snapshot on ResearchRun and seed it on resume; neither limits nor prior usage may reset.
- Add injected gap resolver that handles exactly one selected allowed source kind and one physical source call per iteration, returning structured artifacts/facts plus the observed call-count delta.
- Extend `ResearchIteration` with selected `source_kind` and a stable `request_hash`; persist a `started` record before dispatch. Canonical identity is `(gap_id, source_kind, request_hash)`; same identity cannot execute twice in one run. An interrupted `started` identity is never replayed automatically.
- Persist new evidence under a server-generated synthetic gap step ID linked to that iteration; synthesis includes only completed gap steps. The original plan, Scope and ToolPolicy remain unchanged.
- Run candidate synthesis/verification inside the still-running answer step; candidates are not persisted as final answers. If a gap yields new evidence, re-synthesize; only the last result completes and persists the original answer step.

- [x] **Step 1: Add failure tests** for successful gap, no-gain result, unauthorized gap, iteration/time exhaustion, resolver error, cancellation, interrupted request and resumed usage.
- [x] **Step 2: Run** `python3 -m pytest -q tests/unit/test_research_executor.py tests/unit/test_research_agent.py`; focused suite passes after implementation.
- [x] **Step 3: Implement loop** around the answer handler; persist budget/source usage and canonical attempt identity before dispatch, then persist evidence and outcome. Seed SourceRuntime usage on resume.
- [x] **Step 4: On no new Fact/Evidence ID**, mark `no_gain` and stop; candidates are not final/persisted answers and synthesis only repeats after new evidence.
- [x] **Step 5: Re-run targeted tests**; completed-step immutability, interrupted-attempt non-replay and no duplicate handler behavior are covered.

### Task 4: Wire authorized gap handlers through production runtime

**Files:**
- Modify: `webapp/server.py` (`_research_step_handlers` and research run setup)
- Modify: `webapp/source_runtime.py` and `webapp/chat_execution.py` to seed persisted counters on resume when existing counters cannot otherwise be shared
- Test: `tests/unit/test_source_runtime.py`
- Test: `tests/unit/test_server_api.py`

- [x] **Step 1: Add API tests** for frozen Scope, local-PDF-only resolver behavior and no external-tool budget grant.
- [x] **Step 2: Add tests** for cancellation, deadline/iteration exhaustion and resumed source usage without replay.
- [x] **Step 3: Wire** only the bounded local-PDF handler; unimplemented source kinds are explicitly refused without a fallback tool loop.
- [x] **Step 4: Run targeted source, executor, agent and server tests**; research/resume API regression passed.

### Task 5: Evaluate loop benefit and failure behavior

**Files:**
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Modify: `webapp/chat_runtime_eval_report.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`
- Test: `tests/unit/test_chat_runtime_eval_report.py`

- [x] **Step 1: Add frozen cases** for a resolved gap, no result, repeated result and unresolved conflict.
- [x] **Step 2: Add scorer tests** for evidence deltas, no-gain decisions, stop reasons, budget and final partial/completed states.
- [x] **Step 3: Run offline runtime evaluation** to `/tmp/chat-c-bounded-eval.json` and compare the same authorized gap case with loop cap 0 versus the one-iteration cap.
- [x] **Step 4: Gate loop use** to explicit verifier gaps, frozen local-PDF scope and at most one iteration; observed one additional model and retrieval call for the supported-claim gain. Usage/cost remain unknown; fixed offline substitution is not real-model quality evidence.
- [x] **Step 5: Run focused suite, compileall and `git diff --check`**; pre-merge validation and read-only review are complete.

## Self-review / coverage

- Covers structured gaps, authorized evidence retrieval, shared budget, persistence, no-gain stop, duplicate protection, cancel/timeout/resume and offline benefit measurement.
- It does not add new data sources or establish numerical budget defaults; those derive from active runtime config and stage evaluation.
- Existing `SourceRuntime` is reused; if its run accounting cannot safely span resume, implementation must stop and revise the design rather than silently resetting counters.
