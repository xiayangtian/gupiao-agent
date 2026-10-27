"""Versioned and bounded graph-state contract for user-facing Agent runs."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any, Literal, NotRequired, TypedDict

from webapp.chat_models import AnswerRun, IntentDecision, Scope, ToolPolicy


class AgentGraphState(TypedDict):
    state_version: int
    session_id: str
    run_id: str
    question: str
    scope: dict[str, Any]
    intent_decision: NotRequired[dict[str, Any] | None]
    tool_policy: NotRequired[dict[str, Any] | None]
    budget: dict[str, Any]
    stage: Literal["created", "planning", "running", "verifying", "interrupted", "terminal"]
    events: list[dict[str, Any]]
    answer_run: NotRequired[dict[str, Any] | None]


_STATE_KEYS = frozenset({
    "state_version", "session_id", "run_id", "question", "scope",
    "intent_decision", "tool_policy", "budget", "stage", "events", "answer_run",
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
})
_SERVER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
_STAGES = frozenset({"created", "planning", "running", "verifying", "interrupted", "terminal"})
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
    if set(raw) != _ANSWER_RUN_KEYS:
        raise ValueError("answer_run is missing required fields")
    try:
        normalized = AnswerRun.from_dict(raw).to_dict()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid answer_run: {exc}") from exc
    if normalized != dict(raw):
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
    scope = _normalize_scope(raw["scope"])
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
    }
    serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if len(serialized.encode("utf-8")) > _MAX_STATE_BYTES:
        raise ValueError("graph state exceeds checkpoint size limit")
    return result  # type: ignore[return-value]


def checkpoint_projection(state: Mapping[str, Any]) -> dict[str, Any]:
    """Return an independently-owned, JSON-safe state snapshot for checkpointers."""
    normalized = validate_graph_input(state)
    return _json_safe_copy(normalized, field="checkpoint")
