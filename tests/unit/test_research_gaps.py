import pytest

from dataclasses import replace

from webapp.chat_models import Scope, SourcePolicy, VerificationIssue, VerificationReport
from webapp.research_gaps import identify_research_gaps
from webapp.research_models import (
    ResearchAnalysis, ResearchClaim, ResearchPlan, ResearchRun, ResearchStep, ResearchStepRun,
)


def _scope(*, report_ids=("601288:2024-12-31:annual",), source_policy=None):
    scope = Scope.company_only("601288", "农业银行", report_ids)
    return replace(scope, source_policy=source_policy) if source_policy is not None else scope


def _plan(*, scope=None, tools=("web_search", "get_financial_metrics")):
    scope = scope or _scope()
    return ResearchPlan(
        "核验农业银行经营情况", scope,
        (
            ResearchStep("retrieve", "retrieve", "检索披露", report_ids=scope.report_ids,
                         acceptance=("取得范围内来源",)),
            ResearchStep("tool", "tool", "获取受控外部数据", tools=tools,
                         acceptance=("取得受控数据",)),
            ResearchStep("answer", "answer", "综合结论", ("retrieve",),
                         acceptance=("说明限制",)),
        ),
        ("核对来源",),
    )


def _analysis(*, claim_id="claim-1", fact_id="fact-1"):
    return ResearchAnalysis(
        claims=(ResearchClaim(
            claim_id, "营业收入支持主张。", "verified_fact", fact_ids=(fact_id,), status="supported",
        ),),
        open_gaps=(), summary="",
    )


def _run_with_answer_analysis(*, scope=None, tools=("web_search", "get_financial_metrics")):
    plan = _plan(scope=scope, tools=tools)
    run = ResearchRun.new(plan).with_step_run(ResearchStepRun("answer", "completed", analysis=_analysis()))
    return run


def test_missing_period_evidence_creates_only_in_scope_local_pdf_gap():
    run = _run_with_answer_analysis(tools=())
    verification = VerificationReport("blocked", issues=(
        VerificationIssue("missing_period_evidence", "blocked", "缺少期间一致证据。"),
    ))

    gaps = identify_research_gaps(run, verification)

    assert len(gaps) == 1
    assert gaps[0].reason_code == "missing_period_evidence"
    assert gaps[0].claim_ids == ()
    assert gaps[0].allowed_source_kinds == ("local_pdf",)
    assert gaps[0].acceptance
    assert run.plan.scope == _scope()


def test_unsupported_fact_claim_maps_only_to_scope_and_plan_authorized_source_families():
    scope = _scope(source_policy=SourcePolicy(local_pdf=True, market_data=True, web=True))
    run = _run_with_answer_analysis(scope=scope)
    verification = VerificationReport("blocked", issues=(
        VerificationIssue("unsupported_numeric_claim", "blocked", "无事实支持。", fact_ids=("fact-1",)),
    ))

    gaps = identify_research_gaps(run, verification)

    assert len(gaps) == 1
    assert gaps[0].reason_code == "unsupported_fact_claim"
    assert gaps[0].claim_ids == ("claim-1",)
    assert gaps[0].allowed_source_kinds == ("local_pdf", "market_data", "web")


def test_conflict_unknown_verifier_code_and_already_supported_claim_do_not_trigger_fetch():
    run = _run_with_answer_analysis()
    verification = VerificationReport("partial", issues=(
        VerificationIssue("undisclosed_conflict", "partial", "需披露冲突。", fact_ids=("fact-1",)),
        VerificationIssue("new_unknown_code", "blocked", "未知验证问题。"),
        VerificationIssue("unsupported_numeric_claim", "blocked", "已支持事实。", fact_ids=("fact-1",)),
    ), supported_fact_ids=("fact-1",))

    assert identify_research_gaps(run, verification) == ()


def test_only_explicit_server_verified_unsatisfied_acceptance_creates_gap():
    plan = _plan(tools=())
    run = ResearchRun.new(plan).with_step_run(ResearchStepRun(
        "retrieve", "completed",
        verification={"unsatisfied_acceptance": [{
            "criterion": "取得范围内来源", "reason_code": "missing_required_evidence",
        }]},
    ))

    gaps = identify_research_gaps(run, VerificationReport("partial"))

    assert len(gaps) == 1
    assert gaps[0].reason_code == "missing_required_evidence"
    assert gaps[0].acceptance == ("取得范围内来源",)
    assert gaps[0].allowed_source_kinds == ("local_pdf",)


def test_unknown_or_non_plan_tools_never_expand_gap_source_families():
    scope = _scope(report_ids=())
    run = _run_with_answer_analysis(scope=scope, tools=("rogue_unlisted_tool",))
    verification = VerificationReport("blocked", issues=(
        VerificationIssue("unsupported_numeric_claim", "blocked", "无事实支持。"),
    ))

    assert identify_research_gaps(run, verification) == ()
    assert run.plan.scope == scope


def test_gap_extraction_requires_typed_verification_and_ignores_malformed_acceptance():
    run = _run_with_answer_analysis()
    with pytest.raises(ValueError, match="VerificationReport"):
        identify_research_gaps(run, {"status": "blocked"})

    malformed = ResearchRun.new(_plan(tools=())).with_step_run(ResearchStepRun(
        "retrieve", "completed",
        verification={"unsatisfied_acceptance": [{
            "criterion": "not in the plan", "reason_code": "missing_required_evidence",
        }, {"criterion": "取得范围内来源", "reason_code": "invented_reason"}]},
    ))
    assert identify_research_gaps(malformed, VerificationReport("passed")) == ()
