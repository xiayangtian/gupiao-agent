"""Checkpointed market-source execution over server-frozen plans."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
import logging
from typing import Any

from langgraph.config import get_stream_writer

from webapp.agent_graph.routing import resolve_agent_route
from webapp.agent_graph.market_plan import build_market_plan
from webapp.agent_graph.state import validate_graph_input
from webapp.chat_models import IntentDecision, Scope, ToolPolicy
from webapp.chat_models import EvidenceArtifact, Fact, ToolArtifact, VerificationReport
from webapp.execution_plan import ExecutionPlan, validate_execution_plan
from webapp.source_runtime import SourceCoverage, SourceResult

_MARKET_DRAFT_KEYS = frozenset({"answer", "market_claims", "market_draft_error", "model"})


def _validated_update(state: Mapping[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    validate_graph_input({**dict(state), **update})
    return update


def _with_cancellation(state: Mapping[str, Any], update: dict[str, Any], services: Any) -> dict[str, Any]:
    control = services.get("control") if isinstance(services, Mapping) else None
    if control is not None and (
        bool(getattr(control, "cancelled", False)) or bool(getattr(control, "expired", False))
    ):
        reason = "deadline" if bool(getattr(control, "expired", False)) else getattr(control, "cancel_reason", "")
        update.update({
            "answer_status": "failed" if reason == "deadline" else "stopped",
            "market_draft": {
                "answer": "行情请求已停止，未继续执行后续来源步骤。",
                "market_claims": [], "market_draft_error": "", "model": "",
            },
            "stage": "terminal",
        })
    return _validated_update(state, update)


def source_result_to_state(result: SourceResult) -> dict[str, Any]:
    """Project a bounded SourceResult into JSON-safe checkpoint data."""
    if not isinstance(result, SourceResult):
        raise ValueError("market source result has an invalid type")
    return {
        "call_id": result.call_id, "provider": result.provider, "operation": result.operation,
        "category": result.category, "status": result.status, "content": result.content,
        "as_of": result.as_of, "fetched_at": result.fetched_at, "error_code": result.error_code,
        "payload": result.payload, "retrieval_hits": [dict(item) for item in result.retrieval_hits],
        "facts": [item.to_dict() for item in result.facts],
        "artifacts": [item.to_dict() for item in result.artifacts],
        "tool_artifacts": [item.to_dict() for item in result.tool_artifacts],
        "coverage": asdict(result.coverage), "arguments_summary": result.arguments_summary,
        "request_context": dict(result.request_context),
    }


def source_result_from_state(raw: Mapping[str, Any]) -> SourceResult:
    """Restore only the closed SourceResult schema captured by this graph."""
    allowed = {
        "call_id", "provider", "operation", "category", "status", "content", "as_of",
        "fetched_at", "error_code", "payload", "retrieval_hits", "facts", "artifacts",
        "tool_artifacts", "coverage", "arguments_summary", "request_context",
    }
    if not isinstance(raw, Mapping) or set(raw) != allowed:
        raise ValueError("market source checkpoint has an invalid schema")
    coverage = raw["coverage"]
    if not isinstance(coverage, Mapping):
        raise ValueError("market source coverage is invalid")
    payload = raw["payload"]
    if isinstance(payload, list) and all(isinstance(item, Mapping) for item in payload):
        payload = tuple(payload)
    return SourceResult(
        call_id=raw["call_id"], provider=raw["provider"], operation=raw["operation"],
        category=raw["category"], status=raw["status"], content=raw["content"],
        as_of=raw["as_of"], fetched_at=raw["fetched_at"], error_code=raw["error_code"],
        payload=payload, retrieval_hits=tuple(raw["retrieval_hits"]),
        facts=tuple(Fact.from_dict(item) for item in raw["facts"]),
        artifacts=tuple(EvidenceArtifact.from_dict(item) for item in raw["artifacts"]),
        tool_artifacts=tuple(ToolArtifact.from_dict(item) for item in raw["tool_artifacts"]),
        coverage=SourceCoverage(**dict(coverage)), arguments_summary=raw["arguments_summary"],
        request_context=raw["request_context"],
    )


def _plan_steps(state: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    raw = state.get("market_plan")
    if not isinstance(raw, Mapping):
        raise ValueError("market plan is missing")
    plan = ExecutionPlan.from_dict(raw)
    steps = [{"id": step.id, "kind": step.kind, "required": step.required,
              "depends_on": list(step.depends_on)} for step in plan.steps]
    sources = [step for step in steps if step["kind"] != "answer"]
    return steps, sources


def validate_market_request(state: dict[str, Any], *, services: Any) -> dict[str, Any]:
    """Reject any market route whose frozen authority, window, or plan is inconsistent."""
    try:
        validate_graph_input(state)
        scope = Scope.from_dict(state["scope"])
        decision = IntentDecision.from_dict(state["intent_decision"])
        policy = ToolPolicy.from_dict(state["tool_policy"])
        market_intent = state.get("market_intent")
        window = state.get("market_window")
        if not isinstance(window, Mapping) or not market_intent:
            raise ValueError("market contract is incomplete")
        route = resolve_agent_route(
            intent_decision=decision.to_dict(), tool_policy=policy.to_dict(),
            scope=scope.to_dict(), source_mode=state.get("source_mode"),
        )
        steps, _ = _plan_steps(state)
        plan = ExecutionPlan.from_dict(state["market_plan"])
        kinds = services.get("available_market_kinds", set()) if isinstance(services, Mapping) else set()
        if not isinstance(kinds, (set, frozenset)) or any(not isinstance(item, str) for item in kinds):
            raise ValueError("market capabilities are invalid")
        allow_web = (
            decision.needs_web and policy.source_policy.web and scope.source_policy.web
            and "web_search" in policy.allowed_tools
        )
        plan_budget = state.get("market_plan_budget")
        if type(plan_budget) is not int or plan_budget < 0:
            raise ValueError("market plan budget is invalid")
        canonical_plan = build_market_plan(
            market_intent, scope, set(kinds), plan_budget,
            step_costs=services.get("market_step_costs", {}),
            proactive_web_search=allow_web,
        )
        validated, issues = validate_execution_plan(
            plan, scope, set(kinds), plan_budget,
            step_costs=services.get("market_step_costs", {}),
            authoritative_intent=market_intent, allow_web_enrichment=allow_web,
        )
        if route != "market_graph" or canonical_plan is None or plan != canonical_plan or validated is None or issues:
            raise ValueError("market authority or plan is invalid")
        if market_intent not in {"market_quote", "market_trend", "market_recap"}:
            raise ValueError("market intent is invalid")
        if market_intent in {"market_quote", "market_trend"} and not scope.companies:
            raise ValueError("market company scope is missing")
        if window.get("timezone") != "Asia/Shanghai":
            raise ValueError("market timezone is not frozen")
        if not callable(services.get("market_step_executor")):
            raise ValueError("market executor is unavailable")
        return _validated_update(state, {
            "route": "market_graph", "market_step_index": 0, "market_step_results": [],
            "market_plan": dict(state["market_plan"]), "market_error_code": "",
            "stage": "running",
        })
    except (KeyError, TypeError, ValueError):
        return {"route": "blocked", "market_error_code": "market_route_blocked",
                "market_step_results": [], "stage": "terminal"}


def execute_next_market_step(state: dict[str, Any], *, services: Any) -> dict[str, Any]:
    """Execute and checkpoint exactly one authorized source step."""
    try:
        _, source_steps = _plan_steps(state)
        index = state.get("market_step_index", 0)
        prior = list(state.get("market_step_results", []))
        if type(index) is not int or not 0 <= index < len(source_steps):
            return _with_cancellation(
                state, {"stage": "verifying", "market_step_index": len(source_steps)}, services,
            )
        step = source_steps[index]
        completed = {item["id"]: item for item in prior}
        failed_dependencies = [dep for dep in step["depends_on"]
                               if dep not in completed or completed[dep]["status"] not in {"success", "partial"}]
        if failed_dependencies:
            record = {"id": step["id"], "kind": step["kind"], "status": "skipped",
                      "error": "依赖来源未完成", "result": {}}
        else:
            executor = services.get("market_step_executor") if isinstance(services, Mapping) else None
            response = executor(dict(step), state)
            if not isinstance(response, Mapping):
                raise ValueError("market executor returned an invalid result")
            status = response.get("status")
            if status not in {"success", "partial", "failed", "unavailable"}:
                raise ValueError("market executor returned an invalid status")
            result = dict(response)
            source_calls = result.pop("source_calls", 0)
            if type(source_calls) is not int or source_calls < 0:
                raise ValueError("market source usage is invalid")
            budget = dict(state.get("budget") or {})
            used = budget.get("source_calls", 0) + source_calls
            if used > budget.get("max_source_calls", 0):
                raise ValueError("market source budget exceeded")
            budget["source_calls"] = used
            safe_result = result
            record = {"id": step["id"], "kind": step["kind"], "status": status,
                      "error": str(response.get("error") or "")[:200], "result": safe_result}
            writer = get_stream_writer()
            writer({"event": "reasoning_stage", "data": {
                "stage": "source", "message": f"市场来源步骤 {step['id']}：{status}",
            }})
            return _with_cancellation(state, {
                "market_step_index": index + 1, "market_step_results": [*prior, record],
                "budget": budget, "source_degraded": bool(state.get("source_degraded")) or status != "success",
                "stage": "running",
            }, services)
        return _with_cancellation(state, {
            "market_step_index": index + 1, "market_step_results": [*prior, record],
            "source_degraded": True, "stage": "running",
        }, services)
    except Exception:
        # Never checkpoint provider exception text or turn a failed source into evidence.
        prior = list(state.get("market_step_results", []))
        try:
            _, source_steps = _plan_steps(state)
            index = state.get("market_step_index", 0)
            step = source_steps[index]
        except Exception:
            return _validated_update(state, {"stage": "terminal", "market_error_code": "market_step_failed"})
        record = {"id": step["id"], "kind": step["kind"], "status": "failed",
                  "error": "来源调用失败", "result": {}}
        return _with_cancellation(state, {
            "market_step_index": index + 1, "market_step_results": [*prior, record],
            "source_degraded": True, "stage": "running",
        }, services)


def next_market_node(state: Mapping[str, Any]) -> str:
    try:
        _, source_steps = _plan_steps(state)
        if state.get("market_step_index", 0) < len(source_steps):
            return "execute"
        return "finish"
    except (TypeError, ValueError):
        return "finish"


def synthesize_market_answer(state: dict[str, Any], *, services: Any) -> dict[str, Any]:
    """Generate one closed-schema, non-public draft from the checkpointed sources."""
    synthesizer = services.get("market_synthesizer") if isinstance(services, Mapping) else None
    if not callable(synthesizer):
        return _validated_update(state, {"market_error_code": "market_step_failed", "stage": "terminal"})
    usable = []
    for item in state.get("market_step_results", []):
        result = item.get("result") if isinstance(item, Mapping) else None
        if not isinstance(result, Mapping):
            continue
        for source in result.get("sources", []):
            if isinstance(source, Mapping) and source.get("status") in {"success", "partial"} and source.get("payload") is not None:
                usable.append(source)
    if not usable:
        return _validated_update(state, {"market_draft": {
            "answer": "本轮未取得与请求对象和时间范围匹配的可核验行情数据。",
            "market_claims": [], "market_draft_error": "", "model": "",
        }, "stage": "verifying"})
    budget = dict(state.get("budget") or {})
    model_calls = budget.get("model_calls", 0)
    if type(model_calls) is not int or model_calls >= budget.get("max_model_calls", 0):
        return _validated_update(state, {
            "market_error_code": "market_step_failed", "answer_status": "failed", "stage": "terminal",
        })
    budget["model_calls"] = model_calls + 1
    try:
        draft = synthesizer(state)
        if (not isinstance(draft, Mapping) or set(draft) != _MARKET_DRAFT_KEYS
                or not isinstance(draft.get("answer"), str)
                or not isinstance(draft.get("market_claims"), list)
                or not isinstance(draft.get("market_draft_error"), str)
                or not isinstance(draft.get("model"), str)):
            raise ValueError("invalid market draft")
        safe = dict(draft)
    except Exception as exc:
        logging.getLogger(__name__).warning("market_synthesis_failed error_type=%s", type(exc).__name__)
        safe = {"answer": "", "market_claims": [],
                "market_draft_error": "invalid_market_draft", "model": ""}
    return _validated_update(state, {"market_draft": safe, "budget": budget, "stage": "verifying"})


def verify_market_answer(state: dict[str, Any], *, services: Any) -> dict[str, Any]:
    """Run the server-owned market claim verifier before completing this graph."""
    verifier = services.get("market_verifier") if isinstance(services, Mapping) else None
    if not callable(verifier) or not isinstance(state.get("market_draft"), Mapping):
        return _validated_update(state, {
            "market_error_code": "market_step_failed", "answer_status": "failed", "stage": "terminal",
        })
    try:
        outcome = verifier(state)
        if not isinstance(outcome, Mapping):
            raise ValueError("invalid market verification result")
        status = outcome.get("answer_status")
        if status not in {"completed", "partial", "failed"}:
            raise ValueError("invalid market verification status")
        report = outcome.get("verification_report")
        if not isinstance(report, Mapping):
            raise ValueError("missing market verification report")
        VerificationReport.from_dict(report)
        return _validated_update(state, {
            "answer_status": status, "verification_report": dict(report), "stage": "terminal",
        })
    except Exception:
        return _validated_update(state, {
            "market_error_code": "market_step_failed", "answer_status": "failed", "stage": "terminal",
        })


def finish_market_sources(state: dict[str, Any]) -> dict[str, Any]:
    return _validated_update(state, {"stage": "verifying", "market_error_code": state.get("market_error_code", "")})
