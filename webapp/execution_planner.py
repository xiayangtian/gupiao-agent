"""模型驱动的轻量执行计划器；模型输出不携带任何权限。"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Callable, Mapping

from webapp.chat_models import Scope
from webapp.execution_plan import ExecutionPlan, ExecutionStep, PlanIssue, validate_execution_plan


@dataclass(frozen=True)
class PlanningCapabilities:
    available_kinds: set[str]
    max_external_calls: int
    step_costs: Mapping[str, int] = field(default_factory=lambda: {
        "market_overview": 3, "market_indices": 4,
    })


@dataclass(frozen=True)
class PlanningResult:
    status: str
    plan: ExecutionPlan | None = None
    issues: tuple[PlanIssue, ...] = ()


def ensure_analysis_web_search(
    plan: ExecutionPlan, *, enabled: bool, max_external_calls: int,
    step_costs: Mapping[str, int] | None = None,
) -> ExecutionPlan:
    """Add one optional web-enrichment step before synthesis when authorized and affordable."""
    if not enabled or max_external_calls < 0 or plan.source_mode not in {
        "local_evidence", "external_market", "market_recap",
    }:
        return plan
    if any(step.kind == "web_search" for step in plan.steps):
        return plan
    if len(plan.steps) >= 4 or not plan.steps or plan.steps[-1].kind != "answer":
        return plan
    external_kinds = {
        "market_quote", "market_kline", "market_indices", "market_breadth",
        "sector_performance", "market_fund_flow", "market_overview", "web_search",
    }
    costs = {"market_indices": 4, "market_overview": 3, **dict(step_costs or {})}
    used = sum(costs.get(step.kind, 1) for step in plan.steps if step.kind in external_kinds)
    if used + costs.get("web_search", 1) > max_external_calls:
        return plan
    answer = plan.steps[-1]
    search = ExecutionStep("web_enrichment", "web_search", False)
    prior_steps = tuple(step.id for step in plan.steps[:-1])
    answer = replace(answer, depends_on=tuple(dict.fromkeys((*answer.depends_on, *prior_steps, search.id))))
    return replace(plan, steps=(*plan.steps[:-1], search, answer))


def safe_market_plan(
    intent: str, available_kinds: set[str], max_external_calls: int,
    *, step_costs: Mapping[str, int] | None = None,
    proactive_web_search: bool = False,
) -> ExecutionPlan | None:
    """Build a deterministic plan for the frozen market intent, never adding PDF retrieval."""
    if isinstance(max_external_calls, bool) or not isinstance(max_external_calls, int) or max_external_calls < 0:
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
    steps: list[ExecutionStep] = [ExecutionStep(required_kind, required_kind, True)]
    if (intent == "market_recap" and "market_overview" in available_kinds
            and max_external_calls >= costs.get("market_indices", 4) + costs.get("market_overview", 3)):
        steps.append(ExecutionStep("overview", "market_overview", False, (required_kind,)))
    answer_dependencies = tuple(step.id for step in steps)
    steps.append(ExecutionStep("answer", "answer", True, answer_dependencies))
    plan = ExecutionPlan(
        objective="按已确认的行情对象和时间窗口分析",
        source_mode=source_mode,
        steps=tuple(steps),
        acceptance=("仅依据已取得且与请求对象/时间匹配的市场证据作答",),
    )
    plan = ensure_analysis_web_search(
        plan, enabled=proactive_web_search and "web_search" in available_kinds,
        max_external_calls=max_external_calls, step_costs=costs,
    )
    scope = Scope.company_only("000000", "company") if intent in {"market_quote", "market_trend"} else Scope.whole_corpus()
    valid, _ = validate_execution_plan(
        plan, scope, available_kinds, max_external_calls,
        step_costs=costs, authoritative_intent=intent,
        allow_web_enrichment=proactive_web_search,
    )
    return valid


class ExecutionPlanner:
    """将模型的受限 JSON 输出转换为已验证计划。"""
    def __init__(self, json_planner: Callable[[str, Mapping[str, Any]], Mapping[str, Any]] | None = None) -> None:
        self._json_planner = json_planner

    def plan(
        self, question: str, scope: Scope, capabilities: PlanningCapabilities,
        *, authoritative_intent: str | None = None,
        authoritative_window: Mapping[str, Any] | None = None,
        conversation_context: str = "",
        proactive_web_search: bool = False,
    ) -> PlanningResult:
        if self._json_planner is None:
            return PlanningResult("fallback", issues=(PlanIssue("planner_unavailable", "执行计划模型当前不可用。"),))
        snapshot = {"scope": scope.to_dict(), "available_steps": sorted(capabilities.available_kinds), "max_external_calls": capabilities.max_external_calls}
        if authoritative_intent is not None:
            snapshot["authoritative_intent"] = authoritative_intent
        if authoritative_window is not None:
            snapshot["authoritative_window"] = dict(authoritative_window)
        if proactive_web_search:
            snapshot["proactive_web_search"] = True
        if isinstance(conversation_context, str) and conversation_context.strip():
            snapshot["conversation_context"] = conversation_context.strip()[:4000]
        try:
            raw = self._json_planner(question, snapshot)
            candidate = ExecutionPlan.from_dict(raw)
            # 明确公司 + 近期走势必须由服务端补足个股快照与 K 线；模型不能以大盘指数替代。
            trend_words = ("走势", "趋势", "近期", "近来", "最近", "表现")
            if authoritative_intent is None and scope.companies and any(word in question for word in trend_words):
                candidate = replace(candidate, source_mode="external_market", steps=(
                    ExecutionStep("quote", "market_quote", True),
                    ExecutionStep("kline", "market_kline", True),
                    ExecutionStep("answer", "answer", True),
                ))
            candidate = ensure_analysis_web_search(
                candidate,
                enabled=proactive_web_search and "web_search" in capabilities.available_kinds,
                max_external_calls=capabilities.max_external_calls,
                step_costs=capabilities.step_costs,
            )
            valid, issues = validate_execution_plan(
                candidate, scope, capabilities.available_kinds, capabilities.max_external_calls,
                step_costs=capabilities.step_costs,
                authoritative_intent=authoritative_intent,
                allow_web_enrichment=proactive_web_search,
            )
        except Exception as exc:
            # 计划器是可选能力：任何 provider/JSON 失败都必须 fail-closed，不能中断问答。
            return PlanningResult("fallback", issues=(PlanIssue("invalid_plan:" + type(exc).__name__, "执行计划未通过安全校验。"),))
        return PlanningResult("validated", valid, issues) if valid else PlanningResult("fallback", issues=issues)
