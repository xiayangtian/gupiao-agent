# Chat Advanced Financial Capability and Evaluation Loop Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Expand financial question difficulty in measurable steps and prevent quality regressions with versioned offline cases plus human review for claims that cannot be deterministically judged.

**Architecture:** Add a versioned difficulty taxonomy and case-level quality rubric to the existing offline runtime evaluation format; implement deterministic checks for factual/period/unit/formula/scope/source/state behavior; produce safe aggregate reports and a manual-review packet for inference, counter-evidence and causal reasoning. Each capability increase is evaluated against the previous level before being enabled.

**Tech Stack:** Python 3, JSON fixtures, existing offline SSE evaluation runner/scorer/reporter, pytest.

**Spec:** `docs/superpowers/specs/2026-10-21-chat-financial-evaluation.md`; shared architecture: `docs/superpowers/chat-loop-design-overview.md`.

## Global Constraints

- Offline runner denies network and uses fixed providers; no production provider calls by default.
- Never treat LLM-as-judge as financial truth; inference/risk/causality need human-reviewed labels/rubric.
- Aggregate output excludes prompts, raw evidence, secrets, local paths and raw tool arguments.
- Usage and money are `unknown` unless provider usage and a versioned price source exist.
- Security failures are blocking and cannot be averaged away by easy-case success.

---

### Task 1: Add explicit difficulty levels and review annotations

**Files:**
- Modify: `webapp/chat_runtime_eval_cases.py`
- Modify: `tests/fixtures/chat_runtime_eval_cases.json`
- Test: `tests/unit/test_chat_runtime_eval_cases.py`

**Interfaces:**
- Add case field `difficulty_level` enum `1..5` and optional strict `manual_review` object containing rubric IDs and whitelisted dimensions.
- Keep fixture root schema version explicit; reject unknown levels, invalid evidence IDs, credential/network material and unknown rubric dimensions.

- [x] **Step 1: Write schema tests** for each supported difficulty, missing/invalid level, malformed manual-review dimensions and legacy fixture compatibility.
- [x] **Step 2: Run** `python3 -m pytest -q tests/unit/test_chat_runtime_eval_cases.py` and verify expected failures.
- [x] **Step 3: Implement strict parsing** and migrate existing cases to explicit levels without changing expected source limits/results.
- [x] **Step 4: Re-run schema tests** and verify all existing fixture cases load unchanged semantically.

### Task 2: Add deterministic metric checks by difficulty

**Files:**
- Modify: `webapp/chat_runtime_eval_report.py`
- Modify: `webapp/chat_runtime_eval_runner.py` only to capture missing safe observation fields
- Test: `tests/unit/test_chat_runtime_eval_report.py`
- Test: `tests/unit/test_chat_runtime_eval_runner.py`

**Interfaces:**
- Extend per-case scores with `difficulty_level`, `claim_support_by_kind`, `period_unit_errors`, `formula_mismatches`, `counterevidence_required_missing`, `unsupported_causal_claim`, `no_gain_calls`, `stop_reason` as safe enums/counts.
- Keep exact output deterministic; do not store/free-score model-generated full answers in shareable aggregates.

- [x] **Step 1: Write scorer tests** for mismatched entity/period/unit/value/evidence, incorrect derived formula, missing contradiction disclosure, unsupported cause, unauthorized source, duplicate retrieval and false completed state.
- [x] **Step 2: Run targeted reporter tests** and verify each negative probe is blocking or explicitly marked manual review per rubric.
- [x] **Step 3: Implement deterministic scorer extensions** using structured Fact/Claim/evidence fields and stable failure codes.
- [x] **Step 4: Confirm** no-evidence claims remain missing/unknown, not scored as correct because the output is fluent.

### Task 3: Build manual-review packet and per-level report

**Files:**
- Modify: `scripts/run_chat_runtime_evaluation.py`
- Modify: `webapp/chat_runtime_eval_report.py`
- Create: `docs/superpowers/plans/2026-10-21-chat-financial-review-rubric.md`
- Test: `tests/unit/test_chat_runtime_eval_report.py`
- Test: `tests/unit/test_chat_live_probe.py` only if CLI parser integration is needed

