"""可追溯分析判断的版本化合同；本模块本身不证明判断正确。"""

from dataclasses import asdict, dataclass
from typing import Mapping

_PROPOSAL_FIELDS = frozenset({
    "version", "main_judgment", "support_ids", "primary_explanation", "alternatives",
    "counterevidence", "watch_conditions", "limitations", "confidence", "confidence_reason",
})
_SERVER_FIELDS = frozenset({"quality_status", "quality_issues", "generation_mode"})


def _text(value, name: str, limit: int, *, required: bool = True) -> str:
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"{name} must be a bounded string")
    return value.strip()


def _strings(value, name: str, count: int, length: int, *, minimum: int = 0) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)) or not minimum <= len(value) <= count:
        raise ValueError(f"{name} must be a bounded array")
    result = tuple(_text(item, name, length) for item in value)
    if len(set(result)) != len(result):
        raise ValueError(f"{name} must not contain duplicates")
    return result


@dataclass(frozen=True)
class AnalysisAssessment:
    version: int
    main_judgment: str
    support_ids: tuple[str, ...]
    primary_explanation: str
    alternatives: tuple[str, ...]
    counterevidence: tuple[str, ...]
    watch_conditions: tuple[str, ...]
    limitations: tuple[str, ...]
    confidence: str
    confidence_reason: str
    quality_status: str = "partial"
    quality_issues: tuple[str, ...] = ()
    generation_mode: str = "model"

    def __post_init__(self):
        if type(self.version) is not int or self.version != 1:
            raise ValueError("unsupported assessment version")
        for name, limit, required in (("main_judgment", 800, True), ("primary_explanation", 1000, False),
                                      ("confidence_reason", 500, True)):
            object.__setattr__(self, name, _text(getattr(self, name), name, limit, required=required))
        for name, maximum, length, minimum in (("support_ids", 16, 256, 1), ("alternatives", 3, 500, 0),
                ("counterevidence", 3, 500, 0), ("watch_conditions", 4, 500, 0),
                ("limitations", 4, 500, 0), ("quality_issues", 16, 100, 0)):
            object.__setattr__(self, name, _strings(getattr(self, name), name, maximum, length, minimum=minimum))
        if not isinstance(self.confidence, str) or self.confidence not in {"high", "medium", "low"}:
            raise ValueError("invalid confidence")
        if not isinstance(self.quality_status, str) or self.quality_status not in {"passed", "partial", "failed"}:
            raise ValueError("invalid quality status")
        if not isinstance(self.generation_mode, str) or self.generation_mode not in {"model", "repaired", "rule_fallback"}:
            raise ValueError("invalid generation mode")

    def to_dict(self) -> dict:
        result = asdict(self)
        for name in ("support_ids", "alternatives", "counterevidence", "watch_conditions", "limitations", "quality_issues"):
            result[name] = list(result[name])
        return result

    @classmethod
    def from_dict(cls, raw: Mapping) -> "AnalysisAssessment":
        if not isinstance(raw, Mapping) or set(raw) != _PROPOSAL_FIELDS | _SERVER_FIELDS:
            raise ValueError("invalid assessment fields")
        return cls(**raw)


def parse_assessment(raw: Mapping, *, allowed_support_ids: frozenset[str]) -> AnalysisAssessment:
    if not isinstance(raw, Mapping) or not _PROPOSAL_FIELDS <= set(raw) or set(raw) - _PROPOSAL_FIELDS - _SERVER_FIELDS:
        raise ValueError("invalid assessment proposal fields")
    if not isinstance(allowed_support_ids, frozenset) or not all(isinstance(item, str) and item for item in allowed_support_ids):
        raise ValueError("allowed_support_ids must be a frozenset of IDs")
    if any(isinstance(value, Mapping) or (isinstance(value, (list, tuple))
            and any(not isinstance(item, str) for item in value)) for value in raw.values()):
        raise ValueError("nested or non-string assessment data is not allowed")
    result = AnalysisAssessment(**{key: raw[key] for key in _PROPOSAL_FIELDS})
    if not set(result.support_ids).issubset(allowed_support_ids):
        raise ValueError("unknown assessment support ID")
    return result
