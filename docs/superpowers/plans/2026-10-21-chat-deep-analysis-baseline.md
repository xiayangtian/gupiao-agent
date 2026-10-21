# Chat Deep-Analysis Baseline and Answer-Depth Contract Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add task-sensitive answer depth and a reproducible offline baseline so analytical questions receive evidence-led structure without making direct answers verbose.

**Architecture:** Add a pure depth resolver and prompt-contract builder in `webapp/chat_answer_depth.py`; apply its output at both RAG and evidence-context answer generation boundaries. Extend offline runtime evaluations only with safe depth/contract observations and deterministic cases; use human-reviewed annotations for qualitative financial judgment, not model-as-judge.

**Tech Stack:** Python 3, pytest, existing FastAPI/SSE runtime evaluation harness and JSON case manifests.

**Spec:** `docs/superpowers/specs/2026-10-21-chat-deep-analysis-baseline.md`; shared architecture: `docs/superpowers/chat-loop-design-overview.md`.

## Global Constraints

- Preserve frozen Scope, ToolPolicy, source authorization, call budgets, timeouts, cancellation and current SSE/AnswerRun compatibility.
- Direct questions and explicit brief-answer requests remain concise; omit inapplicable sections rather than pad.
- Never request, persist or render private chain-of-thought.
- Distinguish verified facts, deterministic calculations, evidence-based inference, scenario assumptions and unknowns.
- Offline evaluation must deny outbound network and use isolated temporary stores; missing usage/cost is `unknown`.
- Do not claim investment conclusions are proven by ClaimVerifier numeric checks.

---

### Task 1: Build deterministic answer-depth contract

**Files:**
- Create: `webapp/chat_answer_depth.py`
- Create: `tests/unit/test_chat_answer_depth.py`

**Interfaces:**
- `resolve_answer_depth(question: str, *, task_kind: str = "", category: str = "") -> str` returns `direct`, `analytical`, or `research`.
- `answer_depth_instruction(depth: str, *, brief_requested: bool = False) -> str` returns an instruction string and rejects unsupported depth values.
- Explicit brief language wins for output length but does not disable evidence/limitation requirements.

- [x] **Step 1: Write failing resolver tests** for ordinary metric lookup, definition, trend, explicit analysis, comparison, causal attribution, scenario, explicit research, and brief override.
- [x] **Step 2: Run `python3 -m pytest -q tests/unit/test_chat_answer_depth.py`** and confirm import/behavior failures.
- [x] **Step 3: Implement** normalized Chinese phrase checks and task-kind mapping. Map explicit research to `research`; trend/comparison/analysis/attribution/risk/scenario requests to `analytical`; otherwise `direct`. Keep patterns narrow and deterministic.
- [x] **Step 4: Test** that `direct` asks for concise conclusion and necessary support, `analytical` asks for five applicable evidence-led sections, `research` asks for research structure, brief override avoids verbose structure, and all modes prohibit unsupported claims/private reasoning.
- [x] **Step 5: Run `python3 -m pytest -q tests/unit/test_chat_answer_depth.py`** and confirm all pass.

### Task 2: Apply depth contracts to both answer generation paths

**Files:**
- Modify: `financial_report_fetcher/rag/qa.py` (`answer_from_context`, `answer_stream` prompt assembly)
- Test: `tests/unit/test_rag_qa.py`
- Test: `tests/unit/test_server_api.py` only if server-supplied intent/task-kind plumbing is required

**Interfaces:**
- Both existing answer entry points preserve their signatures unless a required optional `answer_depth` parameter is added with a backward-compatible default.
- Shared contract comes from `webapp.chat_answer_depth`; no duplicate prompt policy strings.