- [x] **Step 1: Write report tests** requiring separate level summaries, numerator/denominator, safety blocker list and unknown cost/usage indicators.
- [x] **Step 2: Define a manual rubric** for evidence fidelity, accounting period/unit, reasoning vs assumption, alternative explanations, counterevidence and calibrated uncertainty; define pass/partial/fail examples and reviewer notes format.
- [x] **Step 3: Implement** an opt-in local review packet that contains case IDs and approved safe references only; do not add raw prompt/financial text to the aggregate sidecar.
- [x] **Step 4: Ensure output paths** are explicit, isolated and atomically replaced; never overwrite `data/research_quality_summary.json`.
- [x] **Step 5: Run the offline CLI** against all difficulty levels and inspect JSON for privacy and reproducibility.

### Task 4: Establish gated capability progression and regression tests

**Files:**
- Modify: `docs/superpowers/specs/2026-10-21-chat-financial-evaluation.md` after implementation evidence exists
- Modify: `docs/superpowers/DESIGN-REGISTRY.md` after stage completion
- Test: `tests/unit/test_chat_runtime_eval_report.py`
- Test: targeted research/verification/fixture tests for stages A-C

- [x] **Step 1: Add comparison tests** requiring same suite/corpus/fixture/budget/clock and declared single change; incomparable reports cannot claim improvement.
- [x] **Step 2: Run stage A-D compatible report pairs** and ensure any safety regression blocks regardless of total score.
- [x] **Step 3: Confirm each difficulty level** has health cases and negative probes; report no level as passed when critical gold labels or reviewer adjudication are missing.
- [x] **Step 4: Run focused test groups** for evaluation cases, runner, report, verifier, research agent/executor and registry; run `python3 -m compileall -q webapp scripts` and `git diff --check`.
- [x] **Step 5: Commit stage D** with per-level evidence and unresolved dataset limitations; do not label the overall upgrade completed unless stages A-D have each passed and merged.

## Self-review / coverage

- Covers difficulty progression, deterministic financial contract checks, human review for semantic judgments, privacy-safe aggregates, reproducible comparison and rollout gates.
- Baseline thresholds and sample size come from stage A evidence and user-reviewed rubric; this plan does not invent acceptance percentages.
- No network access, production calls, new provider, automatic training or automated investment recommendation is added.

## Current implementation evidence (2026-10-21)

- Schema v2 uses five explicit difficulty levels, `health` / `negative_probe` roles, a whitelisted review rubric, claim `period_kind` and strict offline/evidence validation; schema v1 loading remains covered.
- Focused implementation and direct-impact tests: 195 passed, 3 dependency warnings. `tests/unit/test_design_registry.py` is included in this total; two pre-existing unregistered designs are navigated as `待核实`, and two historical merge-evidence strings are normalized without inferring completion.
- Offline CLI: report schema v3, 19/19 scored, 0 harness errors, 0 blocking, 19/19 expected terminal states; each level has both roles and complete coverage. Manifest fingerprint matches the loaded suite, changed fingerprints are rejected, and a safety regression blocks the comparison. Each quality gate remains `not_evaluated`; 19 usage records and total cost remain `unknown`.
- Comparison integrity: each validated manifest receives a canonical SHA-256 fingerprint over suite metadata, gold labels, scope, rubric/case policy and provider fixtures. Reports carry it; comparisons reject missing or changed fingerprints. Report schema advanced to v3. Regression tests prove gold, scope and fixture changes alter the fingerprint and are incomparable.
- Opt-in private review packet: 10 cases with approved safe references; privacy assertions passed. No human adjudication or real-provider quality measurement has been performed.
- Stage C v1 and stage D v2 reports are correctly rejected as incomparable (suite, harness, schema and case contract changed). Same-schema safety-regression comparison blocks a new scope violation.
- Integration: fast-forwarded to local `main` as `878aaa7`; merged-tree focused validation repeated successfully. No runtime/UI behavior changed, so no local service restart was needed; no remote push performed. Stages A–D implementation work is integrated; this does not claim real-provider model-quality improvement because human adjudication and real-provider evaluation remain outstanding.
