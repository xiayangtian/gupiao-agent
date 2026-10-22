"""M3 planner → executor → verifier orchestration without free-form multi-agent delegation."""
from __future__ import annotations

from threading import Event
from typing import Any, Callable

from webapp.chat_models import (
    AnswerRun, EvidenceArtifact, Fact, FactConflict, IntentDecision, Scope, ToolPolicy,
    VerificationIssue, VerificationReport,
)
from webapp.chat_verifier import BLOCKED_ANSWER_NOTICE, ClaimVerifier, should_enforce_answer_verification
from webapp.research_executor import ResearchExecutor
from webapp.research_models import ResearchRun
from webapp.research_synthesis import validate_research_claims
from webapp.research_planner import ResearchPlanner


def research_run_public_summary(run: ResearchRun) -> dict[str, Any]:
    """Expose progress metadata without full evidence, claims, analysis or failure details."""
    labels = {step.id: step.label for step in run.plan.steps}
    kinds = {step.id: step.kind for step in run.plan.steps}
    return {
        "id": run.id,
        "status": run.status,
        "resume_from_step_id": run.resume_from_step_id,
        "plan": {"steps": [
            {"id": step.id, "kind": step.kind, "label": step.label}
            for step in run.plan.steps
        ]},
        "step_runs": [
            {
                "step_id": step.step_id,
                "status": step.status,
                "label": labels.get(step.step_id, "研究步骤"),
                "evidence_count": len(step.artifacts) + len(step.facts),
                "result_summary": (
                    step.result_summary[:500]
                    if run.status == "completed" and kinds.get(step.step_id) == "answer" and step.analysis is not None
                    else ""
                ),
            }
            for step in run.step_runs
        ],
    }


