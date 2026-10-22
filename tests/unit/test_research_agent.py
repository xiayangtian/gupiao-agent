from threading import Event
import json

from webapp.chat_models import (
    EvidenceArtifact, IntentDecision, Scope, ToolPolicy, VerificationIssue, VerificationReport,
)
from webapp.research_agent import ResearchAgent
from webapp.research_executor import ResearchExecutor
from webapp.research_models import ResearchAnalysis, ResearchClaim, ResearchPlan, ResearchRun, ResearchStep, ResearchStepRun
from webapp.research_synthesis import research_artifact_id
from webapp.research_planner import ResearchPlanner


def _scope(): return Scope.company_only("601288", "农业银行", ["601288:2024-12-31:annual"])
def _policy(): return ToolPolicy("research_task")

class PassedVerifier:
    def verify(self, *args): return VerificationReport("passed")
class BlockedVerifier:
    def verify(self, *args): return VerificationReport("blocked")


def _production_handlers():
    artifact = EvidenceArtifact.pdf("601288:2024-12-31:annual", "annual.pdf", 1, "可核验披露")
    analysis = ResearchAnalysis((ResearchClaim(
        "supported-disclosure", "研究结论见范围内披露。", "evidence_based_inference",
        artifact_ids=(research_artifact_id(artifact),), status="supported",
    ),), (), "研究结论见范围内披露。")

    def retrieve(step, run):
        return {"artifacts": [artifact.to_dict()]}
    def answer(step, run): return {"answer": "研究结论见范围内披露。", "analysis": analysis.to_dict()}
    return {"retrieve": retrieve, "normalize": lambda *_: {}, "compare": lambda *_: {},
            "verify": lambda *_: {}, "answer": answer}


def test_agent_returns_completed_answer_with_plan_and_verified_evidence():
    events = []
    agent = ResearchAgent(planner=ResearchPlanner(), executor=ResearchExecutor(_production_handlers()), verifier=PassedVerifier())
    answer = agent.run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(), stop_event=Event(), emit=events.append)
    assert answer.status == "completed"
    assert answer.research_run_id
    assert answer.artifacts
    assert any(e["type"] == "research_plan" for e in events)
    assert any(e["type"] == "research_running" and e["status"] == "running" for e in events)
    assert any(e["type"] == "research_step_started" and e["status"] == "running" for e in events)
    assert any(e["type"] == "research_step_completed" for e in events)
    assert any(e["type"] == "research_done" for e in events)


def test_research_done_event_exposes_only_safe_progress_projection():
    artifact = EvidenceArtifact.pdf("601288:2024-12-31:annual", "annual.pdf", 1, "PRIVATE_EVIDENCE_TEXT")
    analysis = ResearchAnalysis((ResearchClaim(
        "public-claim", "受控研究结论。", "verified_fact",
        artifact_ids=(research_artifact_id(artifact),), status="supported",
    ),), (), "PRIVATE_ANALYSIS_TEXT")
    handlers = {
        "retrieve": lambda *_: {"artifacts": [artifact.to_dict()]},
        "answer": lambda *_: {"answer": "PUBLIC_ANSWER", "analysis": analysis.to_dict()},
    }
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("get", "retrieve", "检索来源"),
        ResearchStep("answer", "answer", "形成结论", ("get",)),
    ), ("核验",))
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())
    events = []
    agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
              stop_event=Event(), emit=events.append)

    public_run = next(event["run"] for event in events if event["type"] == "research_done")
    serialized = json.dumps(public_run, ensure_ascii=False)
    assert "PRIVATE_EVIDENCE_TEXT" not in serialized
    assert "PRIVATE_ANALYSIS_TEXT" not in serialized
    assert "artifacts" not in serialized
    assert "facts" not in serialized
    assert "analysis" not in serialized
    assert "PUBLIC_ANSWER" in serialized


