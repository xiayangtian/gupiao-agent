"""Validated, provider-independent contract for model-led chat intent analysis."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal, Mapping

from webapp.chat_analysis_coverage import AnalysisTaskKind

ChatIntentCategory = Literal[
    "market_analysis",
    "financial_report",
    "financial_knowledge",
    "non_financial",
    "unclear",
]
ChatSubjectKind = Literal[
    "equity",
    "industry",
    "broad_market",
    "commodity",
    "overseas_market",
    "other",
    "none",
]
ChatTaskKind = Literal[
    "quote",
    "trend",
    "recap",
    "attribution",
    "report_fact",
    "report_trend",
    "research",
    "explain",
    "none",
]

_CATEGORIES = frozenset(
    {"market_analysis", "financial_report", "financial_knowledge", "non_financial", "unclear"}
)
_SUBJECT_KINDS = frozenset(
    {"equity", "industry", "broad_market", "commodity", "overseas_market", "other", "none"}
)
_TASK_KINDS = frozenset(
    {"quote", "trend", "recap", "attribution", "report_fact", "report_trend", "research", "explain", "none"}
)
_REQUIRED_KEYS = frozenset(
    {
        "category",
        "subject_kind",
        "subject_name",
        "stock_code",
        "task_kind",
        "time_expression",
        "needs_clarification",
        "clarification_question",
    }
)
_STOCK_CODE_RE = re.compile(r"^\d{6}$")
_MAX_TEXT_CHARS = 256


@dataclass(frozen=True)
class ChatIntentAnalysis:
    """Model intent output after strict schema and consistency validation."""

    category: ChatIntentCategory
    subject_kind: ChatSubjectKind
    subject_name: str
    stock_code: str
    task_kind: ChatTaskKind | AnalysisTaskKind
    time_expression: str
    needs_clarification: bool
    clarification_question: str
    task_kinds: tuple[ChatTaskKind | AnalysisTaskKind, ...] = ()
    context_relation: Literal["standalone", "follow_up"] = "standalone"
    inherit_fields: tuple[str, ...] = ()
    requested_tasks: tuple[AnalysisTaskKind, ...] = ()
    requires_external_data: bool = False

    def __post_init__(self) -> None:
        # Keep existing direct single-task constructors compatible.
        if not self.task_kinds:
            object.__setattr__(self, "task_kinds", (self.task_kind,))


def _required_string(raw: Mapping[str, Any], key: str) -> str:
    value = raw[key]
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    if len(value) > _MAX_TEXT_CHARS:
        raise ValueError(f"{key} is too long")
    return value


def parse_chat_intent_analysis(raw: Mapping[str, Any]) -> ChatIntentAnalysis:
    """Validate an untrusted model JSON mapping; never infer tool authorization."""
    if not isinstance(raw, Mapping):
        raise ValueError("chat intent analysis must be an object")
    keys = frozenset(raw.keys())
    context_keys = frozenset({"context_relation", "inherit_fields"})
    if keys & context_keys and not context_keys <= keys:
        raise ValueError("incomplete context contract")
    base_keys = keys - context_keys - {"requested_tasks", "requires_external_data"}
    requires_external_data = raw.get("requires_external_data", False)
    if type(requires_external_data) is not bool:
        raise ValueError("requires_external_data must be a boolean")
    requested = raw.get("requested_tasks", [])
    allowed_requested = {item.value for item in AnalysisTaskKind}
    if (not isinstance(requested, list) or len(requested) > len(allowed_requested)
            or any(not isinstance(item, str) or item not in allowed_requested for item in requested)
            or len(set(requested)) != len(requested)):
        raise ValueError("invalid requested analysis tasks")
    relation = raw.get("context_relation", "standalone")
    inherited = raw.get("inherit_fields", [])
    if (not isinstance(relation, str) or relation not in {"standalone", "follow_up"} or not isinstance(inherited, list)
            or any(not isinstance(item, str) or item not in {"subject", "market_window", "financial_period"} for item in inherited)
            or len(set(inherited)) != len(inherited) or (relation == "standalone" and inherited)):
        raise ValueError("invalid context contract")
    extended = "version" in keys or "task_kinds" in keys
    if extended:
        expected = (_REQUIRED_KEYS - {"task_kind"}) | {"version", "task_kinds"}
        if base_keys not in (expected, expected | {"task_kind"}):
            raise ValueError("invalid chat intent fields")
        if type(raw["version"]) is not int or raw["version"] != 1:
            raise ValueError("unsupported chat intent version")
        tasks = raw["task_kinds"]
        allowed = {kind.value for kind in AnalysisTaskKind}
        if (
            not isinstance(tasks, list)
            or not 1 <= len(tasks) <= len(allowed)
            or any(not isinstance(task, str) or task not in allowed for task in tasks)
            or len(set(tasks)) != len(tasks)
        ):
            raise ValueError("invalid chat intent tasks")
        task_kinds = tuple(tasks)
        task_kind = task_kinds[0]
        if "task_kind" in raw and raw["task_kind"] != task_kind:
            raise ValueError("contradictory chat intent tasks")
    else:
        if base_keys != _REQUIRED_KEYS:
            raise ValueError("invalid chat intent fields")
        task_kind = raw["task_kind"]
        if not isinstance(task_kind, str) or task_kind not in _TASK_KINDS:
            raise ValueError("task_kind is not supported")
        task_kinds = (task_kind,)

    category = raw["category"]
    subject_kind = raw["subject_kind"]
    if not isinstance(category, str) or category not in _CATEGORIES:
        raise ValueError("category is not supported")
    if not isinstance(subject_kind, str) or subject_kind not in _SUBJECT_KINDS:
        raise ValueError("subject_kind is not supported")

    subject_name = _required_string(raw, "subject_name")
    stock_code = _required_string(raw, "stock_code")
    time_expression = _required_string(raw, "time_expression")
    clarification_question = _required_string(raw, "clarification_question")
    needs_clarification = raw["needs_clarification"]
    if not isinstance(needs_clarification, bool):
        raise ValueError("needs_clarification must be a boolean")
    if stock_code and not _STOCK_CODE_RE.fullmatch(stock_code):
        raise ValueError("stock_code must be empty or exactly six digits")

    if needs_clarification != bool(clarification_question.strip()):
        raise ValueError("clarification_question must be present only when clarification is required")
    if category == "unclear" and not needs_clarification:
        raise ValueError("unclear requests must require clarification")
    if category == "non_financial" and (
        stock_code or subject_kind != "none" or task_kind != "none" or requested
    ):
        raise ValueError("non_financial requests must not carry financial entity or task fields")

    return ChatIntentAnalysis(
        category=category,  # type: ignore[arg-type]
        subject_kind=subject_kind,  # type: ignore[arg-type]
        subject_name=subject_name,
        stock_code=stock_code,
        task_kind=task_kind,  # type: ignore[arg-type]
        task_kinds=task_kinds,  # type: ignore[arg-type]
        time_expression=time_expression,
        needs_clarification=needs_clarification,
        clarification_question=clarification_question,
        context_relation=relation,
        inherit_fields=tuple(inherited),
        requested_tasks=tuple(requested),
        requires_external_data=requires_external_data,
    )
