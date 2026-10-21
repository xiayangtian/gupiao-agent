from dataclasses import replace

import pytest

from webapp.chat_models import Scope
from webapp.research_models import (
    ResearchAnalysis, ResearchClaim, ResearchGap, ResearchIteration, ResearchLoopBudgetState,
    ResearchPlan, ResearchRun, ResearchSourceUsage, ResearchStep, ResearchStepRun,
)


def _plan():
    return ResearchPlan(
        objective="比较盈利质量",
        scope=Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"]),
        steps=(
            ResearchStep("s1", "retrieve", "检索披露", (), ("取得披露",)),
            ResearchStep("s2", "compare", "比较指标", ("s1",), ("完成比较",)),
        ),
        acceptance=("核对来源",),
    )


def test_research_run_allows_running_to_verifying_to_completed():
    run = ResearchRun.new(_plan())
    assert run.transition("running").transition("verifying").transition("completed").status == "completed"


def test_stopped_run_can_resume_only_from_incomplete_step():
    plan = _plan()
    stopped = ResearchRun(
        id="r1", plan=plan, status="stopped",
        step_runs=(ResearchStepRun("s1", "completed"), ResearchStepRun("s2", "stopped")),
    )
    assert stopped.resume_from_step_id == "s2"
    assert stopped.resume().status == "running"


def test_completed_run_cannot_transition_to_running():
    completed = ResearchRun.new(_plan()).transition("running").transition("verifying").transition("completed")
    with pytest.raises(ValueError, match="completed"):
        completed.transition("running")


def test_completed_step_is_immutable_and_round_trips_without_reasoning():
    plan = _plan()
    completed = ResearchStepRun("s1", "completed", input_summary="披露范围", artifacts=({"id": "a"},))
    with pytest.raises(ValueError, match="immutable"):
        completed.transition("failed")
    restored = ResearchRun.from_dict(ResearchRun("r1", plan, "stopped", (completed,)).to_dict())
    assert restored.step_runs[0].input_summary == "披露范围"
    assert "reasoning" not in restored.to_dict()


def test_resume_requires_completed_dependencies():
    plan = _plan()
    run = ResearchRun("r1", plan, "stopped", (ResearchStepRun("s1", "failed"), ResearchStepRun("s2", "stopped")))
    assert run.resume_from_step_id == "s1"


def _analysis_dict():
    return {
        "schema_version": 1,
        "claims": [{
            "id": "claim-1", "text": "收入同比增长。", "kind": "verified_fact",
            "fact_ids": ["fact_123"], "artifact_ids": ["report:2024#p10"],
            "assumptions": [], "status": "supported",
        }],
        "open_gaps": ["缺少现金流量表附注"],
        "summary": "收入增长事实有披露支持，现金流原因仍未知。",
    }


def test_research_analysis_claims_round_trip_through_versioned_step_run():
    analysis = ResearchAnalysis.from_dict(_analysis_dict())
    step = ResearchStepRun("s1", "completed", analysis=analysis)

    restored = ResearchStepRun.from_dict(step.to_dict())

    assert restored.analysis == analysis
    assert restored.to_dict()["analysis"]["schema_version"] == 1
    assert restored.analysis.claims[0].fact_ids == ("fact_123",)


def test_research_analysis_rejects_unknown_fields():
    data = _analysis_dict()
    data["unexpected"] = "not part of the contract"
    with pytest.raises(ValueError, match="unknown"):
        ResearchAnalysis.from_dict(data)


def test_research_analysis_requires_supported_integer_schema_version():
    for version in (True, 1.0, 2):
        with pytest.raises(ValueError, match="schema_version"):
            ResearchAnalysis.from_dict({**_analysis_dict(), "schema_version": version})


def test_research_claim_rejects_unknown_and_invalid_enum_values():
    claim = _analysis_dict()["claims"][0]
    with pytest.raises(ValueError, match="unknown"):
        ResearchClaim.from_dict({**claim, "debug": "private"})
    with pytest.raises(ValueError, match="kind"):
        ResearchClaim.from_dict({**claim, "kind": "model_opinion"})
    with pytest.raises(ValueError, match="status"):
        ResearchClaim.from_dict({**claim, "status": "approved_by_ai"})