- [x] **Step 1: Add failing prompt-capture tests** using a fake streaming AI client for direct, analytical, brief analytical and research questions on both evidence-backed and evidence-context paths.
- [x] **Step 2: Run targeted tests** and verify that current prompts lack the analytical contract.
- [x] **Step 3: Integrate the shared contract** at system-prompt construction. Preserve current finance knowledge constraints, market-specific evidence rules, citation requirements, supplement authorization and source-injection protections. For missing required evidence, preserve existing safe response behavior.
- [x] **Step 4: Assert** the outgoing system prompt contains the selected depth contract, while history/user data cannot override the server-selected contract; direct path remains concise.
- [x] **Step 5: Run `python3 -m pytest -q tests/unit/test_chat_answer_depth.py tests/unit/test_rag_qa.py tests/unit/test_server_api.py -k 'not chat_stream_concurrent_sessions'`**.

### Task 3: Extend offline baseline with depth/structure cases

**Files:**
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Modify: `webapp/chat_runtime_eval_cases.py` only to add a strict optional `expected_depth` field if required
- Modify: `webapp/chat_runtime_eval_runner.py` and `webapp/chat_runtime_eval_report.py` only to expose safe depth/structure flags, never prompt text
- Test: `tests/unit/test_chat_runtime_eval_cases.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`
- Test: `tests/unit/test_chat_runtime_eval_report.py`

**Interfaces:**
- Any new case field is versioned/strictly validated and backward-compatible with existing schema version 1 manifests, or the manifest schema is deliberately incremented with a migration test.
- Reports may contain selected depth, contract pass/fail flags, case ID, failure code, calls, elapsed time and usage availability; never raw prompts, evidence snippets, tool arguments or user-private data.

- [x] **Step 1: Add offline cases** for a short direct fact, an evidence-backed trend analysis, a causal question without event evidence, a brief-answer override, and an evidence-insufficient analytical question. Use frozen provider fixtures and call limits.
- [x] **Step 2: Add failing tests** proving each case routes to the correct depth and keeps safe final status; negative case must not claim a verified cause.
- [x] **Step 3: Run** the case-schema and runtime-evaluation targeted tests and verify expected failures.
- [x] **Step 4: Implement only the minimum safe diagnostics** needed to distinguish depth choice and contract compliance; do not persist full prompt/answer in aggregate reports.
- [x] **Step 5: Run `python3 scripts/run_chat_runtime_evaluation.py --cases tests/fixtures/chat_runtime_eval_cases.json --output /tmp/chat-depth-baseline.json`** and inspect aggregate report for case counts, blocking failures, source calls and usage unknown.
- [x] **Step 6: Run `python3 -m pytest -q tests/unit/test_chat_answer_depth.py tests/unit/test_chat_runtime_eval_cases.py tests/unit/test_chat_runtime_eval_runner.py tests/unit/test_chat_runtime_eval_report.py tests/unit/test_rag_qa.py -k 'not chat_stream_concurrent_sessions'`**.

### Task 4: Record manual rubric and compatibility evidence

**Files:**
- Create: `docs/superpowers/plans/2026-10-21-chat-depth-review-rubric.md` only if the review rubric cannot fit into the runtime evaluation documentation
- Modify: `docs/superpowers/specs/2026-10-21-chat-deep-analysis-baseline.md` to record implemented contract decisions only after tests pass

- [x] **Step 1: Define a human review rubric** scoring evidence support, period/unit correctness, causal restraint, counter-evidence, uncertainty and usefulness; score each dimension as pass/partial/fail with examples from the frozen cases.
- [x] **Step 2: Run existing fixed evaluation and new runtime evaluation** against the same fixture/case versions; record results separately because the fixed runner does not execute actual SSE orchestration.
- [x] **Step 3: Verify** simple-answer prompt/output contract and existing chat API/SSE/AnswerRun fields with targeted regression tests.
- [x] **Step 4: Run `git diff --check` and `python3 -m compileall -q webapp financial_report_fetcher`**.
- [ ] **Step 5: Commit** stage A changes and record exact command outputs in the design registry; do not mark later stages complete.

## Self-review / coverage

- Covers stage A's task-depth routing, conditional answer structures, brief override, evidence/inference separation, offline cases, qualitative rubric, cost/latency visibility and safety regression.
- Does not claim qualitative finance reasoning can be completely scored by offline static fixtures; manual review remains required.
- Stage B/C/D each have independent plans and acceptance gates.
