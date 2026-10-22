"""受限智能问答执行计划的不可变契约与服务端校验。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

from webapp.chat_models import Scope

StepKind = Literal["retrieve", "market_quote", "market_kline", "market_indices", "market_breadth", "sector_performance", "market_fund_flow", "market_overview", "web_search", "answer"]
SourceMode = Literal["local_evidence", "external_market", "market_recap", "general_web", "general_knowledge", "mixed", "conversation_context"]

_STEP_KINDS = frozenset(("retrieve", "market_quote", "market_kline", "market_indices", "market_breadth", "sector_performance", "market_fund_flow", "market_overview", "web_search", "answer"))
_SOURCE_MODES = frozenset(("local_evidence", "external_market", "market_recap", "general_web", "general_knowledge", "mixed", "conversation_context"))


@dataclass(frozen=True)
class PlanIssue:
    code: str
    message: str


@dataclass(frozen=True)
class ExecutionStep:
    id: str
    kind: StepKind
    required: bool = False
    depends_on: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExecutionStep":
        if not isinstance(data, Mapping):
            raise ValueError("execution step must be an object")
        unknown = set(data) - {"id", "kind", "required", "depends_on"}
        if unknown:
            raise ValueError("unsupported execution step fields")
        step_id, kind = data.get("id"), data.get("kind")
        if not isinstance(step_id, str) or not step_id.strip():
            raise ValueError("execution step id must be non-empty")
        if kind not in _STEP_KINDS:
            raise ValueError("unsupported execution step")
        required = data.get("required", False)
        depends_on = data.get("depends_on", [])
        if not isinstance(required, bool) or not isinstance(depends_on, (list, tuple)) or not all(isinstance(v, str) and v for v in depends_on):
            raise ValueError("invalid execution step fields")
        return cls(step_id, kind, required, tuple(depends_on))


@dataclass(frozen=True)
class ExecutionPlan:
    objective: str
    source_mode: SourceMode
    steps: tuple[ExecutionStep, ...]
    acceptance: tuple[str, ...]
    search_query: str = ""

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ExecutionPlan":
        if not isinstance(data, Mapping):
            raise ValueError("execution plan must be an object")
        unknown = set(data) - {"objective", "source_mode", "steps", "acceptance", "search_query"}
        if unknown:
            raise ValueError("unsupported execution plan fields")
        objective, source_mode = data.get("objective"), data.get("source_mode")
        steps, acceptance = data.get("steps"), data.get("acceptance")
        search_query = data.get("search_query", "")
        if not isinstance(search_query, str) or len(search_query) > 300 or any(ord(char) < 32 and char not in "\t\n" for char in search_query):
            raise ValueError("search_query must be a bounded plain-text string")
        if not isinstance(objective, str) or not objective.strip():
            raise ValueError("execution objective must be non-empty")
        if source_mode not in _SOURCE_MODES:
            raise ValueError("unsupported execution source mode")
        if not isinstance(steps, (list, tuple)) or not isinstance(acceptance, (list, tuple)):
            raise ValueError("execution plan steps and acceptance must be arrays")
        if not acceptance or not all(isinstance(item, str) and item.strip() for item in acceptance):
            raise ValueError("execution plan acceptance must be non-empty strings")
        return cls(objective.strip(), source_mode, tuple(ExecutionStep.from_dict(item) for item in steps),
                   tuple(acceptance), " ".join(search_query.split()))


def validate_execution_plan(
    plan: ExecutionPlan, scope: Scope, available_kinds: set[str], max_external_calls: int,
    *, step_costs: Mapping[str, int] | None = None,
    authoritative_intent: str | None = None,
    allow_web_enrichment: bool = False,
) -> tuple[ExecutionPlan | None, tuple[PlanIssue, ...]]:
    """校验计划只使用服务端意图、可用来源、真实调用成本及有序依赖。"""
    issues: list[PlanIssue] = []
    intent_contracts = {
        "report_fact": ("local_evidence", {"retrieve", "answer"} | ({"web_search"} if allow_web_enrichment else set())),
        "financial_trend": ("local_evidence", {"retrieve", "answer"} | ({"web_search"} if allow_web_enrichment else set())),
        "market_quote": ("external_market", {"market_quote", "answer"} | ({"web_search"} if allow_web_enrichment else set())),
        "market_trend": ("external_market", {"market_kline", "answer"} | ({"web_search"} if allow_web_enrichment else set())),
        "market_recap": ("market_recap", {"market_indices", "market_overview", "answer"} | ({"web_search"} if allow_web_enrichment else set())),
        "general_web": ("general_web", {"web_search", "answer"}),
        "general_knowledge": ("general_knowledge", {"answer"}),
    }
    if authoritative_intent is not None:
        contract = intent_contracts.get(authoritative_intent)
        if contract is None:
            issues.append(PlanIssue("intent_source_mismatch", "当前服务端意图没有可执行来源合同。"))
        else:
            expected_mode, allowed_steps = contract
            if plan.source_mode != expected_mode or any(step.kind not in allowed_steps for step in plan.steps):
                issues.append(PlanIssue("intent_source_mismatch", "模型计划与服务端确定的问句意图不匹配。"))
            if authoritative_intent in {"report_fact", "financial_trend", "market_quote", "market_trend"} and not scope.companies:
                issues.append(PlanIssue("intent_scope_missing", "公司型问句缺少已解析公司范围。"))
    if not 1 <= len(plan.steps) <= 4:
        issues.append(PlanIssue("step_limit", "普通问答计划必须包含一至四步。"))
    ids = [step.id for step in plan.steps]
    if len(set(ids)) != len(ids):
        issues.append(PlanIssue("duplicate_step", "计划步骤 ID 不能重复。"))
    answers = [step for step in plan.steps if step.kind == "answer"]
    if len(answers) != 1 or not plan.steps or plan.steps[-1].kind != "answer":
        issues.append(PlanIssue("missing_answer", "计划必须且只能以一个最终回答步骤结束。"))
    if plan.source_mode == "general_knowledge" and (len(plan.steps) != 1 or plan.steps[0].kind != "answer" or authoritative_intent != "general_knowledge"):
        issues.append(PlanIssue("knowledge_boundary", "普通常识只允许服务端确认的单步回答计划。"))
    if plan.source_mode == "conversation_context" and (len(plan.steps) != 1 or plan.steps[0].kind != "answer"):
        issues.append(PlanIssue("conversation_context_boundary", "上一轮上下文解释只允许单步回答，不可检索或调用外部来源。"))
    if plan.search_query and not any(step.kind == "web_search" for step in plan.steps):
        issues.append(PlanIssue("unexpected_search_query", "只有包含网页搜索步骤的计划可携带搜索词。"))
    if plan.source_mode == "general_web" and any(step.kind not in {"web_search", "answer"} for step in plan.steps):
        issues.append(PlanIssue("general_web_boundary", "非股票问题只允许网页搜索和模型回答。"))
    if plan.source_mode == "market_recap" and "retrieve" in {step.kind for step in plan.steps}:
        issues.append(PlanIssue("market_recap_boundary", "A 股复盘默认不得检索财报。"))
    costs = step_costs or {}
    if authoritative_intent in {"market_quote", "market_trend", "market_recap"}:
        required_kind = {
            "market_quote": "market_quote",
            "market_trend": "market_kline",
            "market_recap": "market_indices",
        }[authoritative_intent]
        required_steps = [step for step in plan.steps if step.kind == required_kind and step.required]
        if not required_steps:
            issues.append(PlanIssue("required_market_source", "行情计划必须包含对应意图的必需市场来源。"))
        if authoritative_intent == "market_recap" and "market_overview" in available_kinds:
            index_cost = costs.get("market_indices", 4)
            overview_cost = costs.get("market_overview", 3)
            if index_cost + overview_cost <= max_external_calls and not any(
                step.kind == "market_overview" and step.required for step in plan.steps
            ):
                issues.append(PlanIssue("required_market_source", "预算允许时市场复盘必须尝试已授权的市场概览来源。"))
    external = 0
    if any(isinstance(cost, bool) or not isinstance(cost, int) or cost < 0 for cost in costs.values()):
        issues.append(PlanIssue("invalid_step_cost", "来源步骤调用成本必须为非负整数。"))
    by_id = {step.id: step for step in plan.steps}
    seen_ids: set[str] = set()
    for step in plan.steps:
        if step.kind != "answer" and step.kind not in available_kinds:
            issues.append(PlanIssue("unavailable_step", "计划请求的来源当前不可用。"))
        if step.kind in {"market_quote", "market_kline", "market_indices", "market_breadth", "sector_performance", "market_fund_flow", "market_overview", "web_search"}:
            external += costs.get(step.kind, 1)
        for dep in step.depends_on:
            if dep not in by_id:
                issues.append(PlanIssue("unknown_dependency", "计划步骤依赖不存在。"))
            elif dep not in seen_ids:
                issues.append(PlanIssue("forward_dependency", "计划步骤只能依赖已完成的前序步骤。"))
        seen_ids.add(step.id)
    if external > max_external_calls:
        issues.append(PlanIssue("external_budget", "计划超过外部来源调用预算。"))
    visiting: set[str] = set()
    visited: set[str] = set()
    def visit(step_id: str) -> None:
        if step_id in visiting:
            issues.append(PlanIssue("dependency_cycle", "计划步骤不能形成循环依赖。"))
            return
        if step_id in visited:
            return
        visiting.add(step_id)
        for dep in by_id[step_id].depends_on:
            if dep in by_id:
                visit(dep)
        visiting.remove(step_id)
        visited.add(step_id)
    for step in plan.steps:
        visit(step.id)
    return (None, tuple(issues)) if issues else (plan, ())
