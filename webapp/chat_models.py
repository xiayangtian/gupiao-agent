"""Immutable, JSON-safe data contracts for trusted chat answers.

The models in this module deliberately validate values at the persistence boundary so
historic answers cannot be presented as scoped or evidenced when they are not.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from math import isfinite
from numbers import Real
from typing import Any, ClassVar, Literal, Mapping, Sequence
from urllib.parse import urlparse

from financial_report_fetcher.analysis_judgment import AnalysisAssessment
from webapp.chat_analysis_coverage import AnalysisCoverage
from webapp.evidence_identity import artifact_evidence_ids, make_fact_id

ScopeMode = Literal["company_only", "company_industry", "company_comparison", "whole_corpus"]
AnswerStatus = Literal["completed", "partial", "stopped", "failed", "waiting_consent"]
FactVerification = Literal["verified", "reference", "conflict", "unavailable"]
FactSourceCategory = Literal["local_pdf", "market", "mcp", "web", "unknown"]
IntentName = Literal["report_fact", "company_trend", "industry_benchmark", "realtime_market", "event_attribution", "research_task"]
VerificationStatus = Literal["passed", "partial", "blocked"]

_SCOPE_MODES = frozenset(("company_only", "company_industry", "company_comparison", "whole_corpus"))
_ANSWER_STATUSES = frozenset(("completed", "partial", "stopped", "failed", "waiting_consent"))
_FACT_VERIFICATIONS = frozenset(("verified", "reference", "conflict", "unavailable"))
_INTENTS = frozenset(("report_fact", "company_trend", "industry_benchmark", "realtime_market", "event_attribution", "research_task"))
_VERIFICATION_STATUSES = frozenset(("passed", "partial", "blocked"))
_FACT_ID_UNSET = object()

# 补充授权摘要的受控字段：只允许候选人可读信息，禁止 URL、文件路径和模型原始参数。
SUPPLEMENT_MAX_CANDIDATES = 5
_SUPPLEMENT_REASON_MAX_CHARS = 240
_SUPPLEMENT_STATUSES = frozenset((
    "proposed", "approved", "declined", "downloading", "ingesting",
    "resuming", "completed", "expired", "failed",
))
_SUPPLEMENT_KEYS = frozenset((
    "status", "reason", "limit", "candidates",
    "ingested_report_ids", "skipped_report_ids", "resumed_at", "failed",
))
_SUPPLEMENT_CANDIDATE_KEYS = frozenset((
    "id", "company", "code", "period", "report_type", "label", "source",
))
_SUPPLEMENT_CANDIDATE_REQUIRED_KEYS = ("id", "company", "code", "period", "report_type")
_SUPPLEMENT_FAILURE_KEYS = frozenset(("candidate_id", "reason"))
_SUPPLEMENT_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://")
_SUPPLEMENT_ABSOLUTE_PATH_RE = re.compile(r"^(?:/|[A-Za-z]:[\\/])")


def _mapping(value: Any, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be a JSON object")
    return value


def _string(value: Any, name: str, *, required: bool = True) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    if required and not value.strip():
        raise ValueError(f"{name} must not be empty")
    return value


def _sequence(value: Any, name: str) -> Sequence[Any]:
    if not isinstance(value, (list, tuple)):
        raise ValueError(f"{name} must be a JSON array")
    return value


def _strings(value: Any, name: str) -> tuple[str, ...]:
    return tuple(_string(item, f"{name}[]") for item in _sequence(value, name))


def _safe_supplement_text(value: Any, name: str, *, required: bool = True) -> str:
    """补充摘要只保留可读说明：拒绝 URL、绝对路径和 PDF 文件名。"""
    text = _string(value, name, required=required)
    if _SUPPLEMENT_URL_RE.search(text):
        raise ValueError(f"{name} must not contain a URL")
    if _SUPPLEMENT_ABSOLUTE_PATH_RE.match(text):
        raise ValueError(f"{name} must not contain a file path")
    if text.lower().endswith(".pdf"):
        raise ValueError(f"{name} must not contain a file name")
    return text


def _normalize_supplement_candidate(value: Any) -> dict[str, str]:
    data = _mapping(value, "supplement candidate")
    unknown = set(data) - _SUPPLEMENT_CANDIDATE_KEYS
    if unknown:
        raise ValueError(f"supplement candidate contains unsupported keys: {sorted(unknown)}")
    candidate = {
        key: _safe_supplement_text(data.get(key), f"supplement candidate {key}")
        for key in _SUPPLEMENT_CANDIDATE_REQUIRED_KEYS
    }
    for key in ("label", "source"):
        candidate[key] = _safe_supplement_text(
            data.get(key, ""), f"supplement candidate {key}", required=False
        )
    return candidate


def _normalize_supplement_failure(value: Any) -> dict[str, str]:
    data = _mapping(value, "supplement failure")
    unknown = set(data) - _SUPPLEMENT_FAILURE_KEYS
    if unknown:
        raise ValueError(f"supplement failure contains unsupported keys: {sorted(unknown)}")
    return {
        "candidate_id": _safe_supplement_text(
            data.get("candidate_id"), "supplement failure candidate_id"
        ),
        "reason": _safe_supplement_text(
            data.get("reason", ""), "supplement failure reason", required=False
        ),
    }


def _normalize_supplement_report_ids(value: Any, name: str) -> tuple[str, ...]:
    """补充报告身份列表：受控文本且不超过单次授权上限。"""
    report_ids = tuple(
        _safe_supplement_text(item, f"{name}[]") for item in _sequence(value, name)
    )
    if len(report_ids) > SUPPLEMENT_MAX_CANDIDATES:
        raise ValueError(f"{name} must be at most {SUPPLEMENT_MAX_CANDIDATES}")
    return report_ids


def _supplement_timestamp(value: Any, name: str) -> str:
    """可审计时间戳：非空 ISO 8601，且不得是 URL 或文件路径。"""
    text = _safe_supplement_text(value, name)
    try:
        datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{name} must be an ISO 8601 timestamp") from exc
    return text


def _normalize_supplement(value: Any) -> dict[str, Any]:
    """校验并归一化 AnswerRun 的补充授权摘要，未知字段一律拒绝。"""
    data = _mapping(value, "supplement")
    unknown = set(data) - _SUPPLEMENT_KEYS
    if unknown:
        raise ValueError(f"supplement contains unsupported keys: {sorted(unknown)}")

    status = _string(data.get("status"), "supplement status")
    if status not in _SUPPLEMENT_STATUSES:
        raise ValueError(f"supplement status must be one of {sorted(_SUPPLEMENT_STATUSES)}")

    reason = _safe_supplement_text(data.get("reason", ""), "supplement reason", required=False)
    if len(reason) > _SUPPLEMENT_REASON_MAX_CHARS:
        raise ValueError(
            f"supplement reason must be at most {_SUPPLEMENT_REASON_MAX_CHARS} characters"
        )

    limit = data.get("limit", SUPPLEMENT_MAX_CANDIDATES)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= SUPPLEMENT_MAX_CANDIDATES:
        raise ValueError(
            f"supplement limit must be an integer between 1 and {SUPPLEMENT_MAX_CANDIDATES}"
        )

    candidates = tuple(
        _normalize_supplement_candidate(item)
        for item in _sequence(data.get("candidates", []), "supplement candidates")
    )
    if len(candidates) > SUPPLEMENT_MAX_CANDIDATES:
        raise ValueError(
            f"supplement candidates must be at most {SUPPLEMENT_MAX_CANDIDATES}"
        )

    ingested = _normalize_supplement_report_ids(
        data.get("ingested_report_ids", []), "supplement ingested_report_ids"
    )
    skipped = _normalize_supplement_report_ids(
        data.get("skipped_report_ids", []), "supplement skipped_report_ids"
    )
    failed = tuple(
        _normalize_supplement_failure(item)
        for item in _sequence(data.get("failed", []), "supplement failed")
    )
    raw_resumed_at = data.get("resumed_at", "")
    resumed_at = ""
    if raw_resumed_at not in (None, ""):
        resumed_at = _supplement_timestamp(raw_resumed_at, "supplement resumed_at")

    return {
        "status": status,
        "reason": reason,
        "limit": limit,
        "candidates": candidates,
        "ingested_report_ids": ingested,
        "skipped_report_ids": skipped,
        "resumed_at": resumed_at,
        "failed": failed,
    }


def _supplement_to_json(supplement: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "status": supplement["status"],
        "reason": supplement["reason"],
        "limit": supplement["limit"],
        "candidates": [dict(candidate) for candidate in supplement["candidates"]],
        "ingested_report_ids": list(supplement["ingested_report_ids"]),
        "skipped_report_ids": list(supplement["skipped_report_ids"]),
        "resumed_at": supplement["resumed_at"],
        "failed": [dict(item) for item in supplement["failed"]],
    }


@dataclass(frozen=True)
class CompanyRef:
    code: str
    name: str

    def __post_init__(self) -> None:
        _string(self.code, "company code")
        _string(self.name, "company name")

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "name": self.name}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "CompanyRef":
        data = _mapping(data, "company")
        return cls(code=_string(data.get("code"), "company code"), name=_string(data.get("name"), "company name"))


@dataclass(frozen=True)
class IndustryRef:
    """Provider-resolved industry classification; never inferred from model prose."""

    name: str
    provider: str
    resolved_at: str = ""
    sample_kind: str = ""

    def __post_init__(self) -> None:
        _string(self.name, "industry name")
        _string(self.provider, "industry provider")
        _string(self.resolved_at, "industry resolved_at", required=False)
        _string(self.sample_kind, "industry sample_kind", required=False)

    def to_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "provider": self.provider,
            "resolved_at": self.resolved_at,
            "sample_kind": self.sample_kind,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IndustryRef":
        data = _mapping(data, "industry")
        return cls(
            name=_string(data.get("name"), "industry name"),
            provider=_string(data.get("provider"), "industry provider"),
            resolved_at=_string(data.get("resolved_at", ""), "industry resolved_at", required=False),
            sample_kind=_string(data.get("sample_kind", ""), "industry sample_kind", required=False),
        )


@dataclass(frozen=True)
class SourcePolicy:
    local_pdf: bool = True
    historical_analysis: bool = True
    market_data: bool = False
    web: bool = False

    def __post_init__(self) -> None:
        for name in ("local_pdf", "historical_analysis", "market_data", "web"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"source_policy.{name} must be a boolean")

    @classmethod
    def local_only(cls) -> "SourcePolicy":
        return cls()

    def to_dict(self) -> dict[str, bool]:
        return {
            "local_pdf": self.local_pdf,
            "historical_analysis": self.historical_analysis,
            "market_data": self.market_data,
            "web": self.web,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourcePolicy":
        data = _mapping(data, "source_policy")
        values = {
            name: data.get(name, default)
            for name, default in cls().to_dict().items()
        }
        return cls(**values)


@dataclass(frozen=True)
class Scope:
    """冻结问答范围。company_only 可保留已知公司身份而没有本地报告。"""

    mode: ScopeMode
    companies: tuple[CompanyRef, ...]
    report_ids: tuple[str, ...]
    industry: IndustryRef | None = None
    source_policy: SourcePolicy = field(default_factory=SourcePolicy.local_only)
    fallback_reason: str = ""

    def __post_init__(self) -> None:
        if self.mode not in _SCOPE_MODES:
            raise ValueError(f"scope mode must be one of {sorted(_SCOPE_MODES)}")
        if not isinstance(self.companies, tuple) or not all(isinstance(company, CompanyRef) for company in self.companies):
            raise ValueError("companies must be a tuple of CompanyRef")
        if not isinstance(self.report_ids, tuple):
            raise ValueError("report_ids must be a tuple")
        for report_id in self.report_ids:
            _string(report_id, "report_id")
        if self.industry is not None and not isinstance(self.industry, IndustryRef):
            raise ValueError("industry must be an IndustryRef or null")
        if not isinstance(self.source_policy, SourcePolicy):
            raise ValueError("source_policy must be a SourcePolicy")
        _string(self.fallback_reason, "fallback_reason", required=False)

        if self.mode == "company_only":
            if len(self.companies) != 1:
                raise ValueError("company_only requires exactly one company")
            if self.industry is not None:
                raise ValueError("company_only must not include industry")
        elif self.mode == "company_comparison":
            codes = {company.code for company in self.companies}
            if not 2 <= len(self.companies) <= 8 or len(codes) != len(self.companies) or self.industry is not None:
                raise ValueError("company_comparison requires 2 to 8 distinct companies and no industry")
            if any(report_id.split(":", 1)[0] not in codes for report_id in self.report_ids):
                raise ValueError("comparison reports must belong to frozen companies")
        elif self.mode == "company_industry":
            if len(self.companies) != 1 or self.industry is None or not self.report_ids:
                raise ValueError("company_industry requires one company, an industry source, and report_ids")
            company_code = self.companies[0].code
            if not any(report_id.split(":", 1)[0] != company_code for report_id in self.report_ids):
                raise ValueError("company_industry requires at least one peer report")
        else:
            if self.report_ids:
                raise ValueError("whole_corpus requires empty report_ids")
            if self.companies or self.industry is not None:
                raise ValueError("whole_corpus must not include companies or industry")

    @classmethod
    def company_only(cls, code: str, name: str, report_ids: Sequence[str] = ()) -> "Scope":
        return cls("company_only", (CompanyRef(code, name),), tuple(report_ids))

    @classmethod
    def whole_corpus(cls, *, source_policy: SourcePolicy | None = None) -> "Scope":
        return cls("whole_corpus", (), (), source_policy=source_policy or SourcePolicy.local_only())

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "companies": [company.to_dict() for company in self.companies],
            "report_ids": list(self.report_ids),
            "industry": self.industry.to_dict() if self.industry else None,
            "source_policy": self.source_policy.to_dict(),
            "fallback_reason": self.fallback_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Scope":
        data = _mapping(data, "scope")
        industry_data = data.get("industry")
        if industry_data is not None and not isinstance(industry_data, Mapping):
            raise ValueError("industry must be a JSON object or null")
        return cls(
            mode=_string(data.get("mode"), "scope mode"),
            companies=tuple(CompanyRef.from_dict(item) for item in _sequence(data.get("companies", []), "companies")),
            report_ids=_strings(data.get("report_ids", []), "report_ids"),
            industry=IndustryRef.from_dict(industry_data) if industry_data is not None else None,
            source_policy=SourcePolicy.from_dict(data.get("source_policy", {})),
            fallback_reason=_string(data.get("fallback_reason", ""), "fallback_reason", required=False),
        )


@dataclass(frozen=True)
class IntentDecision:
    """Bounded question classification.  Unknown model output fails closed."""

    intent: IntentName = "report_fact"
    confidence: str = "low"
    needs_local_pdf: bool = True
    needs_market_data: bool = False
    needs_web: bool = False
    comparison_periods: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.intent not in _INTENTS:
            raise ValueError("intent must be supported")
        if self.confidence not in {"low", "medium", "high"}:
            raise ValueError("intent confidence must be low, medium, or high")
        if not all(isinstance(value, bool) for value in (self.needs_local_pdf, self.needs_market_data, self.needs_web)):
            raise ValueError("intent needs fields must be boolean")
        if not isinstance(self.comparison_periods, tuple):
            raise ValueError("comparison_periods must be a tuple")
        for period in self.comparison_periods:
            _string(period, "comparison_period")

    def to_dict(self) -> dict[str, Any]:
        return {"intent": self.intent, "confidence": self.confidence, "needs_local_pdf": self.needs_local_pdf,
                "needs_market_data": self.needs_market_data, "needs_web": self.needs_web,
                "comparison_periods": list(self.comparison_periods)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "IntentDecision":
        data = _mapping(data, "intent decision")
        intent = data.get("intent")
        if intent not in _INTENTS:
            return cls()
        try:
            return cls(intent=intent, confidence=data.get("confidence", "low"),
                       needs_local_pdf=data.get("needs_local_pdf", True),
                       needs_market_data=data.get("needs_market_data", False),
                       needs_web=data.get("needs_web", False),
                       comparison_periods=_strings(data.get("comparison_periods", []), "comparison_periods"))
        except ValueError:
            return cls()


@dataclass(frozen=True)
class ToolPolicy:
    intent: IntentName
    allowed_tools: tuple[str, ...] = ()
    max_calls: int = 0
    max_rounds: int = 0
    timeout_seconds: int = 30
    source_policy: SourcePolicy = field(default_factory=SourcePolicy.local_only)
    fallback_message: str = ""

    def __post_init__(self) -> None:
        if self.intent not in _INTENTS:
            raise ValueError("tool policy intent must be supported")
        if not isinstance(self.allowed_tools, tuple) or not all(isinstance(item, str) and item for item in self.allowed_tools):
            raise ValueError("allowed_tools must be a tuple of names")
        if any(isinstance(value, bool) or not isinstance(value, int) or value < 0 for value in (self.max_calls, self.max_rounds)):
            raise ValueError("tool budgets must be non-negative integers")
        if isinstance(self.timeout_seconds, bool) or not isinstance(self.timeout_seconds, int) or not 1 <= self.timeout_seconds <= 30:
            raise ValueError("timeout_seconds must be between 1 and 30")
        if not isinstance(self.source_policy, SourcePolicy):
            raise ValueError("tool policy source_policy must be a SourcePolicy")
        _string(self.fallback_message, "fallback_message", required=False)

    def to_dict(self) -> dict[str, Any]:
        return {"intent": self.intent, "allowed_tools": list(self.allowed_tools), "max_calls": self.max_calls,
                "max_rounds": self.max_rounds, "timeout_seconds": self.timeout_seconds,
                "source_policy": self.source_policy.to_dict(), "fallback_message": self.fallback_message}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolPolicy":
        data = _mapping(data, "tool policy")
        return cls(intent=_string(data.get("intent"), "tool policy intent"),
                   allowed_tools=_strings(data.get("allowed_tools", []), "allowed_tools"),
                   max_calls=data.get("max_calls", 0), max_rounds=data.get("max_rounds", 0),
                   timeout_seconds=data.get("timeout_seconds", 30),
                   source_policy=SourcePolicy.from_dict(data.get("source_policy", {})),
                   fallback_message=_string(data.get("fallback_message", ""), "fallback_message", required=False))


@dataclass(frozen=True)
class Fact:
    metric: str
    value: float
    unit: str
    period: str
    period_kind: str
    entity_scope: str
    company_code: str
    source_type: str
    evidence_ids: tuple[str, ...]
    verification: FactVerification = "unavailable"
    as_of: str = ""
    original_value: float | None = None
    original_unit: str = ""
    # A sentinel distinguishes newly constructed facts from historical payloads
    # whose absent ID must remain empty and therefore non-saveable.
    id: str = field(default=_FACT_ID_UNSET)  # type: ignore[arg-type]
    source_category: FactSourceCategory = "unknown"
    derived_from_ids: tuple[str, ...] = ()
    formula: str = ""

    def __post_init__(self) -> None:
        for name in ("metric", "unit", "period", "period_kind", "entity_scope", "company_code", "source_type"):
            _string(getattr(self, name), name)
        if isinstance(self.value, bool) or not isinstance(self.value, Real) or not isfinite(self.value):
            raise ValueError("value must be a finite number")
        if not isinstance(self.evidence_ids, tuple) or not self.evidence_ids:
            raise ValueError("evidence_ids must be a non-empty tuple")
        for evidence_id in self.evidence_ids:
            _string(evidence_id, "evidence_id")
        if self.verification not in _FACT_VERIFICATIONS:
            raise ValueError(f"verification must be one of {sorted(_FACT_VERIFICATIONS)}")
        _string(self.as_of, "as_of", required=False)
        if self.original_value is not None and (isinstance(self.original_value, bool) or not isinstance(self.original_value, Real) or not isfinite(self.original_value)):
            raise ValueError("original_value must be a finite number or null")
        _string(self.original_unit, "original_unit", required=False)
        if not isinstance(self.source_category, str) or self.source_category not in {"local_pdf", "market", "mcp", "web", "unknown"}:
            raise ValueError("source_category is unsupported")
        if not isinstance(self.derived_from_ids, tuple) or any(
            not isinstance(item, str) or not item.startswith("fact_") for item in self.derived_from_ids
        ):
            raise ValueError("derived_from_ids must be a tuple of fact ids")
        if self.derived_from_ids:
            if self.source_type != "derived":
                raise ValueError("derived inputs require derived source_type")
            if len(set(self.derived_from_ids)) < 2:
                raise ValueError("derived facts require at least two distinct input facts")
            if not self.formula:
                raise ValueError("derived facts require a formula")
        elif self.source_type == "derived":
            raise ValueError("derived facts require input fact ids")
        elif self.formula:
            raise ValueError("formula is only valid for derived facts")
        _string(self.formula, "formula", required=False)
        if self.id is _FACT_ID_UNSET:
            object.__setattr__(
                self,
                "id",
                make_fact_id(
                    self.metric, self.value, self.unit, self.period, self.period_kind,
                    self.entity_scope, self.company_code, self.evidence_ids,
                    source_category=self.source_category,
                    derived_from_ids=self.derived_from_ids,
                    formula=self.formula,
                ),
            )
        elif not isinstance(self.id, str):
            raise ValueError("fact id must be a string")
        elif self.id and not self.id.startswith("fact_"):
            raise ValueError("fact id must begin with fact_")
        if self.source_type in {"tool", "web"} and not self.as_of and self.verification != "unavailable":
            raise ValueError("external facts without as_of must be unavailable")

    @classmethod
    def from_tool(
        cls,
        *,
        metric: str,
        value: float,
        unit: str,
        tool: "ToolArtifact",
        period: str = "as_of",
        period_kind: str = "point_in_time",
        entity_scope: str = "unknown",
        company_code: str = "unknown",
    ) -> "Fact":
        if not isinstance(tool, ToolArtifact):
            raise ValueError("tool must be a ToolArtifact")
        return cls(
            metric=metric,
            value=value,
            unit=unit,
            period=period,
            period_kind=period_kind,
            entity_scope=entity_scope,
            company_code=company_code,
            source_type="tool",
            evidence_ids=(f"tool:{tool.provider}:{tool.tool_name}",),
            verification="reference" if tool.as_of else "unavailable",
            as_of=tool.as_of,
            source_category=("market" if tool.provider in {"tencent", "akshare"} else
                             "mcp" if tool.provider in {"mcp", "stock-data-mcp"} else
                             "web" if tool.provider in {"web", "web_search", "deepseek_search"} else "unknown"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "metric": self.metric,
            "value": self.value,
            "unit": self.unit,
            "period": self.period,
            "period_kind": self.period_kind,
            "entity_scope": self.entity_scope,
            "company_code": self.company_code,
            "source_type": self.source_type,
            "evidence_ids": list(self.evidence_ids),
            "verification": self.verification,
            "as_of": self.as_of,
            "original_value": self.original_value,
            "original_unit": self.original_unit,
            "id": self.id,
            "source_category": self.source_category,
            "derived_from_ids": list(self.derived_from_ids),
            "formula": self.formula,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "Fact":
        data = _mapping(data, "fact")
        return cls(
            metric=_string(data.get("metric"), "metric"),
            value=data.get("value"),
            unit=_string(data.get("unit"), "unit"),
            period=_string(data.get("period"), "period"),
            period_kind=_string(data.get("period_kind"), "period_kind"),
            entity_scope=_string(data.get("entity_scope"), "entity_scope"),
            company_code=_string(data.get("company_code"), "company_code"),
            source_type=_string(data.get("source_type"), "source_type"),
            evidence_ids=_strings(data.get("evidence_ids", []), "evidence_ids"),
            verification=_string(data.get("verification", "unavailable"), "verification"),
            as_of=_string(data.get("as_of", ""), "as_of", required=False),
            original_value=data.get("original_value"),
            original_unit=_string(data.get("original_unit", ""), "original_unit", required=False),
            id=_string(data.get("id", ""), "fact id", required=False),
            source_category=data.get("source_category", "unknown"),
            derived_from_ids=_strings(data.get("derived_from_ids", []), "derived_from_ids"),
            formula=_string(data.get("formula", ""), "formula", required=False),
        )


@dataclass(frozen=True)
class EvidenceArtifact:
    source: str
    report_id: str = ""
    pdf_filename: str = ""
    page: int | None = None
    snippet: str = ""
    pdf_url: str | None = None
    availability: str = "available"
    url: str = ""
    title: str = ""
    published_at: str = ""
    fetched_at: str = ""

    _SOURCES: ClassVar[frozenset[str]] = frozenset(("pdf", "web"))

    def __post_init__(self) -> None:
        if self.source not in self._SOURCES:
            raise ValueError("evidence source must be pdf or web")
        for name in ("report_id", "pdf_filename", "snippet", "availability", "url", "title", "published_at", "fetched_at"):
            _string(getattr(self, name), name, required=False)
        if self.pdf_url is not None:
            _string(self.pdf_url, "pdf_url")
        if self.source == "pdf":
            if not self.report_id or not self.pdf_filename or not self.snippet:
                raise ValueError("pdf evidence requires report_id, pdf_filename, and snippet")
            if isinstance(self.page, bool) or not isinstance(self.page, int) or self.page <= 0:
                raise ValueError("pdf evidence page must be a positive integer")
        else:
            if self.page is not None:
                raise ValueError("web evidence must not include page")
            if not self.url or not self.title or not self.snippet or not self.fetched_at:
                raise ValueError("web evidence requires url, title, snippet, and fetched_at")
            parsed = urlparse(self.url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise ValueError("web evidence url must use http or https")

    @classmethod
    def pdf(
        cls,
        report_id: str,
        pdf_filename: str,
        page: int,
        snippet: str,
        *,
        pdf_url: str | None = None,
        availability: str = "available",
    ) -> "EvidenceArtifact":
        return cls(
            source="pdf",
            report_id=report_id,
            pdf_filename=pdf_filename,
            page=page,
            snippet=snippet,
            pdf_url=pdf_url,
            availability=availability,
        )

    @classmethod
    def web(
        cls,
        url: str,
        title: str,
        snippet: str,
        *,
        published_at: str = "",
        fetched_at: str = "",
    ) -> "EvidenceArtifact":
        return cls(
            source="web",
            url=url,
            title=title,
            snippet=snippet,
            published_at=published_at,
            fetched_at=fetched_at,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "report_id": self.report_id,
            "pdf_filename": self.pdf_filename,
            "page": self.page,
            "snippet": self.snippet,
            "pdf_url": self.pdf_url,
            "availability": self.availability,
            "url": self.url,
            "title": self.title,
            "published_at": self.published_at,
            "fetched_at": self.fetched_at,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvidenceArtifact":
        data = _mapping(data, "evidence artifact")
        page = data.get("page")
        if page is not None and (isinstance(page, bool) or not isinstance(page, int)):
            raise ValueError("page must be an integer or null")
        pdf_url = data.get("pdf_url")
        if pdf_url is not None and not isinstance(pdf_url, str):
            raise ValueError("pdf_url must be a string or null")
        return cls(
            source=_string(data.get("source"), "source"),
            report_id=_string(data.get("report_id", ""), "report_id", required=False),
            pdf_filename=_string(data.get("pdf_filename", ""), "pdf_filename", required=False),
            page=page,
            snippet=_string(data.get("snippet", ""), "snippet", required=False),
            pdf_url=pdf_url,
            availability=_string(data.get("availability", "available"), "availability", required=False),
            url=_string(data.get("url", ""), "url", required=False),
            title=_string(data.get("title", ""), "title", required=False),
            published_at=_string(data.get("published_at", ""), "published_at", required=False),
            fetched_at=_string(data.get("fetched_at", ""), "fetched_at", required=False),
        )


@dataclass(frozen=True)
class ToolArtifact:
    provider: str
    tool_name: str
    as_of: str = ""
    status: str = "failed"
    arguments_summary: str = ""
    result_summary: str = ""
    fetched_at: str = ""
    source_id: str = ""

    def __post_init__(self) -> None:
        _string(self.provider, "tool provider")
        _string(self.tool_name, "tool_name")
        _string(self.as_of, "as_of", required=False)
        _string(self.status, "tool status")
        _string(self.arguments_summary, "arguments_summary", required=False)
        _string(self.result_summary, "result_summary", required=False)
        _string(self.fetched_at, "fetched_at", required=False)
        _string(self.source_id, "source_id", required=False)
        if self.status not in {"success", "partial", "failed", "unavailable"}:
            raise ValueError("unsupported tool status")
        if self.status == "success" and not self.as_of:
            raise ValueError("successful tool artifact requires as_of")

    def to_dict(self) -> dict[str, str]:
        return {
            "provider": self.provider,
            "tool_name": self.tool_name,
            "as_of": self.as_of,
            "status": self.status,
            "arguments_summary": self.arguments_summary,
            "result_summary": self.result_summary,
            "fetched_at": self.fetched_at,
            "source_id": self.source_id,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ToolArtifact":
        data = _mapping(data, "tool artifact")
        return cls(
            provider=_string(data.get("provider"), "tool provider"),
            tool_name=_string(data.get("tool_name"), "tool_name"),
            as_of=_string(data.get("as_of", ""), "as_of", required=False),
            status=_string(data.get("status", "failed"), "tool status"),
            arguments_summary=_string(data.get("arguments_summary", ""), "arguments_summary", required=False),
            result_summary=_string(data.get("result_summary", ""), "result_summary", required=False),
            fetched_at=_string(data.get("fetched_at", ""), "fetched_at", required=False),
            source_id=_string(data.get("source_id", ""), "source_id", required=False),
        )


@dataclass(frozen=True)
class FactConflict:
    metric: str
    facts: tuple[Fact, ...]
    reason: str

    def __post_init__(self) -> None:
        _string(self.metric, "conflict metric")
        if not isinstance(self.facts, tuple) or len(self.facts) < 2 or not all(isinstance(fact, Fact) for fact in self.facts):
            raise ValueError("conflict facts must contain at least two Facts")
        _string(self.reason, "conflict reason")

    def to_dict(self) -> dict[str, Any]:
        return {"metric": self.metric, "facts": [fact.to_dict() for fact in self.facts], "reason": self.reason}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "FactConflict":
        data = _mapping(data, "fact conflict")
        return cls(metric=_string(data.get("metric"), "conflict metric"),
                   facts=tuple(Fact.from_dict(item) for item in _sequence(data.get("facts", []), "conflict facts")),
                   reason=_string(data.get("reason"), "conflict reason"))


@dataclass(frozen=True)
class VerificationIssue:
    code: str
    severity: str
    message: str
    fact_ids: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in ("code", "severity", "message"):
            _string(getattr(self, name), name)
        for name in ("fact_ids", "artifact_ids"):
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise ValueError(f"{name} must be a tuple")
            for value in values:
                _string(value, name[:-1])

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "message": self.message,
                "fact_ids": list(self.fact_ids), "artifact_ids": list(self.artifact_ids)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VerificationIssue":
        data = _mapping(data, "verification issue")
        return cls(code=_string(data.get("code"), "code"), severity=_string(data.get("severity"), "severity"),
                   message=_string(data.get("message"), "message"), fact_ids=_strings(data.get("fact_ids", []), "fact_ids"),
                   artifact_ids=_strings(data.get("artifact_ids", []), "artifact_ids"))


@dataclass(frozen=True)
class VerificationReport:
    status: VerificationStatus
    issues: tuple[VerificationIssue, ...] = ()
    supported_fact_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in _VERIFICATION_STATUSES:
            raise ValueError("verification status must be passed, partial, or blocked")
        if not isinstance(self.issues, tuple) or not all(isinstance(issue, VerificationIssue) for issue in self.issues):
            raise ValueError("issues must be a tuple of VerificationIssue")
        if not isinstance(self.supported_fact_ids, tuple):
            raise ValueError("supported_fact_ids must be a tuple")
        for fact_id in self.supported_fact_ids:
            _string(fact_id, "supported_fact_id")

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "issues": [issue.to_dict() for issue in self.issues],
                "supported_fact_ids": list(self.supported_fact_ids)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "VerificationReport":
        data = _mapping(data, "verification report")
        return cls(status=_string(data.get("status"), "verification status"),
                   issues=tuple(VerificationIssue.from_dict(item) for item in _sequence(data.get("issues", []), "issues")),
                   supported_fact_ids=_strings(data.get("supported_fact_ids", []), "supported_fact_ids"))


@dataclass(frozen=True)
class AnswerRun:
    content: str
    status: AnswerStatus
    scope: Scope | None = None
    facts: tuple[Fact, ...] = ()
    conflicts: tuple[FactConflict, ...] = ()
    intent_decision: IntentDecision | None = None
    tool_policy: ToolPolicy | None = None
    verification_report: VerificationReport | None = None
    artifacts: tuple[EvidenceArtifact, ...] = ()
    tool_artifacts: tuple[ToolArtifact, ...] = ()
    retrieval_report_ids: tuple[str, ...] = ()
    id: str = ""
    # M3 keeps the full, resumable ResearchRun in ChatStore.  AnswerRun only
    # carries this stable reference and a user-safe summary for old clients.
    research_run_id: str = ""
    research_summary: Mapping[str, Any] | None = field(default=None, hash=False)
    created_at: str = ""
    completed_at: str = ""
    elapsed_seconds: float | None = None
    model: str = ""
    legacy_evidence_unavailable: bool = False
    # 补充授权摘要：仅候选人可读字段与结果摘要，不含 URL、路径或模型原始参数。
    # 映射字段不参与哈希，AnswerRun 仍可用于集合与字典键。
    supplement: Mapping[str, Any] | None = field(default=None, hash=False)
    # 用户可复核的执行摘要；禁止模型推理、提示词、原始参数和原始 JSON。
    execution_plan: Mapping[str, Any] | None = field(default=None, hash=False)
    execution_steps: tuple[Mapping[str, Any], ...] = field(default_factory=tuple, hash=False)
    source_summary: Mapping[str, str] = field(default_factory=dict, hash=False)
    plan_status: str = ""
    knowledge_basis: str = ""
    # Safe structural metadata only; provenance is checked by the runtime.
    analysis_coverage: AnalysisCoverage | None = None
    analysis_assessment: AnalysisAssessment | None = None
    inherited_from_run_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _string(self.content, "content", required=False)
        if self.status not in _ANSWER_STATUSES:
            raise ValueError(f"answer status must be one of {sorted(_ANSWER_STATUSES)}")
        if self.scope is not None and not isinstance(self.scope, Scope):
            raise ValueError("scope must be a Scope or null")
        for name, model_type in (("facts", Fact), ("conflicts", FactConflict), ("artifacts", EvidenceArtifact), ("tool_artifacts", ToolArtifact)):
            values = getattr(self, name)
            if not isinstance(values, tuple) or not all(isinstance(value, model_type) for value in values):
                raise ValueError(f"{name} must be a tuple of {model_type.__name__}")
        if self.intent_decision is not None and not isinstance(self.intent_decision, IntentDecision):
            raise ValueError("intent_decision must be an IntentDecision or null")
        if self.tool_policy is not None and not isinstance(self.tool_policy, ToolPolicy):
            raise ValueError("tool_policy must be a ToolPolicy or null")
        if self.verification_report is not None and not isinstance(self.verification_report, VerificationReport):
            raise ValueError("verification_report must be a VerificationReport or null")
        if not isinstance(self.retrieval_report_ids, tuple):
            raise ValueError("retrieval_report_ids must be a tuple")
        for report_id in self.retrieval_report_ids:
            _string(report_id, "retrieval_report_id")
        for name in ("id", "research_run_id", "created_at", "completed_at", "model"):
            _string(getattr(self, name), name, required=False)
        if self.research_summary is not None:
            if not isinstance(self.research_summary, Mapping):
                raise ValueError("research_summary must be a JSON object or null")
            forbidden = {"reasoning", "chain_of_thought", "prompt", "raw_arguments", "vector_distance"}
            if forbidden.intersection(self.research_summary):
                raise ValueError("research_summary must not include internal data")
            object.__setattr__(self, "research_summary", dict(self.research_summary))
        if self.elapsed_seconds is not None and (
            isinstance(self.elapsed_seconds, bool)
            or not isinstance(self.elapsed_seconds, Real)
            or not isfinite(self.elapsed_seconds)
        ):
            raise ValueError("elapsed_seconds must be a finite number or null")
        if not isinstance(self.legacy_evidence_unavailable, bool):
            raise ValueError("legacy_evidence_unavailable must be a boolean")
        if self.legacy_evidence_unavailable and (self.facts or self.artifacts or self.tool_artifacts):
            raise ValueError("legacy runs must not fabricate evidence artifacts")
        if self.supplement is not None:
            if not isinstance(self.supplement, Mapping):
                raise ValueError("supplement must be a JSON object or null")
            object.__setattr__(self, "supplement", _normalize_supplement(self.supplement))
        forbidden = {"reasoning", "chain_of_thought", "prompt", "raw_arguments", "raw_json"}
        if self.execution_plan is not None:
            if not isinstance(self.execution_plan, Mapping) or forbidden.intersection(self.execution_plan):
                raise ValueError("execution_plan must be a safe JSON object")
            object.__setattr__(self, "execution_plan", dict(self.execution_plan))
        if not isinstance(self.execution_steps, tuple) or not all(isinstance(item, Mapping) and not forbidden.intersection(item) for item in self.execution_steps):
            raise ValueError("execution_steps must be safe JSON objects")
        object.__setattr__(self, "execution_steps", tuple(dict(item) for item in self.execution_steps))
        if not isinstance(self.source_summary, Mapping) or not all(isinstance(key, str) and isinstance(value, str) for key, value in self.source_summary.items()):
            raise ValueError("source_summary must be a string mapping")
        object.__setattr__(self, "source_summary", dict(self.source_summary))
        if not isinstance(self.plan_status, str):
            raise ValueError("plan_status must be a string")
        if self.analysis_coverage is not None and not isinstance(self.analysis_coverage, AnalysisCoverage):
            raise ValueError("analysis_coverage must be an AnalysisCoverage or null")
        if (not isinstance(self.inherited_from_run_ids, tuple) or len(self.inherited_from_run_ids) > 4
                or any(not isinstance(item, str) or not item.strip() or len(item) > 256 for item in self.inherited_from_run_ids)
                or len(set(self.inherited_from_run_ids)) != len(self.inherited_from_run_ids)):
            raise ValueError("inherited_from_run_ids must contain at most four unique IDs")
        for run_id in self.inherited_from_run_ids:
            _string(run_id, "inherited_from_run_id")
        if self.analysis_assessment is not None:
            if not isinstance(self.analysis_assessment, AnalysisAssessment):
                raise ValueError("analysis_assessment must be an AnalysisAssessment or null")
            usable = {fact.id for fact in self.facts if fact.id and fact.verification in {"verified", "reference"}}
            usable.update(source.source_id for source in self.tool_artifacts
                          if source.source_id and source.status in {"success", "partial"})
            for artifact in self.artifacts:
                if artifact.availability == "available":
                    usable.update(artifact_evidence_ids(artifact))
            if not set(self.analysis_assessment.support_ids).issubset(usable):
                raise ValueError("analysis_assessment support IDs must refer to usable run evidence")
        if self.status == "completed" and self.analysis_coverage is not None and not self.analysis_coverage.complete:
            # Missing required tasks cannot be reported as a complete answer,
            # including when restoring persisted runs. Preserve usable content.
            object.__setattr__(self, "status", "partial")
        if self.knowledge_basis not in {"", "model_knowledge_unretrieved"}:
            raise ValueError("knowledge_basis is unsupported")
        if self.knowledge_basis and (self.facts or self.artifacts or self.tool_artifacts):
            raise ValueError("knowledge_basis must not claim retrieved sources")
        if self.knowledge_basis and (self.inherited_from_run_ids or self.analysis_assessment):
            raise ValueError("knowledge_basis must not claim inherited evidence or an evidence-based assessment")

    def to_dict(self) -> dict[str, Any]:
        return {
            "content": self.content,
            "status": self.status,
            "scope": self.scope.to_dict() if self.scope else None,
            "facts": [fact.to_dict() for fact in self.facts],
            "conflicts": [conflict.to_dict() for conflict in self.conflicts],
            "intent_decision": self.intent_decision.to_dict() if self.intent_decision else None,
            "tool_policy": self.tool_policy.to_dict() if self.tool_policy else None,
            "verification_report": self.verification_report.to_dict() if self.verification_report else None,
            "artifacts": [artifact.to_dict() for artifact in self.artifacts],
            "tool_artifacts": [artifact.to_dict() for artifact in self.tool_artifacts],
            "retrieval_report_ids": list(self.retrieval_report_ids),
            "id": self.id,
            "research_run_id": self.research_run_id,
            "research_summary": dict(self.research_summary) if self.research_summary is not None else None,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "elapsed_seconds": self.elapsed_seconds,
            "model": self.model,
            "legacy_evidence_unavailable": self.legacy_evidence_unavailable,
            "supplement": _supplement_to_json(self.supplement) if self.supplement is not None else None,
            "execution_plan": dict(self.execution_plan) if self.execution_plan is not None else None,
            "execution_steps": [dict(item) for item in self.execution_steps],
            "source_summary": dict(self.source_summary),
            "plan_status": self.plan_status,
            "knowledge_basis": self.knowledge_basis,
            "analysis_coverage": self.analysis_coverage.to_dict() if self.analysis_coverage is not None else None,
            "analysis_assessment": self.analysis_assessment.to_dict() if self.analysis_assessment is not None else None,
            "inherited_from_run_ids": list(self.inherited_from_run_ids),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "AnswerRun":
        data = _mapping(data, "answer run")
        scope_data = data.get("scope")
        if scope_data is not None and not isinstance(scope_data, Mapping):
            raise ValueError("scope must be a JSON object or null")
        elapsed_seconds = data.get("elapsed_seconds")
        if elapsed_seconds is not None and (
            isinstance(elapsed_seconds, bool)
            or not isinstance(elapsed_seconds, Real)
            or not isfinite(elapsed_seconds)
        ):
            raise ValueError("elapsed_seconds must be a finite number or null")
        legacy = data.get("legacy_evidence_unavailable", False)
        if not isinstance(legacy, bool):
            raise ValueError("legacy_evidence_unavailable must be a boolean")
        return cls(
            content=_string(data.get("content", ""), "content", required=False),
            status=_string(data.get("status"), "answer status"),
            scope=Scope.from_dict(scope_data) if scope_data is not None else None,
            facts=tuple(Fact.from_dict(item) for item in _sequence(data.get("facts", []), "facts")),
            conflicts=tuple(FactConflict.from_dict(item) for item in _sequence(data.get("conflicts", []), "conflicts")),
            intent_decision=IntentDecision.from_dict(_mapping(data["intent_decision"], "intent_decision")) if data.get("intent_decision") is not None else None,
            tool_policy=ToolPolicy.from_dict(_mapping(data["tool_policy"], "tool_policy")) if data.get("tool_policy") is not None else None,
            verification_report=VerificationReport.from_dict(_mapping(data["verification_report"], "verification_report")) if data.get("verification_report") is not None else None,
            artifacts=tuple(EvidenceArtifact.from_dict(item) for item in _sequence(data.get("artifacts", []), "artifacts")),
            tool_artifacts=tuple(ToolArtifact.from_dict(item) for item in _sequence(data.get("tool_artifacts", []), "tool_artifacts")),
            retrieval_report_ids=_strings(data.get("retrieval_report_ids", []), "retrieval_report_ids"),
            id=_string(data.get("id", ""), "id", required=False),
            research_run_id=_string(data.get("research_run_id", ""), "research_run_id", required=False),
            research_summary=_mapping(data["research_summary"], "research_summary") if data.get("research_summary") is not None else None,
            created_at=_string(data.get("created_at", ""), "created_at", required=False),
            completed_at=_string(data.get("completed_at", ""), "completed_at", required=False),
            elapsed_seconds=elapsed_seconds,
            model=_string(data.get("model", ""), "model", required=False),
            legacy_evidence_unavailable=legacy,
            supplement=data.get("supplement"),
            execution_plan=_mapping(data["execution_plan"], "execution_plan") if data.get("execution_plan") is not None else None,
            execution_steps=tuple(_mapping(item, "execution_steps") for item in data.get("execution_steps", [])),
            source_summary=_mapping(data.get("source_summary", {}), "source_summary"),
            plan_status=_string(data.get("plan_status", ""), "plan_status", required=False),
            knowledge_basis=_string(data.get("knowledge_basis", ""), "knowledge_basis", required=False),
            analysis_coverage=AnalysisCoverage.from_dict(data["analysis_coverage"]) if data.get("analysis_coverage") is not None else None,
            analysis_assessment=AnalysisAssessment.from_dict(data["analysis_assessment"]) if data.get("analysis_assessment") is not None else None,
            inherited_from_run_ids=_strings(data.get("inherited_from_run_ids", []), "inherited_from_run_ids"),
        )


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str
    run: AnswerRun | None = None
    created_at: str = ""

    def __post_init__(self) -> None:
        if self.role not in {"user", "assistant"}:
            raise ValueError("chat message role must be user or assistant")
        _string(self.content, "content", required=False)
        if self.run is not None and not isinstance(self.run, AnswerRun):
            raise ValueError("run must be an AnswerRun or null")
        if self.role == "user" and self.run is not None:
            raise ValueError("user messages must not include an answer run")
        if self.run is not None and self.content != self.run.content:
            raise ValueError("assistant message content must match answer run content")
        if self.created_at:
            try:
                parsed = datetime.fromisoformat(self.created_at)
            except (TypeError, ValueError) as exc:
                raise ValueError("message created_at must be an ISO timestamp") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("message created_at must include a timezone")

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"role": self.role, "content": self.content}
        if self.run is not None:
            data["run"] = self.run.to_dict()
        if self.created_at:
            data["created_at"] = self.created_at
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ChatMessage":
        data = _mapping(data, "chat message")
        role = _string(data.get("role"), "role")
        content = _string(data.get("content", ""), "content", required=False)
        created_at = _string(data.get("created_at", ""), "created_at", required=False)
        run_data = data.get("run")
        if run_data is not None:
            return cls(role=role, content=content, run=AnswerRun.from_dict(_mapping(run_data, "run")),
                       created_at=created_at)
        if role == "assistant":
            return cls(
                role=role,
                content=content,
                run=AnswerRun(
                    content=content,
                    status="completed",
                    legacy_evidence_unavailable=True,
                ),
                created_at=created_at,
            )
        return cls(role=role, content=content, created_at=created_at)
