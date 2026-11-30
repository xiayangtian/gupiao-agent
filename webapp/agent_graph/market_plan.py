"""Deterministic, server-owned market plan contract used by the market graph."""
from __future__ import annotations

from dataclasses import replace
from typing import Mapping

from webapp.chat_models import Scope
from webapp.execution_plan import ExecutionPlan, ExecutionStep, validate_execution_plan


def build_market_plan(
    intent: str,
    scope: Scope,
    available_kinds: set[str],
    max_external_calls: int,
    *,
    step_costs: Mapping[str, int] | None = None,
    proactive_web_search: bool = False,
) -> ExecutionPlan | None:
    """Build the only supported market plan from frozen server authority.

    The endpoint may precompute this pure plan to preserve the existing SSE
    `execution_plan` event order. The graph independently rebuilds and validates
    it before any source node can execute; no model-authored market plan is used.
    """
    if (isinstance(max_external_calls, bool) or not isinstance(max_external_calls, int)
            or max_external_calls < 0 or not isinstance(scope, Scope)
            or not isinstance(available_kinds, set)):
        return None
    costs = {"market_indices": 4, "market_overview": 3, **dict(step_costs or {})}
    contracts = {
        "market_quote": ("external_market", "market_quote"),
        "market_trend": ("external_market", "market_kline"),
        "market_recap": ("market_recap", "market_indices"),
    }
    contract = contracts.get(intent)
    if contract is None:
        return None
    source_mode, required_kind = contract
    if required_kind not in available_kinds:
        return None

    steps = [ExecutionStep(required_kind, required_kind, True)]
    if (intent == "market_recap" and "market_overview" in available_kinds
            and max_external_calls >= costs.get("market_indices", 4) + costs.get("market_overview", 3)):
        steps.append(ExecutionStep("overview", "market_overview", False, (required_kind,)))
    answer = ExecutionStep("answer", "answer", True, tuple(step.id for step in steps))
    steps.append(answer)

    if proactive_web_search and "web_search" in available_kinds:
        external_kinds = {
            "market_quote", "market_kline", "market_indices", "market_overview", "web_search",
        }
        used = sum(costs.get(step.kind, 1) for step in steps if step.kind in external_kinds)
        if used + costs.get("web_search", 1) <= max_external_calls:
            search = ExecutionStep("web_enrichment", "web_search", False)
            steps[-1] = replace(answer, depends_on=tuple(dict.fromkeys((*answer.depends_on, search.id))))
            steps.insert(0 if intent == "market_recap" else len(steps) - 1, search)

    plan = ExecutionPlan(
        objective="按已确认的行情对象和时间窗口分析", source_mode=source_mode,
        steps=tuple(steps), acceptance=("仅依据已取得且与请求对象/时间匹配的市场证据作答",),
    )
    valid, issues = validate_execution_plan(
        plan, scope, available_kinds, max_external_calls,
        step_costs=costs, authoritative_intent=intent,
        allow_web_enrichment=proactive_web_search,
    )
    return valid if valid is not None and not issues else None
