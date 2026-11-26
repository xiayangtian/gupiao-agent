"""Constrained answer generation and terminal projection nodes."""

from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage, convert_to_messages
from langgraph.config import get_stream_writer

from webapp.chat_answer_depth import analysis_task_instruction, answer_depth_instruction, is_brief_answer_requested, resolve_answer_depth
from webapp.chat_models import (
    AnswerRun, EvidenceArtifact, Fact, FactConflict, IntentDecision, Scope,
    ToolArtifact, ToolPolicy, VerificationReport,
)


_DIRECT_KNOWLEDGE_SYSTEM = (
    "你是金融分析助手。仅依据一般金融知识解释概念、分析方法和可能影响因素；"
    "本轮未检索外部来源，不得声称已检索或核实；不能核实当前行情、时事或公司财报，"
    "不得编造当前价格、涨跌、事件、公司指标或把一般知识写成某公司的事实。"
    "若问题要求这些事实，先明确说明缺少可核验数据，再给出不依赖该事实的一般分析框架。使用简体中文。"
)


def generate_direct_knowledge(state: dict[str, Any], *, model: Any) -> dict[str, Any]:
    """Generate only when the frozen route explicitly grants no-source knowledge mode."""
    if state.get("route") != "direct_knowledge" or state.get("source_mode") != "general_knowledge":
        return {"stage": "terminal", "answer_error_code": "route_not_migrated"}
    try:
        decision = IntentDecision.from_dict(state["intent_decision"])
        policy = ToolPolicy.from_dict(state["tool_policy"])
    except (KeyError, TypeError, ValueError):
        return {"stage": "terminal", "answer_error_code": "answer_generation_failed"}
    if (decision.needs_local_pdf or decision.needs_market_data or decision.needs_web
            or policy.allowed_tools):
        return {"stage": "terminal", "answer_error_code": "route_not_migrated"}

    budget = state.get("budget") or {}
    if budget.get("model_calls", 0) >= budget.get("max_model_calls", 0):
        return {"stage": "terminal", "answer_error_code": "answer_generation_failed"}
    updated_budget = dict(budget)
    updated_budget["model_calls"] = budget.get("model_calls", 0) + 1
    question = state["question"]
    system = _DIRECT_KNOWLEDGE_SYSTEM + "\n" + answer_depth_instruction(
        state.get("answer_depth") or resolve_answer_depth(question), brief_requested=is_brief_answer_requested(question),
        web_search_available=False,
    )
    system += "\n" + analysis_task_instruction(tuple(state.get("requested_tasks", ())))
    writer = get_stream_writer()
    writer({"event": "reasoning_stage", "data": {"stage": "answer", "message": "正在整理一般知识回答"}})
    parts: list[str] = []
    answer_length = 0
    try:
        messages = [SystemMessage(content=system), *convert_to_messages(state.get("history", [])), HumanMessage(content=question)]
        for chunk in model.stream(messages):
            content = getattr(chunk, "content", None)
            if not isinstance(content, str):
                continue
            if content:
                parts.append(content)
                answer_length += len(content)
                if answer_length > 20_000:
                    return {"stage": "terminal", "budget": updated_budget, "candidate_answer": "",
                            "answer_error_code": "answer_too_long"}
        answer = "".join(parts).strip()
    except Exception:
        return {"stage": "terminal", "budget": updated_budget, "candidate_answer": "",
                "answer_error_code": "answer_generation_failed"}
    if not answer:
        return {"stage": "terminal", "budget": updated_budget, "candidate_answer": "",
                "answer_error_code": "answer_empty"}
    return {"candidate_answer": answer, "answer_error_code": "", "budget": updated_budget, "stage": "verifying"}


