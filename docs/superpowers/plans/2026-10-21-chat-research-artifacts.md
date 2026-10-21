# Chat Structured Research Artifacts and Post-Execution Synthesis Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make complex research runs persist structured evidence/analysis artifacts per step and generate final prose only after required research and verification steps finish.

**Architecture:** Extend versioned research-run data with strict typed claim/analysis artifacts, preserve old run deserialization, change production research handlers so retrieval returns evidence/facts only, and make a distinct synthesis step consume persisted verified artifacts. Keep server as SSE/API adapter and preserve frozen request authority on resume.

**Tech Stack:** Python 3 dataclasses/JSON contracts, FastAPI/SSE, existing ResearchPlanner/Executor/Agent, pytest offline fixtures.

**Spec:** `docs/superpowers/specs/2026-10-21-chat-research-artifacts.md`; shared architecture: `docs/superpowers/chat-loop-design-overview.md`.

## Global Constraints

- Preserve Scope, ToolPolicy, report identities, source budgets, cancellation, run deadlines and current API/SSE compatibility.
- Existing AnswerRun and ResearchRun records remain readable; new fields are versioned and optional for old records.
- Never persist model private reasoning, prompts, vector scores or raw tool arguments.
- `ClaimVerifier` passing numeric checks does not certify causal/risk conclusions.
- No new providers, network dependencies, or broader tool permissions.

---

### Task 1: Define typed analysis artifacts and claim categories

**Files:**
- Modify: `webapp/research_models.py`
- Test: `tests/unit/test_research_models.py`

**Interfaces:**
- Add immutable JSON-safe `ResearchClaim` with fields `id`, `text`, `kind`, `fact_ids`, `artifact_ids`, `assumptions`, `status`; `kind` is one of `verified_fact`, `deterministic_calculation`, `evidence_based_inference`, `scenario_assumption`, `unknown_or_unverified`.
- Add `ResearchAnalysis` with `schema_version=1`, `claims`, `open_gaps`, and `summary`; reject private reasoning fields recursively.
- Add optional `analysis` to `ResearchStepRun`; absent field loads as `None` for historical runs.

- [ ] **Step 1: Write schema tests** for valid analysis round-trip, unknown field rejection, wrong enum, invalid IDs, nested `chain_of_thought`/`prompt` rejection, and old ResearchStepRun JSON without `analysis`.
- [ ] **Step 2: Run `python3 -m pytest -q tests/unit/test_research_models.py`** and confirm expected failures.
- [ ] **Step 3: Implement strict dataclasses and `to_dict/from_dict`** using existing `_safe_json` conventions; do not accept arbitrary free-form model fields.
- [ ] **Step 4: Re-run model tests** and verify old fixture round-trip remains stable.

### Task 2: Make research retrieval produce evidence only

**Files:**
- Modify: `webapp/server.py` (`_research_step_handlers`)
- Modify: `webapp/research_agent.py`
- Test: `tests/unit/test_research_agent.py`
- Test: `tests/unit/test_server_api.py`

**Interfaces:**
- Production `retrieve_research` returns evidence artifacts/facts and safe input summary only; its `result_summary` must not be treated as final answer prose.
- Research answer synthesis occurs in the `answer` step after all required dependencies, using immutable completed step artifacts/facts and conflicts.

- [ ] **Step 1: Add failing tests** where retrieve returns a misleading premature answer but later synthesis must use structured facts; assert retrieve summary is not used as final content.
- [ ] **Step 2: Add failing tests** for no evidence, missing answer step, failed prerequisite and verification-blocked output; completed status must be impossible.
- [ ] **Step 3: Change handlers** so retrieve forwards only normalized evidence/facts/artifact references and no final answer; answer handler builds a bounded synthesis input from completed persisted steps.
- [ ] **Step 4: Keep shared source-runtime path** and frozen question/scope/policy for fresh run and resume; never re-run successful retrieve solely to regenerate prose.
- [ ] **Step 5: Run `python3 -m pytest -q tests/unit/test_research_agent.py tests/unit/test_research_executor.py tests/unit/test_server_api.py -k 'research and not chat_stream_concurrent_sessions'`**.

### Task 3: Add deterministic analysis and synthesis boundaries

**Files:**
- Create: `webapp/research_synthesis.py`
- Modify: `webapp/research_agent.py`
- Test: `tests/unit/test_research_synthesis.py`
- Test: `tests/unit/test_research_agent.py`

**Interfaces:**
- `build_synthesis_input(run: ResearchRun) -> ResearchSynthesisInput` selects completed step outputs only and contains no prompt/private reasoning.
- `validate_research_claims(claims, *, scope, facts, artifacts) -> ResearchVerification` checks IDs, scope, source references, known Fact consistency and missing required evidence; does not claim semantic proof of inference.
- The model-writing adapter consumes bounded synthesis input and emits a user-facing answer; all claims retain evidence/type metadata in ResearchAnalysis.

- [ ] **Step 1: Write tests** that synthesis input excludes pending/failed step outputs and unrecognized facts/artifact IDs.
- [ ] **Step 2: Write tests** that out-of-scope claims and unsupported verified facts are blocked; assumptions remain labeled; inference is not upgraded to fact.
- [ ] **Step 3: Implement pure selection/validation helpers** with stable error codes.
- [ ] **Step 4: Integrate synthesis after verification**; blocked claims produce a safe partial response using verified artifacts only.
- [ ] **Step 5: Run `python3 -m pytest -q tests/unit/test_research_synthesis.py tests/unit/test_research_agent.py tests/unit/test_research_models.py`**.

### Task 4: Preserve API, event and recovery compatibility

**Files:**
- Modify: `webapp/server.py` only for event serialization if required
- Modify: `webapp/static/chat_rendering.js` only if a safe summary field is displayed
- Test: `tests/unit/test_research_store.py`
- Test: `tests/unit/test_chat_rendering_js.py`
- Test: `tests/browser/test_research_agent_flow.py`

- [ ] **Step 1: Add tests** for old stored run load, new analysis field persistence, resume from failed step and no repeated completed source calls.
- [ ] **Step 2: Add event tests** ensuring SSE exposes only step status/label/count and safe result summary, never prompts or raw arguments.
- [ ] **Step 3: Implement additive serialization and concise UI summary**; do not expose the complete internal artifacts payload inline.
- [ ] **Step 4: Run** targeted model/agent/store/browser suites and inspect stopped/partial/completed display states.
- [ ] **Step 5: Run `python3 -m compileall -q webapp` and `git diff --check`**, then commit stage B only.

## Self-review / coverage

- Covers persisted structured claims, evidence-only retrieval, post-step synthesis, safe verification, recovery, public event boundaries and old-run compatibility.
- No loop iteration/Gap behavior is included; that remains stage C.
- Any exact request/response serialization change must be tested against existing fixtures before implementation.
