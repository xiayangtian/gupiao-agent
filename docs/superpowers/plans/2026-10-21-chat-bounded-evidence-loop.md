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

- [ ] **Step 1: Write failing tests** for schema validation, unique IDs, non-negative counters, status enum, historical JSON compatibility and rejection of private/raw argument fields.
- [ ] **Step 2: Run `python3 -m pytest -q tests/unit/test_research_models.py`** and confirm failures.
- [ ] **Step 3: Implement** immutable records and strict serialization under schema version 1.
- [ ] **Step 4: Re-run model tests** and confirm old fixtures remain readable.

### Task 2: Emit deterministic evidence gaps from verification

**Files:**
- Create: `webapp/research_gaps.py`
- Modify: `webapp/chat_verifier.py` only if a structured verification result can be added compatibly
- Test: `tests/unit/test_research_gaps.py`
- Test: `tests/unit/test_chat_verifier.py`

**Interfaces:**
- `identify_research_gaps(run: ResearchRun, verification: VerificationReport) -> tuple[ResearchGap, ...]` derives gaps only from explicit unsupported/missing evidence codes and unsatisfied step acceptance.
- Each gap maps to an allowlisted source kind and frozen request scope; unknown verification errors produce no auto-retrieval gap.

- [ ] **Step 1: Write tests** for missing required period evidence, unsupported fact claim, conflict, unknown verifier code and already-supported claim.
- [ ] **Step 2: Run targeted tests** and confirm gap classification failures.
- [ ] **Step 3: Implement** deterministic mapping from stable verification/error codes; do not use a free-form model summary as authority.
- [ ] **Step 4: Test** that gap source kinds are a subset of policy-authorized families and gaps never alter Scope.

### Task 3: Implement bounded loop executor and no-gain stop

**Files:**
- Modify: `webapp/research_executor.py`
- Modify: `webapp/research_agent.py`
- Test: `tests/unit/test_research_executor.py`
- Test: `tests/unit/test_research_agent.py`

**Interfaces:**
- Add `ResearchLoopBudget(max_iterations, max_source_calls, max_elapsed_seconds)`; values are constrained by the stricter existing runtime/source limits.
- Add injected `gap_resolver(gap, run) -> Mapping[str, Any]`; it must call existing authorized handlers and return structured artifacts/facts.
- Loop identity is canonical `(gap_id, allowed_source_kind, normalized_request_hash)`; same identity cannot execute twice in one run.

- [ ] **Step 1: Add failure tests** for 1 successful gap, duplicate gap, empty/no-new-evidence result, unauthorized gap, call/time/iteration exhaustion, exception, cancellation and resumed gap.
- [ ] **Step 2: Run** `python3 -m pytest -q tests/unit/test_research_executor.py tests/unit/test_research_agent.py` and verify new cases fail.
- [ ] **Step 3: Implement loop** after initial structured verification only; persist state before and after each external call; increment physical calls on attempted calls; never reset remaining budget on resume.
- [ ] **Step 4: On no new Fact/Evidence ID**, mark `no_gain` and stop; do not invoke synthesis or retrieve again unless remaining required claims are supportable from existing evidence.
- [ ] **Step 5: Re-run targeted tests** and assert completed steps are immutable and no duplicate handler call occurs.

### Task 4: Wire authorized gap handlers through production runtime

**Files:**
- Modify: `webapp/server.py` (`_research_step_handlers` and research run setup)
- Modify: `webapp/source_runtime.py` only if existing counters cannot be shared across iterations
- Test: `tests/unit/test_source_runtime.py`
- Test: `tests/unit/test_server_api.py`

- [ ] **Step 1: Add API tests** that gap execution preserves the original Scope and ToolPolicy and shares the same SourceRuntime call counter.
- [ ] **Step 2: Add tests** that stopped/deadline runs don't start another source and resumed runs retain original run budget accounting.
- [ ] **Step 3: Wire** only allowlisted existing handlers; unsupported gap source types become `awaiting_input` or `partial`, never an alternate unrestricted RagQA path.
- [ ] **Step 4: Run targeted source, executor, agent and server tests** excluding only independently known timing-threshold flakes.

### Task 5: Evaluate loop benefit and failure behavior

**Files:**
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Modify: `webapp/chat_runtime_eval_report.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`
- Test: `tests/unit/test_chat_runtime_eval_report.py`

- [ ] **Step 1: Add frozen cases** where authorized evidence can close one gap, no provider result exists, a repeated result adds no facts, and a source conflict remains unresolved.
- [ ] **Step 2: Add scorer tests** for new evidence count, duplicate/no-gain calls, stop reason, budget and final partial/completed status.
- [ ] **Step 3: Run offline runtime evaluation** to a fresh `/tmp` report path and compare against the no-loop stage B cases.
- [ ] **Step 4: Reject enabling loop by default** if no measurable supported-claim gain exists or call/latency/cost limits regress beyond pre-approved thresholds.
- [ ] **Step 5: Run focused test suite, compileall and `git diff --check`**, then commit stage C only.

## Self-review / coverage

- Covers structured gaps, authorized evidence retrieval, shared budget, persistence, no-gain stop, duplicate protection, cancel/timeout/resume and offline benefit measurement.
- It does not add new data sources or establish numerical budget defaults; those derive from active runtime config and stage evaluation.
- Existing `SourceRuntime` is reused; if its run accounting cannot safely span resume, implementation must stop and revise the design rather than silently resetting counters.
