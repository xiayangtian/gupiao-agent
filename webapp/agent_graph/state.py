"""Versioned and bounded graph-state contract for user-facing Agent runs."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from datetime import date
from typing import Any, Literal, NotRequired, TypedDict

from webapp.chat_models import (
    AnswerRun, EvidenceArtifact, Fact, FactConflict, IntentDecision, Scope,
    ToolArtifact, ToolPolicy, VerificationReport,
)
from webapp.chat_analysis_coverage import AnalysisTaskKind


class AgentGraphState(TypedDict):
    state_version: int
    session_id: str
    run_id: str
    question: str
    scope: dict[str, Any] | None
    intent_decision: NotRequired[dict[str, Any] | None]
    tool_policy: NotRequired[dict[str, Any] | None]
    budget: dict[str, Any]
    stage: Literal["created", "planning", "running", "verifying", "interrupted", "terminal"]
    events: list[dict[str, Any]]
    answer_run: NotRequired[dict[str, Any] | None]
    route: NotRequired[str | None]
    source_mode: NotRequired[str | None]
    priority_report_id: NotRequired[str | None]
    retrieval_hits: NotRequired[list[dict[str, Any]]]
    retrieval_report_ids: NotRequired[list[str]]
    retrieval_degraded: NotRequired[bool]
    retrieval_context_status: NotRequired[str]
    retrieval_error_code: NotRequired[str]
    candidate_answer: NotRequired[str]
    answer_error_code: NotRequired[str]
    clarification_message: NotRequired[str]
    clarification_options: NotRequired[list[str]]
    pending_tool_calls: NotRequired[list[dict[str, Any]]]
    tool_transcript: NotRequired[list[dict[str, Any]]]
    tool_calls_used: NotRequired[int]
    tool_round: NotRequired[int]
    facts: NotRequired[list[dict[str, Any]]]
    evidence_artifacts: NotRequired[list[dict[str, Any]]]
    tool_artifacts: NotRequired[list[dict[str, Any]]]
    conflicts: NotRequired[list[dict[str, Any]]]
    verification_report: NotRequired[dict[str, Any] | None]
    answer_status: NotRequired[str]
    source_degraded: NotRequired[bool]
    history: NotRequired[list[dict[str, str]]]
    market_intent: NotRequired[str]
    market_window: NotRequired[dict[str, Any]]
    market_plan: NotRequired[dict[str, Any]]
    market_plan_budget: NotRequired[int]
    market_step_index: NotRequired[int]
    market_step_results: NotRequired[list[dict[str, Any]]]
    market_error_code: NotRequired[str]
    market_draft: NotRequired[dict[str, Any]]
    answer_depth: NotRequired[str]
    requested_tasks: NotRequired[list[str]]


_STATE_KEYS = frozenset({
    "state_version", "session_id", "run_id", "question", "scope",
    "intent_decision", "tool_policy", "budget", "stage", "events", "answer_run",
    "route", "source_mode", "priority_report_id", "retrieval_hits", "retrieval_report_ids", "retrieval_degraded",
    "retrieval_context_status", "retrieval_error_code", "candidate_answer", "answer_error_code",
    "clarification_message", "clarification_options", "pending_tool_calls", "tool_transcript",
    "tool_calls_used", "tool_round", "facts", "evidence_artifacts", "tool_artifacts",
    "conflicts", "verification_report", "answer_status", "source_degraded", "history",
    "market_intent", "market_window", "market_plan", "market_plan_budget", "market_step_index", "market_step_results", "market_error_code", "market_draft", "requested_tasks", "answer_depth",
})
_REQUIRED_KEYS = frozenset({
    "state_version", "session_id", "run_id", "question", "scope",
    "budget", "stage", "events",
})
_SCOPE_KEYS = frozenset({"mode", "companies", "report_ids", "industry", "source_policy", "fallback_reason"})
_INTENT_KEYS = frozenset({"intent", "confidence", "needs_local_pdf", "needs_market_data", "needs_web", "comparison_periods"})
_POLICY_KEYS = frozenset({"intent", "allowed_tools", "max_calls", "max_rounds", "timeout_seconds", "source_policy", "fallback_message"})
_BUDGET_KEYS = frozenset({"model_calls", "source_calls", "max_model_calls", "max_source_calls", "deadline_seconds", "elapsed_ms"})
_ANSWER_RUN_KEYS = frozenset({
    "content", "status", "scope", "facts", "conflicts", "intent_decision", "tool_policy",
    "verification_report", "artifacts", "tool_artifacts", "retrieval_report_ids", "id",
    "research_run_id", "research_summary", "created_at", "completed_at", "elapsed_seconds",
    "model", "legacy_evidence_unavailable", "supplement", "execution_plan", "execution_steps",
    "source_summary", "plan_status", "knowledge_basis", "analysis_coverage",
    "analysis_assessment", "inherited_from_run_ids",
})
_ANSWER_RUN_OPTIONAL_KEYS = frozenset({"analysis_assessment", "inherited_from_run_ids"})
_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_STAGES = frozenset({"created", "planning", "running", "verifying", "interrupted", "terminal"})
_ROUTES = frozenset({"clarification", "direct_knowledge", "local_rag", "general_web", "market_graph", "legacy_market", "legacy_research", "blocked"})
_SOURCE_MODES = frozenset({"general_knowledge", "local_evidence", "external_market", "market_recap", "general_web", "mixed", "conversation_context"})
_RETRIEVAL_HIT_KEYS = frozenset({"evidence_id", "report_id", "source", "section", "page", "text"})
_RETRIEVAL_CONTEXT_STATUSES = frozenset({"not_started", "ready", "empty", "degraded", "budget_exceeded"})
_RETRIEVAL_ERROR_CODES = frozenset({"", "rag_retrieval_failed"})
_ANSWER_ERROR_CODES = frozenset({"", "answer_generation_failed", "answer_empty", "answer_too_long", "route_not_migrated", "context_budget_exceeded"})
_MARKET_INTENTS = frozenset({"market_quote", "market_trend", "market_recap"})
_MARKET_WINDOW_KEYS = frozenset({"kind", "label", "start_date", "end_date", "trading_days", "timezone"})
_MARKET_STEP_RESULT_KEYS = frozenset({"id", "kind", "status", "error", "result"})
_MARKET_ERROR_CODES = frozenset({"", "market_route_blocked", "market_step_failed"})
_MARKET_DRAFT_KEYS = frozenset({"answer", "market_claims", "market_draft_error", "model"})
_SENSITIVE_KEY_RE = re.compile(r"(?i)(?:api[_-]?key|authorization|password|secret|cookie|headers?)")
_DOCUMENT_KEY_RE = re.compile(r"(?i)(?:pdf_(?:bytes|text|data|content)|document|page_content|full_text|raw_text|source_html)")
_SECRET_VALUE_RE = re.compile(r"(?i)(?:\bsk-[A-Za-z0-9_-]{16,}\b|\bbearer\s+[A-Za-z0-9._-]{12,})")
_DATA_URL_RE = re.compile(r"(?i)\bdata:[^,]{0,120};base64,")
_MAX_STRING_CHARS = 50_000
_MAX_QUESTION_CHARS = 20_000
_MAX_STATE_BYTES = 1_000_000
_MAX_DEPTH = 12


def _require_string(value: Any, field: str, *, max_chars: int = 512) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > max_chars:
        raise ValueError(f"{field} must be a non-empty string of at most {max_chars} characters")
    return value


def _strict_domain_mapping(value: Any, *, field: str, allowed_keys: frozenset[str]) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    if set(value) - allowed_keys:
        raise ValueError(f"{field} contains unsupported keys")
    return value


def _json_safe_copy(value: Any, *, field: str, depth: int = 0) -> Any:
    if depth > _MAX_DEPTH:
        raise ValueError("graph state exceeds maximum nesting depth")
    if value is None or isinstance(value, (bool, str, int)):
        if isinstance(value, str):
            if len(value) > _MAX_STRING_CHARS:
                raise ValueError(f"{field} exceeds the size limit; full document content is not checkpointable")
            if _SECRET_VALUE_RE.search(value) or _DATA_URL_RE.search(value):
                raise ValueError(f"{field} contains sensitive data")
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field} must contain finite numbers")
        return value
    if isinstance(value, Mapping):
        output: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str) or not key or len(key) > 80:
                raise ValueError(f"{field} contains an invalid key")
            if _SENSITIVE_KEY_RE.search(key):
                raise ValueError(f"{field} contains sensitive fields")
            if _DOCUMENT_KEY_RE.search(key):
                raise ValueError(f"{field} contains full document fields")
            output[key] = _json_safe_copy(item, field=f"{field}.{key}", depth=depth + 1)
        return output
    if isinstance(value, (list, tuple)):
        if len(value) > 1_000:
            raise ValueError(f"{field} exceeds the item limit")
        return [_json_safe_copy(item, field=field, depth=depth + 1) for item in value]
    raise ValueError(f"{field} contains a non-JSON value")


def _normalize_scope(value: Any) -> dict[str, Any]:
    raw = _strict_domain_mapping(value, field="scope", allowed_keys=_SCOPE_KEYS)
    if set(raw) != _SCOPE_KEYS:
        raise ValueError("scope is missing required fields")
    try:
        return Scope.from_dict(value).to_dict()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid scope: {exc}") from exc


def _normalize_intent(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    raw = _strict_domain_mapping(value, field="intent decision", allowed_keys=_INTENT_KEYS)
    if set(raw) != _INTENT_KEYS:
        raise ValueError("intent decision is missing required fields")
    try:
        normalized = IntentDecision.from_dict(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid intent decision: {exc}") from exc
    if normalized.to_dict() != dict(raw):
        raise ValueError("invalid intent decision fields")
    return normalized.to_dict()


def _normalize_answer_run(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    raw = _strict_domain_mapping(value, field="answer_run", allowed_keys=_ANSWER_RUN_KEYS)
    if not (_ANSWER_RUN_KEYS - _ANSWER_RUN_OPTIONAL_KEYS).issubset(raw):
        raise ValueError("answer_run is missing required fields")
    try:
        normalized = AnswerRun.from_dict(raw).to_dict()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid answer_run: {exc}") from exc
    if any(normalized[key] != raw[key] for key in raw):
        raise ValueError("answer_run contains non-canonical fields")
    return normalized


def _normalize_policy(value: Any, intent: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    raw = _strict_domain_mapping(value, field="tool policy", allowed_keys=_POLICY_KEYS)
    if set(raw) != _POLICY_KEYS:
        raise ValueError("tool policy is missing required fields")
    try:
        normalized = ToolPolicy.from_dict(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid tool policy: {exc}") from exc
    if intent is not None and normalized.intent != intent.get("intent"):
        raise ValueError("tool policy intent does not match the frozen intent")
    return normalized.to_dict()


def validate_graph_input(raw: Mapping[str, Any]) -> AgentGraphState:
    """Validate graph input against a closed schema and current domain models."""
    if not isinstance(raw, Mapping):
        raise ValueError("graph input must be an object")
    unknown = set(raw) - _STATE_KEYS
    missing = _REQUIRED_KEYS - set(raw)
    if unknown:
        raise ValueError(f"graph input contains unsupported fields: {sorted(unknown)}")
    if missing:
        raise ValueError(f"graph input is missing required fields: {sorted(missing)}")
    if type(raw["state_version"]) is not int or raw["state_version"] != 1:
        raise ValueError("unsupported state_version")

    session_id = _require_string(raw["session_id"], "session_id", max_chars=128)
    run_id = _require_string(raw["run_id"], "run_id", max_chars=128)
    if not _SERVER_ID_RE.fullmatch(session_id) or not _SERVER_ID_RE.fullmatch(run_id):
        raise ValueError("session_id and run_id must be server-issued opaque identifiers")
    question = _require_string(raw["question"], "question", max_chars=_MAX_QUESTION_CHARS)
    question = _json_safe_copy(question, field="question")
    scope = _normalize_scope(raw["scope"]) if raw["scope"] is not None else None
    intent = _normalize_intent(raw.get("intent_decision"))
    policy = _normalize_policy(raw.get("tool_policy"), intent)

    budget = _strict_domain_mapping(raw["budget"], field="budget", allowed_keys=_BUDGET_KEYS)
    required_budget = {"model_calls", "source_calls", "max_model_calls", "max_source_calls"}
    if required_budget - set(budget):
        raise ValueError("budget is missing required counters")
    normalized_budget: dict[str, int] = {}
    for key, value in budget.items():
        if type(value) is not int or value < 0:
            raise ValueError("budget counters must be non-negative integers")
        normalized_budget[key] = value
    for used, maximum in (("model_calls", "max_model_calls"), ("source_calls", "max_source_calls")):
        if normalized_budget[used] > normalized_budget[maximum]:
            raise ValueError(f"budget {used} exceeds {maximum}")

    stage = raw["stage"]
    if not isinstance(stage, str) or stage not in _STAGES:
        raise ValueError("invalid graph stage")
    events = raw["events"]
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    if len(events) > 200 or any(not isinstance(event, Mapping) for event in events):
        raise ValueError("events must be a bounded list of objects")

    route = raw.get("route")
    if route is not None and (not isinstance(route, str) or route not in _ROUTES):
        raise ValueError("invalid graph route")
    source_mode = raw.get("source_mode")
    if source_mode is not None and (not isinstance(source_mode, str) or source_mode not in _SOURCE_MODES):
        raise ValueError("invalid graph source_mode")
    market_intent = raw.get("market_intent", "")
    if market_intent and market_intent not in _MARKET_INTENTS:
        raise ValueError("invalid market intent")
    market_window = raw.get("market_window")
    if market_window is not None:
        window = _strict_domain_mapping(market_window, field="market_window", allowed_keys=_MARKET_WINDOW_KEYS)
        if set(window) != _MARKET_WINDOW_KEYS:
            raise ValueError("market_window is missing required fields")
        if window.get("kind") not in {"calendar_week", "rolling_trading_days", "explicit"}:
            raise ValueError("invalid market window kind")
        _require_string(window.get("label"), "market window label", max_chars=80)
        _require_string(window.get("timezone"), "market window timezone", max_chars=80)
        for date_key in ("start_date", "end_date"):
            day = window.get(date_key)
            if day is not None:
                if not isinstance(day, str):
                    raise ValueError("market window date must be ISO date or null")
                try:
                    if date.fromisoformat(day).isoformat() != day:
                        raise ValueError("market window date must be ISO date or null")
                except ValueError as exc:
                    raise ValueError("market window date must be ISO date or null") from exc
        trading_days = window.get("trading_days")
        if trading_days is not None and (type(trading_days) is not int or not 1 <= trading_days <= 800):
            raise ValueError("market window trading_days is invalid")
        market_window = _json_safe_copy(dict(window), field="market_window")
    market_plan = raw.get("market_plan")
    if market_plan is not None:
        if not isinstance(market_plan, Mapping) or len(market_plan) > 5:
            raise ValueError("market_plan must be a bounded object")
        market_plan = _json_safe_copy(market_plan, field="market_plan")
    market_plan_budget = raw.get("market_plan_budget")
    if market_plan_budget is not None and (type(market_plan_budget) is not int or not 0 <= market_plan_budget <= 64):
        raise ValueError("market_plan_budget is invalid")
    market_step_index = raw.get("market_step_index", 0)
    if type(market_step_index) is not int or not 0 <= market_step_index <= 8:
        raise ValueError("market_step_index is invalid")
    raw_market_results = raw.get("market_step_results", [])
    if not isinstance(raw_market_results, list) or len(raw_market_results) > 8:
        raise ValueError("market_step_results is invalid")
    market_step_results = []
    for item in raw_market_results:
        item = _strict_domain_mapping(item, field="market step result", allowed_keys=_MARKET_STEP_RESULT_KEYS)
        if set(item) != _MARKET_STEP_RESULT_KEYS:
            raise ValueError("market step result is incomplete")
        if (not isinstance(item.get("id"), str) or not item["id"]
                or not isinstance(item.get("kind"), str) or not isinstance(item.get("status"), str)
                or item["status"] not in {"success", "partial", "failed", "unavailable", "skipped"}
                or not isinstance(item.get("error"), str) or len(item["error"]) > 200
                or not isinstance(item.get("result"), Mapping)):
            raise ValueError("market step result has invalid fields")
        market_step_results.append(_json_safe_copy(dict(item), field="market step result"))
    market_error_code = raw.get("market_error_code", "")
    if market_error_code not in _MARKET_ERROR_CODES:
        raise ValueError("invalid market error code")
    market_draft = raw.get("market_draft")
    if market_draft is not None:
        market_draft = _strict_domain_mapping(market_draft, field="market_draft", allowed_keys=_MARKET_DRAFT_KEYS)
        if set(market_draft) != _MARKET_DRAFT_KEYS:
            raise ValueError("market_draft is incomplete")
        if (not isinstance(market_draft.get("answer"), str) or len(market_draft["answer"]) > 12_000
                or not isinstance(market_draft.get("market_claims"), list)
                or len(market_draft["market_claims"]) > 80
                or market_draft.get("market_draft_error") not in {"", "invalid_market_draft"}
                or not isinstance(market_draft.get("model"), str) or len(market_draft["model"]) > 120):
            raise ValueError("market_draft has invalid fields")
        if any(not isinstance(item, Mapping) for item in market_draft["market_claims"]):
            raise ValueError("market_draft claims must be objects")
        market_draft = _json_safe_copy(dict(market_draft), field="market_draft")
    priority_report_id = raw.get("priority_report_id")
    if priority_report_id is not None:
        priority_report_id = _require_string(priority_report_id, "priority_report_id", max_chars=256)
        if scope is None or (scope["mode"] != "whole_corpus" and priority_report_id not in scope["report_ids"]):
            raise ValueError("priority_report_id exceeds the frozen scope")
    raw_hits = raw.get("retrieval_hits", [])
    if not isinstance(raw_hits, list) or len(raw_hits) > 30:
        raise ValueError("retrieval hits must be a bounded list")
    retrieval_hits = []
    for hit in raw_hits:
        hit = _strict_domain_mapping(hit, field="retrieval hit", allowed_keys=_RETRIEVAL_HIT_KEYS)
        if set(hit) != _RETRIEVAL_HIT_KEYS:
            raise ValueError("retrieval hit is missing required fields")
        normalized_hit = dict(hit)
        for key in ("evidence_id", "report_id", "source", "section"):
            _require_string(normalized_hit[key], f"retrieval hit {key}", max_chars=256)
        page = normalized_hit["page"]
        if page is not None and (type(page) is not int or page < 1):
            raise ValueError("retrieval hit page must be a positive integer or null")
        text = normalized_hit["text"]
        if not isinstance(text, str) or len(text) > 300:
            raise ValueError("retrieval hit text exceeds 300 characters")
        retrieval_hits.append(_json_safe_copy(normalized_hit, field="retrieval hit"))

    report_ids = raw.get("retrieval_report_ids", [])
    if not isinstance(report_ids, list) or len(report_ids) > 100:
        raise ValueError("retrieval_report_ids must be a bounded list")
    report_ids = [_require_string(item, "retrieval report ID", max_chars=256) for item in report_ids]
    if len(report_ids) != len(set(report_ids)):
        raise ValueError("retrieval_report_ids must be unique")
    retrieval_degraded = raw.get("retrieval_degraded", False)
    if type(retrieval_degraded) is not bool:
        raise ValueError("retrieval_degraded must be a boolean")
    context_status = raw.get("retrieval_context_status", "not_started")
    if not isinstance(context_status, str) or context_status not in _RETRIEVAL_CONTEXT_STATUSES:
        raise ValueError("invalid retrieval_context_status")
    retrieval_error = raw.get("retrieval_error_code", "")
    if not isinstance(retrieval_error, str) or retrieval_error not in _RETRIEVAL_ERROR_CODES:
        raise ValueError("invalid retrieval_error_code")
    candidate_answer = raw.get("candidate_answer", "")
    if not isinstance(candidate_answer, str) or len(candidate_answer) > 20_000:
        raise ValueError("candidate_answer exceeds the size limit")
    candidate_answer = _json_safe_copy(candidate_answer, field="candidate_answer")
    answer_error = raw.get("answer_error_code", "")
    if not isinstance(answer_error, str) or answer_error not in _ANSWER_ERROR_CODES:
        raise ValueError("invalid answer_error_code")
    clarification_message = raw.get("clarification_message", "")
    if not isinstance(clarification_message, str) or len(clarification_message) > 500:
        raise ValueError("clarification_message exceeds the size limit")
    clarification_message = _json_safe_copy(clarification_message, field="clarification_message")
    clarification_options = raw.get("clarification_options", [])
    if (not isinstance(clarification_options, list) or len(clarification_options) > 10
            or any(not isinstance(item, str) or len(item) > 160 for item in clarification_options)):
        raise ValueError("clarification_options must be a bounded list of strings")
    clarification_options = _json_safe_copy(clarification_options, field="clarification_options")
    raw_pending = raw.get("pending_tool_calls", [])
    if not isinstance(raw_pending, list) or len(raw_pending) > 20:
        raise ValueError("pending_tool_calls must be a bounded list")
    pending_tool_calls = []
    for call in raw_pending:
        call = _strict_domain_mapping(call, field="pending tool call", allowed_keys=frozenset({"id", "name", "arguments"}))
        if set(call) != {"id", "name", "arguments"} or not isinstance(call["arguments"], Mapping):
            raise ValueError("pending tool call is malformed")
        call_id = _require_string(call["id"], "tool call ID", max_chars=128)
        name = _require_string(call["name"], "tool name", max_chars=64)
        arguments = _json_safe_copy(call["arguments"], field="tool arguments")
        if len(json.dumps(arguments, ensure_ascii=False).encode("utf-8")) > 8_000:
            raise ValueError("tool arguments exceed the size limit")
        pending_tool_calls.append({"id": call_id, "name": name, "arguments": arguments})
    raw_transcript = raw.get("tool_transcript", [])
    if not isinstance(raw_transcript, list) or len(raw_transcript) > 100:
        raise ValueError("tool_transcript must be a bounded list")
    tool_transcript = []
    for item in raw_transcript:
        if not isinstance(item, Mapping):
            raise ValueError("tool transcript entry must be an object")
        role = item.get("role")
        if role == "assistant":
            item = _strict_domain_mapping(item, field="tool transcript", allowed_keys=frozenset({"role", "tool_calls"}))
            calls = item.get("tool_calls")
            if not isinstance(calls, list) or not calls or len(calls) > 20:
                raise ValueError("assistant tool transcript is malformed")
            safe_calls = []
            for call in calls:
                call = _strict_domain_mapping(call, field="tool transcript call", allowed_keys=frozenset({"id", "name", "arguments"}))
                if set(call) != {"id", "name", "arguments"} or not isinstance(call["arguments"], Mapping):
                    raise ValueError("tool transcript call is malformed")
                safe_calls.append({
                    "id": _require_string(call["id"], "tool call ID", max_chars=128),
                    "name": _require_string(call["name"], "tool name", max_chars=64),
                    "arguments": _json_safe_copy(call["arguments"], field="tool transcript arguments"),
                })
            tool_transcript.append({"role": "assistant", "tool_calls": safe_calls})
        elif role == "tool":
            item = _strict_domain_mapping(item, field="tool transcript", allowed_keys=frozenset({"role", "tool_call_id", "name", "content"}))
            if set(item) != {"role", "tool_call_id", "name", "content"}:
                raise ValueError("tool transcript result is malformed")
            tool_transcript.append({
                "role": "tool",
                "tool_call_id": _require_string(item["tool_call_id"], "tool call ID", max_chars=128),
                "name": _require_string(item["name"], "tool name", max_chars=64),
                "content": _require_string(item["content"], "tool result", max_chars=4_000),
            })
        else:
            raise ValueError("tool transcript role is invalid")
        tool_transcript[-1] = _json_safe_copy(tool_transcript[-1], field="tool transcript")
    tool_calls_used = raw.get("tool_calls_used", 0)
    tool_round = raw.get("tool_round", 0)
    domain_lists = {}
    for field, model, limit in (
        ("facts", Fact, 200), ("evidence_artifacts", EvidenceArtifact, 100),
        ("tool_artifacts", ToolArtifact, 100), ("conflicts", FactConflict, 100),
    ):
        items = raw.get(field, [])
        if not isinstance(items, list) or len(items) > limit:
            raise ValueError(f"{field} must be a bounded list")
        try:
            normalized_items = [model.from_dict(item).to_dict() for item in items]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid {field}: {exc}") from exc
        if any(normalized != item for normalized, item in zip(normalized_items, items)):
            raise ValueError(f"{field} contains non-canonical entries")
        domain_lists[field] = normalized_items
    verification_report = raw.get("verification_report")
    if verification_report is not None:
        try:
            verification_report = VerificationReport.from_dict(verification_report).to_dict()
        except (TypeError, ValueError) as exc:
            raise ValueError(f"invalid verification_report: {exc}") from exc
    answer_status = raw.get("answer_status", "")
    if answer_status not in {"", "completed", "partial", "failed", "stopped", "waiting_consent"}:
        raise ValueError("invalid answer_status")
    source_degraded = raw.get("source_degraded", False)
    if type(source_degraded) is not bool:
        raise ValueError("source_degraded must be a boolean")
    history = raw.get("history", [])
    if not isinstance(history, list) or len(history) > 20:
        raise ValueError("history must be a bounded list")
    normalized_history = []
    for item in history:
        item = _strict_domain_mapping(item, field="history message", allowed_keys=frozenset({"role", "content"}))
        if set(item) != {"role", "content"} or item.get("role") not in {"user", "assistant"}:
            raise ValueError("history message is malformed")
        content = item.get("content")
        if not isinstance(content, str) or len(content) > 4_000:
            raise ValueError("history content exceeds the size limit")
        normalized_history.append(_json_safe_copy({"role": item["role"], "content": content}, field="history"))
    if type(tool_calls_used) is not int or not 0 <= tool_calls_used <= 100:
        raise ValueError("tool_calls_used must be a bounded non-negative integer")
    if type(tool_round) is not int or not 0 <= tool_round <= 100:
        raise ValueError("tool_round must be a bounded non-negative integer")

    if raw.get("answer_depth", "") not in ("", "direct", "analytical", "research"):
        raise ValueError("unsupported answer depth")
    requested_tasks = raw.get("requested_tasks", [])
    allowed_tasks = {item.value for item in AnalysisTaskKind}
    if (not isinstance(requested_tasks, list) or len(requested_tasks) > len(allowed_tasks)
            or any(not isinstance(item, str) or item not in allowed_tasks for item in requested_tasks)
            or len(set(requested_tasks)) != len(requested_tasks)):
        raise ValueError("requested_tasks must be a bounded unique task list")

    result: dict[str, Any] = {
        "state_version": 1,
        "session_id": session_id,
        "run_id": run_id,
        "question": question,
        "scope": scope,
        "intent_decision": intent,
        "tool_policy": policy,
        "budget": normalized_budget,
        "stage": stage,
        "events": _json_safe_copy(events, field="events"),
        "answer_run": _json_safe_copy(_normalize_answer_run(raw.get("answer_run")), field="answer_run"),
        "route": route,
        "source_mode": source_mode,
        "priority_report_id": priority_report_id,
        "retrieval_hits": retrieval_hits,
        "retrieval_report_ids": report_ids,
        "retrieval_degraded": retrieval_degraded,
        "retrieval_context_status": context_status,
        "retrieval_error_code": retrieval_error,
        "candidate_answer": candidate_answer,
        "answer_error_code": answer_error,
        "clarification_message": clarification_message,
        "clarification_options": clarification_options,
        "pending_tool_calls": pending_tool_calls,
        "tool_transcript": tool_transcript,
        "tool_calls_used": tool_calls_used,
        "tool_round": tool_round,
        **domain_lists,
        "verification_report": verification_report,
        "answer_status": answer_status,
        "source_degraded": source_degraded,
        "history": normalized_history,
        "market_intent": market_intent,
        "market_window": market_window,
        "market_plan": market_plan,
        "market_plan_budget": market_plan_budget,
        "market_step_index": market_step_index,
        "market_step_results": market_step_results,
        "market_error_code": market_error_code,
        "market_draft": market_draft,
        "requested_tasks": list(requested_tasks),
        "answer_depth": raw.get("answer_depth", ""),
    }
    serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > _MAX_STATE_BYTES:
        raise ValueError("graph state exceeds checkpoint size limit")
    return result  # type: ignore[return-value]


def checkpoint_projection(state: Mapping[str, Any]) -> dict[str, Any]:
    """Return an independently-owned, JSON-safe state snapshot for checkpointers."""
    normalized = validate_graph_input(state)
    return _json_safe_copy(normalized, field="checkpoint")