def generate_rag_candidate(state: dict[str, Any], *, model: Any, rag_qa: Any) -> dict[str, Any]:
    """Generate from graph-owned scoped retrieval hits; never call RagQA.answer_stream."""
    if state.get("route") != "local_rag" or state.get("source_mode") != "local_evidence":
        return {"stage": "verifying", "answer_error_code": "route_not_migrated"}
    hits = state.get("retrieval_hits") or []
    if not hits or state.get("retrieval_degraded"):
        return {"stage": "verifying", "answer_error_code": "answer_empty"}
    try:
        scope = Scope.from_dict(state["scope"])
        selection = rag_qa.prepare_graph_messages(state["question"], scope, hits, history=state.get("history", []))
    except (KeyError, TypeError, ValueError):
        return {"stage": "verifying", "answer_error_code": "answer_generation_failed"}
    if selection.status != "ready":
        answer = "检索到的财报证据超出本轮上下文预算，未能可靠完成核验；请缩小问题范围后重试。"
        return {"stage": "verifying", "candidate_answer": answer, "answer_error_code": "",
                "retrieval_context_status": "budget_exceeded"}
    budget = state.get("budget") or {}
    if budget.get("model_calls", 0) >= budget.get("max_model_calls", 0):
        return {"stage": "verifying", "answer_error_code": "answer_generation_failed"}
    updated_budget = dict(budget)
    updated_budget["model_calls"] = budget.get("model_calls", 0) + 1
    from financial_report_fetcher.rag.qa import SYSTEM_PROMPT_TEMPLATE
    system = SYSTEM_PROMPT_TEMPLATE.format(context="") + "\n" + answer_depth_instruction(
        state.get("answer_depth") or resolve_answer_depth(state["question"]),
        brief_requested=is_brief_answer_requested(state["question"]),
        web_search_available=False,
    )
    system += "\n" + analysis_task_instruction(tuple(state.get("requested_tasks", ())))
    writer = get_stream_writer()
    writer({"event": "reasoning_stage", "data": {"stage": "answer", "message": "正在整理已检索的财报证据"}})
    parts: list[str] = []
    length = 0
    try:
        messages = [SystemMessage(content=system), *convert_to_messages(list(selection.messages))]
        for chunk in model.stream(messages):
            content = getattr(chunk, "content", None)
            if not isinstance(content, str) or not content:
                continue
            parts.append(content)
            length += len(content)
            if length > 20_000:
                return {"stage": "verifying", "budget": updated_budget, "candidate_answer": "",
                        "answer_error_code": "answer_too_long"}
    except Exception:
        # Discard any partial output: provider failure must never finalize half a sentence.
        return {"stage": "verifying", "budget": updated_budget, "candidate_answer": "",
                "answer_error_code": "answer_generation_failed"}
    answer = "".join(parts).strip()
    if not answer:
        return {"stage": "verifying", "budget": updated_budget, "candidate_answer": "",
                "answer_error_code": "answer_empty"}
    return {"stage": "verifying", "budget": updated_budget,
            "candidate_answer": answer, "answer_error_code": ""}


def emit_rag_fallback(state: dict[str, Any]) -> dict[str, Any]:
    """Explain why this run cannot answer from local report evidence; never invent a fallback."""
    status = state.get("retrieval_context_status")
    if status == "degraded" or state.get("retrieval_degraded"):
        answer = "本地财报检索暂时不可用，本轮未取得可核验的财报原文，无法给出公司披露结论。"
    elif status == "budget_exceeded":
        answer = "检索到的财报证据超出本轮上下文预算，未能可靠完成核验；请缩小问题范围后重试。"
    else:
        answer = "本地财报检索未找到与问题相关的片段，因此无法核验具体披露；可补充报告期或改用获授权来源查询。"
    get_stream_writer()({"event": "reasoning_stage", "data": {"stage": "answer", "message": "本轮未获得足够的本地财报证据"}})
    return {"candidate_answer": answer, "answer_error_code": "", "stage": "verifying"}


