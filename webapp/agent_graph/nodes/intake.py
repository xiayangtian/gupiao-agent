"""Server-owned intake adapter and immutable context-freeze graph node."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from langgraph.config import get_stream_writer

from webapp.agent_graph.state import AgentGraphState, validate_graph_input
from webapp.chat_models import IntentDecision, Scope, ToolPolicy


def prepare_agent_graph_state(
    *,
    session_id: str,
    run_id: str,
    question: str,
    scope: Scope | None,
    intent_decision: IntentDecision,
    tool_policy: ToolPolicy,
    source_mode: str,
    budget: Mapping[str, int],
    priority_report_id: str | None = None,
    clarification_message: str = "",
    clarification_options: list[str] | None = None,
    history: Sequence[Mapping[str, Any]] | None = None,
    requested_tasks: Sequence[str] = (),
) -> AgentGraphState:
    """Serialize only resolver-produced domain contracts into checkpoint state."""
    if scope is not None and not isinstance(scope, Scope):
        raise ValueError("scope must be a server-validated Scope or null")
    if not isinstance(intent_decision, IntentDecision):
        raise ValueError("intent_decision must be a server-validated IntentDecision")
    if not isinstance(tool_policy, ToolPolicy):
        raise ValueError("tool_policy must be a server-validated ToolPolicy")
    if tool_policy.intent != intent_decision.intent:
        raise ValueError("tool policy intent does not match the frozen intent")
    if priority_report_id is not None:
        if scope is None or (scope.mode != "whole_corpus" and priority_report_id not in scope.report_ids):
            raise ValueError("priority report ID exceeds the frozen scope")
    state: dict[str, Any] = {
        "state_version": 1,
        "session_id": session_id,
        "run_id": run_id,
        "question": question,
        "scope": scope.to_dict() if scope is not None else None,
        "intent_decision": intent_decision.to_dict(),
        "tool_policy": tool_policy.to_dict(),
        "source_mode": source_mode,
        "priority_report_id": priority_report_id,
        "budget": dict(budget),
        "stage": "created",
        "events": [],
        "answer_run": None,
        "clarification_message": clarification_message,
        "clarification_options": list(clarification_options or []),
        "history": [
            {"role": item["role"], "content": item["content"][-4_000:]}
            for item in list(history or [])[-20:]
            if isinstance(item, Mapping) and item.get("role") in {"user", "assistant"}
            and isinstance(item.get("content"), str) and item.get("content", "").strip()
        ],
        "requested_tasks": list(requested_tasks),
    }
    return validate_graph_input(state)


def freeze_context(state: AgentGraphState) -> dict[str, Any]:
    """Mark validated request context as frozen without changing its authority fields."""
    writer = get_stream_writer()
    writer({"event": "reasoning_stage", "data": {"stage": "planning", "message": "已冻结本轮问答范围与来源策略"}})
    return {"stage": "planning"}
