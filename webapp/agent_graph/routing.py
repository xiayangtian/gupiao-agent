"""Deterministic, fail-closed routing over server-frozen request contracts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Literal

from webapp.chat_models import IntentDecision, Scope, ToolPolicy

GraphRoute = Literal[
    "clarification", "direct_knowledge", "local_rag", "general_web",
    "market_graph", "legacy_market", "legacy_research", "blocked",
]

_VALID_SOURCE_MODES = frozenset({
    "general_knowledge", "local_evidence", "external_market", "market_recap",
    "general_web", "mixed", "conversation_context",
})


def _decode_contracts(
    intent_decision: object, tool_policy: object, scope: object,
) -> tuple[IntentDecision, ToolPolicy, Scope] | None:
    if not isinstance(intent_decision, Mapping) or not isinstance(tool_policy, Mapping) or not isinstance(scope, Mapping):
        return None
    try:
        intent = IntentDecision.from_dict(intent_decision)
        policy = ToolPolicy.from_dict(tool_policy)
        frozen_scope = Scope.from_dict(scope)
    except (TypeError, ValueError):
        return None
    # Domain parsers preserve historic defaults; graph routing must reject rather than
    # silently turn malformed/missing fields into a different authority contract.
    if intent.to_dict() != dict(intent_decision) or policy.to_dict() != dict(tool_policy):
        return None
    return intent, policy, frozen_scope


def resolve_agent_route(
    *, intent_decision: object, tool_policy: object, scope: object,
    source_mode: object,
) -> GraphRoute:
    """Select one graph/legacy path; invalid contracts never widen authority."""
    if scope is None:
        return "clarification"
    contracts = _decode_contracts(intent_decision, tool_policy, scope)
    if contracts is None or not isinstance(source_mode, str) or source_mode not in _VALID_SOURCE_MODES:
        return "blocked"
    intent, policy, frozen_scope = contracts
    if intent.intent != policy.intent:
        return "blocked"

    if intent.intent == "research_task":
        return "legacy_research"
    if intent.intent == "realtime_market":
        if (not intent.needs_market_data or intent.needs_local_pdf
                or source_mode not in {"external_market", "market_recap"}
                or not frozen_scope.source_policy.market_data
                or not policy.source_policy.market_data):
            return "blocked"
        if intent.needs_web and (
            not frozen_scope.source_policy.web or not policy.source_policy.web
            or "web_search" not in policy.allowed_tools
        ):
            return "blocked"
        return "market_graph"

    if source_mode == "general_knowledge":
        if (intent.needs_local_pdf or intent.needs_market_data or intent.needs_web
                or policy.allowed_tools):
            return "blocked"
        return "direct_knowledge"

    if intent.needs_web:
        if (intent.needs_local_pdf or intent.needs_market_data
                or source_mode != "general_web"
                or not frozen_scope.source_policy.web
                or not policy.source_policy.web
                or "web_search" not in policy.allowed_tools):
            return "blocked"
        return "general_web"

    if intent.needs_local_pdf:
        if (source_mode not in {"local_evidence", "mixed"}
                or not frozen_scope.source_policy.local_pdf
                or not policy.source_policy.local_pdf):
            return "blocked"
        return "local_rag"

    if intent.needs_market_data:
        return "blocked"
    return "blocked"