def finalize_direct_knowledge(state: dict[str, Any]) -> dict[str, Any]:
    """Persist an explicit unretrieved-knowledge AnswerRun, never fabricated evidence."""
    answer = state.get("candidate_answer")
    if not isinstance(answer, str) or not answer.strip() or state.get("answer_error_code"):
        code = state.get("answer_error_code") or "answer_empty"
        get_stream_writer()({"event": "error", "data": {"code": code}})
        return {"stage": "terminal"}
    try:
        scope = Scope.from_dict(state["scope"])
        intent = IntentDecision.from_dict(state["intent_decision"])
        policy = ToolPolicy.from_dict(state["tool_policy"])
        run = AnswerRun(
            content=answer,
            status="completed",
            scope=scope,
            intent_decision=intent,
            tool_policy=policy,
            retrieval_report_ids=(),
            id=state["run_id"],
            knowledge_basis="model_knowledge_unretrieved",
        )
    except (KeyError, TypeError, ValueError):
        get_stream_writer()({"event": "error", "data": {"code": "answer_generation_failed"}})
        return {"stage": "terminal"}
    get_stream_writer()({"event": "done", "data": {"answer": answer}})
    return {"answer_run": run.to_dict(), "stage": "terminal"}


def finalize_verified_answer(state: dict[str, Any]) -> dict[str, Any]:
    """Persist the candidate only after the graph verification node assigned its status."""
    code = state.get("answer_error_code") or ""
    answer = state.get("candidate_answer", "")
    if code or not isinstance(answer, str) or not answer.strip():
        get_stream_writer()({"event": "error", "data": {"code": code or "answer_empty"}})
        return {"stage": "terminal", "answer_status": "failed"}
    try:
        scope = Scope.from_dict(state["scope"])
        intent = IntentDecision.from_dict(state["intent_decision"])
        policy = ToolPolicy.from_dict(state["tool_policy"])
        report_raw = state.get("verification_report")
        report = VerificationReport.from_dict(report_raw) if report_raw else None
        facts = tuple(Fact.from_dict(item) for item in state.get("facts", ()))
        artifacts = tuple(EvidenceArtifact.from_dict(item) for item in state.get("evidence_artifacts", ()))
        tool_artifacts = tuple(ToolArtifact.from_dict(item) for item in state.get("tool_artifacts", ()))
        conflicts = tuple(FactConflict.from_dict(item) for item in state.get("conflicts", ()))
        status = state.get("answer_status")
        if status not in {"completed", "partial", "failed"} or report is None:
            raise ValueError("verified answer is missing its status or verification report")
        knowledge_basis = "model_knowledge_unretrieved" if state.get("source_mode") == "general_knowledge" else ""
        run = AnswerRun(
            content=answer, status=status, scope=scope, facts=facts, conflicts=conflicts,
            intent_decision=intent, tool_policy=policy, verification_report=report,
            artifacts=artifacts, tool_artifacts=tool_artifacts,
            retrieval_report_ids=tuple(state.get("retrieval_report_ids", ())),
            id=state["run_id"], knowledge_basis=knowledge_basis,
        )
    except (KeyError, TypeError, ValueError):
        get_stream_writer()({"event": "error", "data": {"code": "answer_generation_failed"}})
        return {"stage": "terminal", "answer_status": "failed"}
    get_stream_writer()({"event": "done", "data": {"answer": answer, "status": status}})
    return {"answer_run": run.to_dict(), "stage": "terminal"}


def emit_clarification(state: dict[str, Any]) -> dict[str, Any]:
    message = state.get("clarification_message") or "请补充问题所需的公司或查询范围后再继续。"
    options = state.get("clarification_options") or []
    writer = get_stream_writer()
    writer({"event": "clarification", "data": {"message": message, "options": options}})
    writer({"event": "delta", "data": {"content": message}})
    writer({"event": "done", "data": {
        "answer": message, "clarification": True, "clarification_options": options,
    }})
    return {"candidate_answer": message, "stage": "terminal"}


def emit_unavailable_route(_state: dict[str, Any]) -> dict[str, Any]:
    get_stream_writer()({"event": "error", "data": {"code": "route_not_migrated"}})
    return {"stage": "terminal", "answer_error_code": "route_not_migrated"}