def test_research_claim_rejects_invalid_identifiers():
    claim = _analysis_dict()["claims"][0]
    with pytest.raises(ValueError, match="id"):
        ResearchClaim.from_dict({**claim, "id": "claim 1"})
    with pytest.raises(ValueError, match="fact_ids"):
        ResearchClaim.from_dict({**claim, "fact_ids": [" "]})


def test_research_analysis_rejects_nested_private_fields():
    data = _analysis_dict()
    data["claims"][0]["metadata"] = {"prompt": "secret"}
    with pytest.raises(ValueError, match="non-persistable"):
        ResearchAnalysis.from_dict(data)


def test_research_gap_and_iteration_have_strict_versioned_round_trips():
    gap_data = {
        "schema_version": 1, "id": "gap-1", "claim_ids": ["claim-1"],
        "reason_code": "missing_period_evidence", "required": True,
        "allowed_source_kinds": ["local_pdf"], "acceptance": ["取得同口径披露"],
        "status": "open",
    }
    iteration_data = {
        "schema_version": 1, "number": 1, "gap_id": "gap-1", "step_id": "s1",
        "source_kind": "local_pdf", "request_hash": "a" * 64,
        "new_fact_ids": ["fact-1"], "new_artifact_ids": ["artifact-1"],
        "calls_used": 1, "elapsed_seconds": 0.25, "decision": "continue", "stop_reason": "",
    }

    gap = ResearchGap.from_dict(gap_data)
    iteration = ResearchIteration.from_dict(iteration_data)
    run = ResearchRun("r1", _plan(), "running", gaps=(gap,), iterations=(iteration,))
    restored = ResearchRun.from_dict(run.to_dict())

    assert restored.gaps == (gap,)
    assert restored.iterations == (iteration,)
    assert restored.to_dict()["loop_schema_version"] == 1


def test_research_gap_rejects_invalid_status_source_and_private_fields():
    gap = {
        "schema_version": 1, "id": "gap-1", "claim_ids": ["claim-1"],
        "reason_code": "missing_period_evidence", "required": True,
        "allowed_source_kinds": ["local_pdf"], "acceptance": ["取得同口径披露"],
        "status": "open",
    }
    with pytest.raises(ValueError, match="status"):
        ResearchGap.from_dict({**gap, "status": "model_decides"})
    with pytest.raises(ValueError, match="source kind"):
        ResearchGap.from_dict({**gap, "allowed_source_kinds": ["unrestricted"]})
    with pytest.raises(ValueError, match="non-persistable"):
        ResearchGap.from_dict({**gap, "reasoning": "private chain of thought"})


def test_research_iteration_rejects_invalid_counters_decision_and_raw_arguments():
    iteration = {
        "schema_version": 1, "number": 1, "gap_id": "gap-1", "step_id": "s1",
        "source_kind": "local_pdf", "request_hash": "a" * 64,
        "new_fact_ids": [], "new_artifact_ids": [], "calls_used": 0,
        "elapsed_seconds": 0.25, "decision": "continue", "stop_reason": "",
    }
    for update, match in (
        ({"number": 0}, "number"), ({"calls_used": -1}, "calls_used"),
        ({"elapsed_seconds": float("nan")}, "elapsed_seconds"),
        ({"source_kind": "unrestricted"}, "source kind"),
        ({"request_hash": "not-a-sha256"}, "request_hash"),
        ({"decision": "keep_trying_forever"}, "decision"),
        ({"raw_arguments": {"query": "secret"}}, "non-persistable"),
    ):
        with pytest.raises(ValueError, match=match):
            ResearchIteration.from_dict({**iteration, **update})