def test_agent_without_production_handlers_cannot_claim_completed():
    events = []
    answer = ResearchAgent(verifier=PassedVerifier()).run(
        "比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(), stop_event=Event(), emit=events.append)
    assert answer.status != "completed"
    assert "已按计划核对" not in answer.content
    assert any(e["type"] == "research_step_failed" for e in events)
    assert any(e["type"] == "research_blocked" for e in events)


def test_agent_uses_the_same_persist_callback_for_steps_and_final_run():
    persisted = []
    agent = ResearchAgent(executor=ResearchExecutor(_production_handlers()), verifier=PassedVerifier(),
                          persist=persisted.append)
    answer = agent.run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)
    assert persisted[-1].id == answer.research_run_id
    assert any(len(item.step_runs) == 1 for item in persisted)
    assert persisted[-1].status == "completed"


def test_verifier_blocked_answer_marks_research_partial_not_completed():
    agent = ResearchAgent(planner=ResearchPlanner(), executor=ResearchExecutor(_production_handlers()), verifier=BlockedVerifier())
    answer = agent.run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(), stop_event=Event(), emit=lambda _: None)
    assert answer.status == "partial"
    assert answer.verification_report.status == "blocked"
    assert answer.content != "研究结论见范围内披露。"


def test_numeric_verification_block_is_observation_only_when_authorized_artifacts_exist(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "0")

    class NumericBlockedVerifier:
        def verify(self, *args):
            return VerificationReport("blocked", issues=(VerificationIssue(
                "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
            ),))

    agent = ResearchAgent(
        planner=ResearchPlanner(), executor=ResearchExecutor(_production_handlers()),
        verifier=NumericBlockedVerifier(),
    )
    answer = agent.run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert answer.verification_report.status == "blocked"
    assert answer.content == "研究结论见范围内披露。"


def test_strict_research_numeric_block_uses_short_non_generic_notice(monkeypatch):
    monkeypatch.setenv("CHAT_ANSWER_VERIFICATION_ENFORCEMENT", "1")

    class NumericBlockedVerifier:
        def verify(self, *args):
            return VerificationReport("blocked", issues=(VerificationIssue(
                "unsupported_numeric_claim", "blocked", "回答中的数值没有可核验证据。",
            ),))

    answer = ResearchAgent(
        planner=ResearchPlanner(), executor=ResearchExecutor(_production_handlers()),
        verifier=NumericBlockedVerifier(),
    ).run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(),
          stop_event=Event(), emit=lambda _: None)

    assert answer.verification_report.status == "blocked"
    assert answer.content == "回答未通过核验，请查看来源和范围。"


def test_simple_question_uses_normal_answer_without_plan():
    agent = ResearchAgent(normal_answer=lambda *args: "普通回答")
    answer = agent.run("营收是多少？", _scope(), IntentDecision("report_fact"), _policy(), stop_event=Event(), emit=lambda _: None)
    assert answer.content == "普通回答"
    assert answer.research_run_id == ""


class FixedPlanPlanner:
    last_awaiting_input = ""

    def __init__(self, plan): self._plan = plan

    def plan(self, *args): return self._plan


def test_agent_does_not_trust_answer_step_without_structured_analysis():
    """旧式或不完整的 answer 步骤不能跳过结构化主张与引用核验。"""
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索已授权披露"),
        ResearchStep("check", "verify", "核对来源与结论", ("gather",)),
        ResearchStep("conclude", "answer", "形成研究结论", ("check",)),
    ), ("核对来源",))
    handlers = {
        "retrieve": lambda *_: {"artifacts": [{"source": "pdf", "report_id": "601288:2024-12-31:annual",
                                                "pdf_filename": "annual.pdf", "page": 1, "snippet": "可核验披露"}]},
        "verify": lambda *_: {},
        "answer": lambda *_: {"answer": "自由 id 计划的研究结论。"},
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("比较近三年盈利质量", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert "缺少可核验的结构化主张" in answer.content


def test_resume_persists_the_original_intent_and_tool_policy():
    """恢复落盘必须保真原意图与冻结策略，否则再次恢复会拿不到可恢复的策略。"""
    policy = ToolPolicy("research_task", fallback_message="研究将严格按当前范围与工具策略执行。")
    intent = IntentDecision("research_task", "high", True)
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("retrieve", "retrieve", "检索已授权披露"),
        ResearchStep("answer", "answer", "形成研究结论", ("retrieve",)),
    ), ("核对来源",))
    run = ResearchRun("run-1", plan, "stopped", (ResearchStepRun("retrieve", "stopped"),))
    agent = ResearchAgent(executor=ResearchExecutor(_production_handlers()), verifier=PassedVerifier())

    answer = agent.resume(run, stop_event=Event(), emit=lambda _: None, intent=intent, policy=policy)

    assert answer.research_run_id == "run-1"
    assert answer.intent_decision == intent
    assert answer.tool_policy == policy


