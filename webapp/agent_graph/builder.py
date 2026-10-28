"""Graph construction entry point.

User-facing graph builders are introduced stage by stage. Server routing must
keep each domain on its legacy path or fail closed until that domain passes its gate.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from webapp.agent_graph.state import AgentGraphState
from webapp.agent_graph.nodes.retrieval import retrieve_rag_context
from webapp.agent_graph.nodes.routing import route_frozen_request
from webapp.agent_graph.nodes.intake import freeze_context
from webapp.agent_graph.nodes.generation import (
    emit_clarification,
    emit_unavailable_route,
    emit_rag_fallback,
    finalize_verified_answer,
    generate_direct_knowledge,
    generate_rag_candidate,
)
from webapp.agent_graph.nodes.tools import dispatch_tools, generate_with_tools
from webapp.agent_graph.nodes.verification import verify_answer_candidate
from webapp.agent_graph.nodes.market import (
    execute_next_market_step, finish_market_sources, next_market_node, synthesize_market_answer,
    validate_market_request, verify_market_answer,
)
from webapp.agent_graph.tools import ControlledToolRegistry


def _require_checkpointer(checkpointer: Any) -> None:
    if checkpointer is None:
        raise ValueError("a persistent graph checkpointer is required")
    if checkpointer.__class__.__module__.startswith("langgraph.checkpoint.memory"):
        raise ValueError("in-memory checkpointers are not allowed for the web Agent runtime")


def _service(services: Any, name: str, default: Any = None) -> Any:
    if isinstance(services, Mapping):
        return services.get(name, default)
    return getattr(services, name, default)


def _capture_input(state: AgentGraphState) -> dict[str, Any]:
    get_stream_writer()({
        "event": "reasoning_stage",
        "data": {"stage": "planning", "message": "Preparing the LangGraph runtime."},
    })
    return {"stage": "running"}


def _finish_smoke(state: AgentGraphState) -> dict[str, Any]:
    get_stream_writer()({
        "event": "done",
        "data": {"answer": "Synthetic LangGraph runtime completed."},
    })
    return {"stage": "terminal"}


def build_routing_graph(*, checkpointer: Any):
    """Build the deterministic route-only graph used by contract tests and routing."""
    _require_checkpointer(checkpointer)
    builder = StateGraph(AgentGraphState)
    builder.add_node("freeze_context", freeze_context)
    builder.add_node("route", route_frozen_request)
    builder.add_edge(START, "freeze_context")
    builder.add_edge("freeze_context", "route")
    builder.add_edge("route", END)
    return builder.compile(checkpointer=checkpointer)


def build_general_chat_graph(*, checkpointer: Any, model: Any, services: Any):
    """Build frozen routing, clarification, RAG, direct-knowledge, and web paths.

    The market subgraph has a dedicated builder and is routed by the server only
    behind its Stage C gate; research remains on its legacy handler until Stage D.
    """
    _require_checkpointer(checkpointer)
    builder = StateGraph(AgentGraphState)
    builder.add_node("freeze_context", freeze_context)
    builder.add_node("route", route_frozen_request)
    rag_qa = _service(services, "rag_qa")
    tool_registry = _service(services, "tool_registry")
    builder.add_node("direct_knowledge", lambda state: generate_direct_knowledge(state, model=model))
    builder.add_node("web_agent", lambda state: generate_with_tools(state, model=model, registry=tool_registry))
    builder.add_node("dispatch_tools", lambda state: dispatch_tools(state, registry=tool_registry))
    builder.add_node("retrieve_rag", lambda state: retrieve_rag_context(
        rag_qa,
        question=state["question"],
        scope=state["scope"],
        priority_report_id=state.get("priority_report_id"),
    ))
    builder.add_node("rag_candidate", lambda state: generate_rag_candidate(state, model=model, rag_qa=rag_qa))
    builder.add_node("rag_fallback", emit_rag_fallback)
    builder.add_node("verify_answer", lambda state: verify_answer_candidate(state, services=services))
    builder.add_node("finalize_answer", finalize_verified_answer)
    builder.add_node("clarification", emit_clarification)
    builder.add_node("route_unavailable", emit_unavailable_route)
    builder.add_edge(START, "freeze_context")
    builder.add_edge("freeze_context", "route")
    builder.add_conditional_edges("route", lambda state: state.get("route") or "blocked", {
        "direct_knowledge": "direct_knowledge",
        "clarification": "clarification",
        "local_rag": "retrieve_rag" if rag_qa is not None else "route_unavailable",
        "general_web": "web_agent" if isinstance(tool_registry, ControlledToolRegistry) else "route_unavailable",
        "market_graph": "route_unavailable",
        "legacy_market": "route_unavailable",
        "legacy_research": "route_unavailable",
        "blocked": "route_unavailable",
    })
    builder.add_edge("direct_knowledge", "verify_answer")
    builder.add_conditional_edges("web_agent", lambda state: (
        "dispatch" if state.get("pending_tool_calls") else "verify"
    ), {"dispatch": "dispatch_tools", "verify": "verify_answer"})
    builder.add_conditional_edges("dispatch_tools", lambda state: (
        "agent" if not state.get("answer_error_code") else "verify"
    ), {"agent": "web_agent", "verify": "verify_answer"})
    builder.add_conditional_edges("retrieve_rag", lambda state: (
        "generate" if state.get("retrieval_context_status") == "ready" and state.get("retrieval_hits")
        else "fallback"
    ), {"generate": "rag_candidate", "fallback": "rag_fallback"})
    builder.add_edge("rag_candidate", "verify_answer")
    builder.add_edge("rag_fallback", "verify_answer")
    builder.add_edge("verify_answer", "finalize_answer")
    builder.add_edge("finalize_answer", END)
    builder.add_edge("clarification", END)
    builder.add_edge("route_unavailable", END)
    return builder.compile(checkpointer=checkpointer)


def build_market_graph(*, checkpointer: Any, services: Any):
    """Build a checkpointed market-source subgraph over frozen server contracts."""
    _require_checkpointer(checkpointer)
    builder = StateGraph(AgentGraphState)
    builder.add_node("validate_market", lambda state: validate_market_request(state, services=services))
    builder.add_node("execute_market_step", lambda state: execute_next_market_step(state, services=services))
    builder.add_node("finish_market_sources", finish_market_sources)
    builder.add_node("synthesize_market", lambda state: synthesize_market_answer(state, services=services))
    builder.add_node("verify_market", lambda state: verify_market_answer(state, services=services))
    builder.add_edge(START, "validate_market")
    builder.add_conditional_edges("validate_market", lambda state: (
        "execute" if state.get("route") == "market_graph" and not state.get("market_error_code") else "end"
    ), {"execute": "execute_market_step", "end": END})
    builder.add_conditional_edges("execute_market_step", lambda state: (
        "stop" if state.get("stage") == "terminal" else
        "execute" if next_market_node(state) == "execute" else
        "synthesize" if callable(_service(services, "market_synthesizer"))
        and callable(_service(services, "market_verifier")) else "finish"
    ), {
        "execute": "execute_market_step", "synthesize": "synthesize_market",
        "finish": "finish_market_sources", "stop": END,
    })
    builder.add_edge("synthesize_market", "verify_market")
    builder.add_edge("verify_market", END)
    builder.add_edge("finish_market_sources", END)
    return builder.compile(checkpointer=checkpointer)


def build_tool_agent_graph(*, checkpointer: Any, model: Any, tool_registry: ControlledToolRegistry):
    """Build the bounded LangGraph agent → dispatch → agent tool loop."""
    _require_checkpointer(checkpointer)
    if not isinstance(tool_registry, ControlledToolRegistry):
        raise ValueError("a controlled tool registry is required")
    builder = StateGraph(AgentGraphState)
    builder.add_node("agent", lambda state: generate_with_tools(state, model=model, registry=tool_registry))
    builder.add_node("dispatch_tools", lambda state: dispatch_tools(state, registry=tool_registry))
    builder.add_edge(START, "agent")
    builder.add_conditional_edges("agent", lambda state: (
        "dispatch" if state.get("pending_tool_calls") else "end"
    ), {"dispatch": "dispatch_tools", "end": END})
    builder.add_edge("dispatch_tools", "agent")
    return builder.compile(checkpointer=checkpointer)


def build_rag_retrieval_graph(*, checkpointer: Any, rag_qa: Any):
    """Build a retrieval-only graph for bounded evidence and contract tests."""
    _require_checkpointer(checkpointer)
    builder = StateGraph(AgentGraphState)
    builder.add_node("freeze_context", freeze_context)
    builder.add_node("retrieve", lambda state: retrieve_rag_context(
        rag_qa,
        question=state["question"],
        scope=state["scope"],
        priority_report_id=state.get("priority_report_id"),
    ))
    builder.add_edge(START, "freeze_context")
    builder.add_edge("freeze_context", "retrieve")
    builder.add_edge("retrieve", END)
    return builder.compile(checkpointer=checkpointer)


def build_agent_graph(*, checkpointer: Any, model: Any, services: Any, nodes: dict[str, Any] | None = None):
    """Build the current migration smoke graph with the required durable saver."""
    _require_checkpointer(checkpointer)
    node_map = nodes or {"capture_input": _capture_input, "finish_smoke": _finish_smoke}
    builder = StateGraph(AgentGraphState)
    builder.add_node("capture_input", node_map["capture_input"])
    builder.add_node("finish_smoke", node_map["finish_smoke"])
    builder.add_edge(START, "capture_input")
    builder.add_edge("capture_input", "finish_smoke")
    builder.add_edge("finish_smoke", END)
    return builder.compile(checkpointer=checkpointer)
