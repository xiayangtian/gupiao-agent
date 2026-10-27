"""Graph construction entry point.

Stage A exposes a deterministic smoke graph only. User-facing production routes
remain on the existing executor until their domain graphs pass later stage gates.
"""

from __future__ import annotations

from typing import Any

from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph

from webapp.agent_graph.state import AgentGraphState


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


def build_agent_graph(*, checkpointer: Any, model: Any, services: Any, nodes: dict[str, Any] | None = None):
    """Build the current migration smoke graph with the required durable saver."""
    if checkpointer is None:
        raise ValueError("a persistent graph checkpointer is required")
    if checkpointer.__class__.__module__.startswith("langgraph.checkpoint.memory"):
        raise ValueError("in-memory checkpointers are not allowed for the web Agent runtime")
    node_map = nodes or {"capture_input": _capture_input, "finish_smoke": _finish_smoke}
    builder = StateGraph(AgentGraphState)
    builder.add_node("capture_input", node_map["capture_input"])
    builder.add_node("finish_smoke", node_map["finish_smoke"])
    builder.add_edge(START, "capture_input")
    builder.add_edge("capture_input", "finish_smoke")
    builder.add_edge("finish_smoke", END)
    return builder.compile(checkpointer=checkpointer)
