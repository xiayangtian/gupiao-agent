"""Versioned coverage data contract, independent of providers and storage.

This validates structure, not evidence provenance or tool authorization. Only the
server may assign statuses after checking the task's verified evidence.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Any, Mapping


class AnalysisTaskKind(str, Enum):
    QUOTE = "quote"
    TREND = "trend"
    REPORT_DISCLOSURE = "report_disclosure"
    BUSINESS = "business"
    FINANCIALS = "financials"
    VALUATION = "valuation"
    INDUSTRY = "industry"
    EVENT = "event"
    RISK = "risk"
    BREADTH = "breadth"
    FUND_FLOW = "fund_flow"


class CoverageStatus(str, Enum):
    COVERED = "covered"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"
    NEEDS_CLARIFICATION = "needs_clarification"


class MissingReason(str, Enum):
    SOURCE_UNAVAILABLE = "source_unavailable"
    SOURCE_FAILED = "source_failed"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"
    BUDGET_EXHAUSTED = "budget_exhausted"
    SCOPE_UNRESOLVED = "scope_unresolved"
    CONFLICTING_EVIDENCE = "conflicting_evidence"
    ANSWER_UNREVIEWED = "answer_unreviewed"


# Opaque identifiers only: no URLs, local paths, whitespace or free text.
_SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}\Z")
_ITEM_FIELDS = frozenset({"kind", "required", "status", "evidence_ids", "missing_reason"})
_COVERAGE_FIELDS = frozenset({"version", "items", "complete"})


def _fields(raw: Any, expected: frozenset[str]) -> None:
    if not isinstance(raw, Mapping) or frozenset(raw) != expected:
        # Do not echo untrusted field names or values into errors/logs.
        raise ValueError("invalid coverage fields")


def _enum(enum_type: type[Enum], value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("invalid coverage enum")
    try:
        return enum_type(value)
    except ValueError:
        raise ValueError("invalid coverage enum") from None


@dataclass(frozen=True)
class AnalysisCoverageItem:
    kind: AnalysisTaskKind
    required: bool
    status: CoverageStatus
    evidence_ids: tuple[str, ...] = ()
    missing_reason: MissingReason | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _enum(AnalysisTaskKind, self.kind))
        object.__setattr__(self, "status", _enum(CoverageStatus, self.status))
        if type(self.required) is not bool:
            raise ValueError("coverage required must be boolean")
        if not isinstance(self.evidence_ids, (list, tuple)) or len(self.evidence_ids) > 256:
            raise ValueError("invalid coverage evidence IDs")
        if any(not isinstance(v, str) or not _SAFE_ID.fullmatch(v) for v in self.evidence_ids):
            raise ValueError("invalid coverage evidence ID")
        object.__setattr__(self, "evidence_ids", tuple(dict.fromkeys(self.evidence_ids)))
        if self.missing_reason is not None:
            object.__setattr__(self, "missing_reason", _enum(MissingReason, self.missing_reason))
        if self.status == CoverageStatus.COVERED:
            if not self.evidence_ids or self.missing_reason is not None:
                raise ValueError("covered task requires evidence and no missing reason")
        elif self.missing_reason is None:
            raise ValueError("incomplete task requires a missing reason")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind.value,
            "required": self.required,
            "status": self.status.value,
            "evidence_ids": list(self.evidence_ids),
            "missing_reason": self.missing_reason.value if self.missing_reason else None,
        }

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> AnalysisCoverageItem:
        _fields(raw, _ITEM_FIELDS)
        if not isinstance(raw["evidence_ids"], list):
            raise ValueError("coverage evidence IDs must be an array")
        return cls(**raw)


@dataclass(frozen=True)
class AnalysisCoverage:
    items: tuple[AnalysisCoverageItem, ...]
    version: int = 1

    def __post_init__(self) -> None:
        if type(self.version) is not int or self.version != 1:
            raise ValueError("unsupported coverage version")
        if not isinstance(self.items, (list, tuple)) or not 1 <= len(self.items) <= len(AnalysisTaskKind):
            raise ValueError("invalid coverage items")
        if any(not isinstance(item, AnalysisCoverageItem) for item in self.items):
            raise ValueError("invalid coverage item")
        if len({item.kind for item in self.items}) != len(self.items):
            raise ValueError("duplicate coverage task")
        object.__setattr__(self, "items", tuple(self.items))

    @property
    def complete(self) -> bool:
        return all(item.status == CoverageStatus.COVERED for item in self.items if item.required)

    def to_dict(self) -> dict[str, Any]:
        return {"version": self.version, "items": [item.to_dict() for item in self.items],
                "complete": self.complete}

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> AnalysisCoverage:
        _fields(raw, _COVERAGE_FIELDS)
        if not isinstance(raw["items"], list) or not 1 <= len(raw["items"]) <= len(AnalysisTaskKind):
            raise ValueError("invalid coverage items")
        result = cls(items=tuple(AnalysisCoverageItem.from_dict(item) for item in raw["items"]),
                     version=raw["version"])
        if type(raw["complete"]) is not bool or raw["complete"] != result.complete:
            raise ValueError("inconsistent coverage completeness")
        return result