def test_research_run_persists_budget_usage_and_synthetic_gap_steps():
    gap = ResearchGap.from_dict({
        "schema_version": 1, "id": "gap-1", "claim_ids": [],
        "reason_code": "missing_period_evidence", "required": True,
        "allowed_source_kinds": ["local_pdf"], "acceptance": ["取得同口径披露"],
        "status": "resolved",
    })
    iteration = ResearchIteration.from_dict({
        "schema_version": 1, "number": 1, "gap_id": "gap-1", "step_id": "gap_loop_step_1",
        "source_kind": "local_pdf", "request_hash": "b" * 64,
        "new_fact_ids": ["fact-1"], "new_artifact_ids": [], "calls_used": 1,
        "elapsed_seconds": 1.25, "decision": "resolved", "stop_reason": "",
    })
    budget = ResearchLoopBudgetState(max_iterations=2, max_source_calls=3, max_elapsed_seconds=30.0)
    usage = ResearchSourceUsage(total=2, market=1, web=1)
    run = ResearchRun(
        "r1", _plan(), "running",
        step_runs=(ResearchStepRun("gap_loop_step_1", "completed", facts=({"id": "fact-1"},)),),
        loop_budget_state=budget, gaps=(gap,), iterations=(iteration,), source_usage=usage,
    )

    restored = ResearchRun.from_dict(run.to_dict())

    assert restored.loop_budget_state == budget
    assert restored.source_usage == usage
    assert restored.step_runs[0].step_id == "gap_loop_step_1"
    assert restored.iterations[0].decision == "resolved"


def test_research_loop_budget_state_and_source_usage_reject_invalid_counters():
    with pytest.raises(ValueError, match="max_iterations"):
        ResearchLoopBudgetState(max_iterations=-1, max_source_calls=0, max_elapsed_seconds=1)
    with pytest.raises(ValueError, match="max_elapsed_seconds"):
        ResearchLoopBudgetState(max_iterations=1, max_source_calls=1, max_elapsed_seconds=float("inf"))
    with pytest.raises(ValueError, match="non-negative"):
        ResearchSourceUsage(total=1, market=-1, web=0)
    with pytest.raises(ValueError, match="exceed total"):
        ResearchSourceUsage(total=1, market=1, web=1)


def test_research_run_rejects_duplicate_gaps_and_dangling_iteration_references():
    gap = ResearchGap.from_dict({
        "schema_version": 1, "id": "gap-1", "claim_ids": [],
        "reason_code": "missing_period_evidence", "required": True,
        "allowed_source_kinds": ["local_pdf"], "acceptance": ["取得同口径披露"],
        "status": "open",
    })
    iteration = ResearchIteration.from_dict({
        "schema_version": 1, "number": 1, "gap_id": "missing-gap", "step_id": "s1",
        "source_kind": "local_pdf", "request_hash": "a" * 64,
        "new_fact_ids": [], "new_artifact_ids": [], "calls_used": 0,
        "elapsed_seconds": 0.0, "decision": "continue", "stop_reason": "",
    })
    with pytest.raises(ValueError, match="unique gap"):
        ResearchRun("r1", _plan(), gaps=(gap, gap))
    with pytest.raises(ValueError, match="gap_id"):
        ResearchRun("r1", _plan(), gaps=(gap,), iterations=(iteration,))


def test_legacy_research_run_without_loop_fields_loads_with_empty_tuples():
    legacy = ResearchRun.new(_plan()).to_dict()
    legacy.pop("loop_schema_version")
    legacy.pop("gaps")
    legacy.pop("iterations")
    legacy.pop("loop_budget_state")
    legacy.pop("source_usage")

    restored = ResearchRun.from_dict(legacy)

    assert restored.gaps == ()
    assert restored.iterations == ()
    assert restored.source_usage is None


def test_legacy_research_step_run_without_analysis_loads_as_none():
    legacy = {
        "step_id": "s1", "status": "completed", "input_summary": "披露范围",
        "result_summary": "已取得证据", "artifacts": [], "facts": [], "conflicts": [],
        "verification": None, "error": "", "started_at": "", "finished_at": "2026-10-21T00:00:00+00:00",
    }

    restored = ResearchStepRun.from_dict(legacy)

    assert restored.analysis is None
