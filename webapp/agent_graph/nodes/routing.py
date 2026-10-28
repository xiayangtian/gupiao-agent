"""Deterministic route node over the validated graph state."""

from typing import Any

from webapp.agent_graph.routing import resolve_agent_route


def route_frozen_request(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "route": resolve_agent_route(
            intent_decision=state.get("intent_decision"),
            tool_policy=state.get("tool_policy"),
            scope=state.get("scope"),
            source_mode=state.get("source_mode"),
        ),
    }