class ResearchAgent:
    def __init__(self, *, planner: ResearchPlanner | None = None, executor: ResearchExecutor | None = None,
                 verifier: Any | None = None, persist: Callable[[ResearchRun], None] | None = None,
                 normal_answer: Callable[..., str] | None = None) -> None:
        self.planner = planner or ResearchPlanner()
        self.executor = executor or ResearchExecutor(persist=persist)
        # The executor owns every step transition, so it must use the same
        # persistence callback as the final orchestrator record.
        if persist is not None and self.executor.persist is None:
            self.executor.persist = persist
        self.verifier = verifier or ClaimVerifier()
        self.persist = persist
        self.normal_answer = normal_answer or (lambda question, *_args: "请基于本地可核验披露回答。")
        self.last_run: ResearchRun | None = None

    def run(self, question: str, scope: Scope, intent: IntentDecision, policy: ToolPolicy, *, stop_event: Event,
            emit: Callable[[dict[str, Any]], None]) -> AnswerRun:
        plan = self.planner.plan(question, scope, intent, policy)
        if plan is None:
            missing = self.planner.last_awaiting_input
            if missing:
                emit({"type": "research_blocked", "reason": missing})
                return AnswerRun(content=missing, status="partial", scope=scope, intent_decision=intent, tool_policy=policy)
            return AnswerRun(content=self.normal_answer(question, scope, intent, policy), status="completed", scope=scope,
                             intent_decision=intent, tool_policy=policy)
        emit({"type": "research_plan", "plan": plan.to_dict()})
        return self._execute(ResearchRun.new(plan), scope, intent, policy, stop_event, emit)

    def resume(self, research_run: ResearchRun, *, stop_event: Event, emit: Callable[[dict[str, Any]], None],
               intent: IntentDecision | None = None, policy: ToolPolicy | None = None) -> AnswerRun:
        """Resume an incomplete run while re-persisting its original intent and policy.

        The orchestration layer has no other authority source for a resumed run, so
        both must be passed through: otherwise the resumed AnswerRun loses the frozen
        policy and the next resume cannot recover it any more.
        """
        emit({"type": "research_plan", "plan": research_run.plan.to_dict(), "resumed": True})
        return self._execute(research_run, research_run.plan.scope, intent, policy, stop_event, emit, resume=True)

    def _execute(self, run: ResearchRun, scope: Scope, intent: IntentDecision | None, policy: ToolPolicy | None,
                 stop_event: Event, emit: Callable[[dict[str, Any]], None], resume: bool = False) -> AnswerRun:
        blocked = False

        def relay(event: dict[str, Any]) -> None:
            nonlocal blocked
            kind = event.get("type")
            if kind in {"research_step_started", "research_step_completed", "research_step_failed"}:
                emit(event)
            elif kind == "research_step_stopped":
                blocked = True
                emit({"type": "research_blocked", "reason": event.get("reason", "研究已停止")})
        emit({"type": "research_running", "status": "running"})
        executed = self.executor.resume(run, stop_event=stop_event, emit=relay) if resume else self.executor.execute(run, stop_event=stop_event, emit=relay)
        artifacts, facts, conflicts = self._evidence(executed)
        # 计划步骤 id 由模型定义，结论必须按 kind 取，不能硬编码 "answer"。
        content = executed.result_of_kind("answer")
        answer_step = next((
            step_run for step in executed.plan.steps if step.kind == "answer"
            for step_run in executed.step_runs if step_run.step_id == step.id and step_run.status == "completed"
        ), None)
        analysis = answer_step.analysis if answer_step else None
        verification = None
        if executed.status == "verifying" and not (artifacts or facts):
            executed = executed.transition("partial")
            content = "未取得可核验的范围内来源，研究不能完成。"
            emit({"type": "research_blocked", "reason": "未取得可核验的范围内来源。"})
        elif executed.status == "verifying":
            if not content:
                executed = executed.transition("partial")
                content = "已取得部分来源，但未形成可核验的研究结论。"
                emit({"type": "research_blocked", "reason": "未形成可核验的研究结论。"})
            elif analysis is None:
                verification = VerificationReport("blocked", issues=(VerificationIssue(
                    "research_analysis_missing", "error", "研究综合缺少结构化主张与证据引用。",
                ),))
                executed = executed.transition("partial")
                content = "已取得部分来源，但研究综合缺少可核验的结构化主张，不能确认结论。"
                emit({"type": "research_blocked", "reason": "研究综合缺少结构化主张与证据引用。"})
            else:
                claim_validation = validate_research_claims(
                    analysis.claims, scope=scope, facts=facts, artifacts=artifacts,
                )
                if claim_validation.status == "blocked":
                    verification = VerificationReport("blocked", issues=(VerificationIssue(
                        "research_claims_blocked", "error", "研究主张未通过证据引用与范围校验。",
                    ),))
                    executed = executed.transition("partial")
                    content = "已取得部分来源，但研究主张未通过证据引用与范围校验，不能确认结论。"
                    emit({"type": "research_blocked", "reason": "研究主张未通过证据引用与范围校验。"})
                else:
                    verification = self.verifier.verify(content, scope, facts, artifacts, conflicts)
                    incomplete = (
                        verification.status != "passed"
                        or claim_validation.status != "passed"
                        or bool(analysis.open_gaps)
                    )
                    if incomplete and verification.status == "passed":
                        verification = VerificationReport("partial", issues=(VerificationIssue(
                            "research_analysis_incomplete", "warning", "研究分析保留未解决项或未完全支持的主张。",
                        ),), supported_fact_ids=verification.supported_fact_ids)
                    executed = executed.transition("partial" if incomplete else "completed")
                    if should_enforce_answer_verification(
                        verification, has_authorized_evidence=bool(facts or artifacts),
                    ):
                        content = BLOCKED_ANSWER_NOTICE
        if not content:
            content = "研究未完成；请根据步骤状态补充来源或重试。"
        failed_answer_step = next((
            step_run for step in executed.plan.steps if step.kind == "answer"
            for step_run in executed.step_runs if step_run.step_id == step.id and step_run.status == "failed"
        ), None)
        synthesis_blocked = bool(failed_answer_step and (artifacts or facts))
        if synthesis_blocked:
            content = "已取得范围内来源，但结构化综合未通过校验，当前不能给出最终结论。"
            emit({"type": "research_blocked", "reason": "结构化综合未通过校验，来源已保留，可安全重试。"})
        if executed.status == "failed" and not blocked and not synthesis_blocked:
            # 失败步骤已经写入可恢复的持久化产物，这里把业务阻塞原因送入公开流。
            emit({"type": "research_blocked", "reason": "有研究步骤未完成，可继续研究或重新生成。"})
        self.last_run = executed
        if self.persist:
            self.persist(executed)
        status = "partial" if synthesis_blocked else {
            "completed": "completed", "partial": "partial", "stopped": "stopped", "failed": "failed",
        }.get(executed.status, "partial")
        answer = AnswerRun(content=content, status=status, scope=scope, facts=facts, conflicts=conflicts,
                           artifacts=artifacts, intent_decision=intent, tool_policy=policy,
                           verification_report=verification, research_run_id=executed.id,
                           research_summary={"status": executed.status, "resume_from_step_id": executed.resume_from_step_id})
        emit({"type": "research_done", "run": research_run_public_summary(executed), "status": status})
        return answer

    @staticmethod
    def _evidence(run: ResearchRun) -> tuple[tuple[EvidenceArtifact, ...], tuple[Fact, ...], tuple[FactConflict, ...]]:
        artifacts: list[EvidenceArtifact] = []
        facts: list[Fact] = []
        conflicts: list[FactConflict] = []
        for step in run.step_runs:
            for raw in step.artifacts:
                try:
                    artifacts.append(EvidenceArtifact.from_dict(raw))
                except ValueError:
                    continue
            for raw in step.facts:
                try:
                    facts.append(Fact.from_dict(raw))
                except ValueError:
                    continue
            for raw in step.conflicts:
                try:
                    conflicts.append(FactConflict.from_dict(raw))
                except ValueError:
                    continue
        return tuple(artifacts), tuple(facts), tuple(conflicts)