def test_research_without_evidence_cannot_complete_even_if_answer_step_returns_text():
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索已授权披露"),
        ResearchStep("final", "answer", "后置综合", ("gather",)),
    ), ("核对来源",))
    handlers = {
        "retrieve": lambda *_: {"answer": "提前生成的无证据结论"},
        "answer": lambda *_: {"answer": "仍不能完成"},
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert "未取得可核验" in answer.content


def test_synthesis_failure_with_completed_evidence_returns_safe_partial_answer():
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索证据"),
        ResearchStep("final", "answer", "综合", ("gather",)),
    ), ("核对证据",))
    artifact = EvidenceArtifact.pdf("601288:2024-12-31:annual", "annual.pdf", 1, "已取得范围内披露")
    handlers = {
        "retrieve": lambda *_: {"artifacts": [artifact.to_dict()]},
        "answer": lambda *_: (_ for _ in ()).throw(ValueError("不可信的模型原始输出")),
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert "不可信的模型原始输出" not in answer.content
    assert "结构化综合未通过校验" in answer.content
    assert agent.last_run.status == "failed"
    assert agent.last_run.step_runs[-1].status == "failed"


def test_agent_blocks_a_verified_fact_claim_with_only_reference_grade_support():
    from webapp.chat_models import Fact

    fact = Fact(
        metric="revenue", value=120.0, unit="亿元", period="2024-12-31",
        period_kind="annual_cumulative", entity_scope="consolidated", company_code="601288",
        source_type="tool", evidence_ids=("tool:mcp:get_revenue",), verification="reference",
        as_of="2025-01-01", source_category="mcp",
    )
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索证据"),
        ResearchStep("final", "answer", "综合", ("gather",)),
    ), ("核对证据",))
    analysis = ResearchAnalysis((ResearchClaim(
        "unsupported-revenue", "营业收入已核实为 120 亿元。", "verified_fact",
        fact_ids=(fact.id,), status="supported",
    ),), (), "营业收入已核实。")
    handlers = {
        "retrieve": lambda *_: {"facts": [fact.to_dict()]},
        "answer": lambda *_: {"answer": "营业收入已核实为 120 亿元。", "analysis": analysis.to_dict()},
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert answer.verification_report.status == "blocked"
    assert "不能确认结论" in answer.content
    assert answer.research_run_id


def test_research_plan_without_answer_step_cannot_complete():
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索已授权披露"),
        ResearchStep("check", "verify", "核对来源与结论", ("gather",)),
    ), ("核对来源",))
    handlers = {
        "retrieve": lambda *_: {"artifacts": [{"source": "pdf", "report_id": "601288:2024-12-31:annual",
                                               "pdf_filename": "annual.pdf", "page": 1, "snippet": "披露"}]},
        "verify": lambda *_: {},
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "partial"
    assert "未形成可核验" in answer.content


def test_failed_research_prerequisite_cannot_complete_dependent_answer():
    plan = ResearchPlan("研究", _scope(), (
        ResearchStep("gather", "retrieve", "检索已授权披露"),
        ResearchStep("final", "answer", "后置综合", ("gather",)),
    ), ("核对来源",))
    handlers = {
        "retrieve": lambda *_: (_ for _ in ()).throw(ValueError("source unavailable")),
        "answer": lambda *_: {"answer": "不得执行的结论"},
    }
    agent = ResearchAgent(planner=FixedPlanPlanner(plan), executor=ResearchExecutor(handlers), verifier=PassedVerifier())

    answer = agent.run("研究农业银行", _scope(), IntentDecision("research_task"), _policy(),
                       stop_event=Event(), emit=lambda _: None)

    assert answer.status == "failed"
    assert "不得执行的结论" not in answer.content
