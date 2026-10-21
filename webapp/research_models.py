"""Immutable, JSON-safe contracts for bounded M3 research runs.

These records deliberately retain business inputs and evidence summaries only.  Model
reasoning, prompts, vector distances and raw tool arguments are never accepted.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timezone
import math
import re
from typing import Any, Literal, Mapping
from uuid import uuid4

from webapp.chat_models import Scope

ResearchStepKind = Literal["retrieve", "normalize", "compare", "tool", "verify", "answer"]
ResearchRunStatus = Literal["planned", "running", "verifying", "completed", "awaiting_input", "partial", "stopped", "failed"]
ResearchStepStatus = Literal["pending", "running", "completed", "stopped", "failed", "skipped"]

_STEP_KINDS = frozenset(("retrieve", "normalize", "compare", "tool", "verify", "answer"))
_RUN_STATUSES = frozenset(("planned", "running", "verifying", "completed", "awaiting_input", "partial", "stopped", "failed"))
_STEP_STATUSES = frozenset(("pending", "running", "completed", "stopped", "failed", "skipped"))
_TERMINAL_RESUMABLE = frozenset(("partial", "stopped", "failed"))
_RESEARCH_CLAIM_KINDS = frozenset((
    "verified_fact", "deterministic_calculation", "evidence_based_inference",
    "scenario_assumption", "unknown_or_unverified",
))
_RESEARCH_CLAIM_STATUSES = frozenset(("supported", "partial", "unsupported", "unverified"))
_RESEARCH_GAP_STATUSES = frozenset(("open", "authorized", "resolved", "blocked", "no_gain"))
_RESEARCH_GAP_SOURCE_KINDS = frozenset(("local_pdf", "market_data", "web"))
_RESEARCH_ITERATION_DECISIONS = frozenset(("started", "continue", "resolved", "no_gain", "duplicate", "blocked", "failed", "stopped"))
_ITERATION_STOP_DECISIONS = frozenset(("no_gain", "duplicate", "blocked", "failed", "stopped"))
_CLAIM_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/#-]{0,255}\Z")
_REASON_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}\Z")
_REQUEST_HASH_RE = re.compile(r"[a-f0-9]{64}\Z")
_FORBIDDEN_INTERNAL_KEYS = frozenset((
    "reasoning", "chain_of_thought", "prompt", "raw_arguments", "vector_distance",
))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: object, name: str, *, empty: bool = False) -> str:
    if not isinstance(value, str) or (not empty and not value.strip()):
        raise ValueError(f"{name} must be a {'possibly empty ' if empty else 'non-empty '}string")
    return value


def _texts(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be an array")
    return tuple(_text(item, f"{name}[]") for item in value)


def _identifier(value: object, name: str) -> str:
    if not isinstance(value, str) or _CLAIM_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} must be a valid identifier")
    return value


def _identifiers(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)):
        raise ValueError(f"{name} must be an array")
    identifiers = tuple(_identifier(item, f"{name}[]") for item in value)
    if len(set(identifiers)) != len(identifiers):
        raise ValueError(f"{name} must contain unique identifiers")
    return identifiers


def _reject_private_fields(value: object, name: str) -> None:
    if isinstance(value, Mapping):
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"{name} object keys must be strings")
        if _FORBIDDEN_INTERNAL_KEYS.intersection(key.lower() for key in value):
            raise ValueError(f"{name} contains non-persistable internal data")
        for nested in value.values():
            _reject_private_fields(nested, name)
    elif isinstance(value, (list, tuple)):
        for nested in value:
            _reject_private_fields(nested, name)


def _reject_unknown_fields(data: Mapping[str, Any], allowed: frozenset[str], name: str) -> None:
    if set(data) - allowed:
        raise ValueError(f"{name} contains unknown fields")


def _safe_json(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object")
    # Explicitly reject internal material even if a caller tries to persist it under
    # a nested artifact envelope.
    forbidden = {"reasoning", "chain_of_thought", "prompt", "raw_arguments", "vector_distance"}
    if forbidden.intersection(value):
        raise ValueError(f"{name} contains non-persistable internal data")
    return {str(key): item for key, item in value.items()}


@dataclass(frozen=True)
class ResearchStep:
    id: str
    kind: ResearchStepKind
    label: str
    depends_on: tuple[str, ...] = ()
    acceptance: tuple[str, ...] = ()
    report_ids: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _text(self.id, "step id")
        if self.kind not in _STEP_KINDS:
            raise ValueError("unsupported research step kind")
        _text(self.label, "step label")
        for name in ("depends_on", "acceptance", "report_ids", "tools"):
            if not isinstance(getattr(self, name), tuple):
                raise ValueError(f"{name} must be a tuple")
            _texts(getattr(self, name), name)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "kind": self.kind, "label": self.label,
                "depends_on": list(self.depends_on), "acceptance": list(self.acceptance),
                "report_ids": list(self.report_ids), "tools": list(self.tools)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchStep":
        if not isinstance(data, Mapping):
            raise ValueError("research step must be an object")
        return cls(_text(data.get("id"), "step id"), _text(data.get("kind"), "step kind"),
                   _text(data.get("label"), "step label"), _texts(data.get("depends_on", []), "depends_on"),
                   _texts(data.get("acceptance", []), "acceptance"), _texts(data.get("report_ids", []), "report_ids"),
                   _texts(data.get("tools", []), "tools"))


@dataclass(frozen=True)
class ResearchPlan:
    objective: str
    scope: Scope
    steps: tuple[ResearchStep, ...]
    acceptance: tuple[str, ...]

    def __post_init__(self) -> None:
        _text(self.objective, "objective")
        if not isinstance(self.scope, Scope):
            raise ValueError("scope must be a Scope")
        if not isinstance(self.steps, tuple) or not self.steps or len(self.steps) > 8:
            raise ValueError("steps must contain one to eight ResearchStep records")
        if not all(isinstance(step, ResearchStep) for step in self.steps):
            raise ValueError("steps must be ResearchStep records")
        ids = [step.id for step in self.steps]
        if len(set(ids)) != len(ids):
            raise ValueError("research step ids must be unique")
        if not isinstance(self.acceptance, tuple) or not self.acceptance:
            raise ValueError("acceptance must be a non-empty tuple")
        _texts(self.acceptance, "acceptance")

    def to_dict(self) -> dict[str, Any]:
        return {"objective": self.objective, "scope": self.scope.to_dict(),
                "steps": [step.to_dict() for step in self.steps], "acceptance": list(self.acceptance)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchPlan":
        if not isinstance(data, Mapping):
            raise ValueError("research plan must be an object")
        scope = data.get("scope")
        if not isinstance(scope, Mapping):
            raise ValueError("research plan scope must be an object")
        steps = data.get("steps", [])
        return cls(_text(data.get("objective"), "objective"), Scope.from_dict(scope),
                   tuple(ResearchStep.from_dict(item) for item in steps), _texts(data.get("acceptance", []), "acceptance"))


@dataclass(frozen=True)
class ResearchClaim:
    id: str
    text: str
    kind: str
    fact_ids: tuple[str, ...] = ()
    artifact_ids: tuple[str, ...] = ()
    assumptions: tuple[str, ...] = ()
    status: str = "unverified"

    def __post_init__(self) -> None:
        _identifier(self.id, "claim id")
        _text(self.text, "claim text")
        if self.kind not in _RESEARCH_CLAIM_KINDS:
            raise ValueError("unsupported research claim kind")
        if self.status not in _RESEARCH_CLAIM_STATUSES:
            raise ValueError("unsupported research claim status")
        for name in ("fact_ids", "artifact_ids"):
            identifiers = getattr(self, name)
            if not isinstance(identifiers, tuple):
                raise ValueError(f"{name} must be a tuple")
            _identifiers(identifiers, name)
        if not isinstance(self.assumptions, tuple):
            raise ValueError("assumptions must be a tuple")
        _texts(self.assumptions, "assumptions")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "text": self.text, "kind": self.kind,
            "fact_ids": list(self.fact_ids), "artifact_ids": list(self.artifact_ids),
            "assumptions": list(self.assumptions), "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchClaim":
        if not isinstance(data, Mapping):
            raise ValueError("research claim must be an object")
        _reject_private_fields(data, "research claim")
        _reject_unknown_fields(data, frozenset({
            "id", "text", "kind", "fact_ids", "artifact_ids", "assumptions", "status",
        }), "research claim")
        return cls(
            _identifier(data.get("id"), "claim id"),
            _text(data.get("text"), "claim text"),
            _text(data.get("kind"), "claim kind"),
            _identifiers(data.get("fact_ids", []), "fact_ids"),
            _identifiers(data.get("artifact_ids", []), "artifact_ids"),
            _texts(data.get("assumptions", []), "assumptions"),
            _text(data.get("status"), "claim status"),
        )


@dataclass(frozen=True)
class ResearchAnalysis:
    claims: tuple[ResearchClaim, ...]
    open_gaps: tuple[str, ...]
    summary: str
    schema_version: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported research analysis schema_version")
        if not isinstance(self.claims, tuple) or not all(isinstance(item, ResearchClaim) for item in self.claims):
            raise ValueError("claims must be a tuple of ResearchClaim records")
        if len({claim.id for claim in self.claims}) != len(self.claims):
            raise ValueError("research claim ids must be unique")
        if not isinstance(self.open_gaps, tuple):
            raise ValueError("open_gaps must be a tuple")
        _texts(self.open_gaps, "open_gaps")
        _text(self.summary, "summary", empty=True)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "claims": [claim.to_dict() for claim in self.claims],
            "open_gaps": list(self.open_gaps),
            "summary": self.summary,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchAnalysis":
        if not isinstance(data, Mapping):
            raise ValueError("research analysis must be an object")
        _reject_private_fields(data, "research analysis")
        _reject_unknown_fields(data, frozenset({"schema_version", "claims", "open_gaps", "summary"}), "research analysis")
        claims = data.get("claims", [])
        if not isinstance(claims, (tuple, list)):
            raise ValueError("claims must be an array")
        return cls(
            tuple(ResearchClaim.from_dict(item) for item in claims),
            _texts(data.get("open_gaps", []), "open_gaps"),
            _text(data.get("summary", ""), "summary", empty=True),
            data.get("schema_version", 1),
        )


@dataclass(frozen=True)
class ResearchGap:
    id: str
    claim_ids: tuple[str, ...]
    reason_code: str
    required: bool
    allowed_source_kinds: tuple[str, ...]
    acceptance: tuple[str, ...]
    status: str = "open"
    schema_version: int = 1

    def __post_init__(self) -> None:
        _identifier(self.id, "gap id")
        if not isinstance(self.claim_ids, tuple):
            raise ValueError("claim_ids must be a tuple")
        _identifiers(self.claim_ids, "claim_ids")
        if not isinstance(self.reason_code, str) or _REASON_CODE_RE.fullmatch(self.reason_code) is None:
            raise ValueError("reason_code must be a stable code")
        if not isinstance(self.required, bool):
            raise ValueError("required must be a boolean")
        if not isinstance(self.allowed_source_kinds, tuple):
            raise ValueError("allowed_source_kinds must be a tuple")
        source_kinds = _texts(self.allowed_source_kinds, "allowed_source_kinds")
        if len(set(source_kinds)) != len(source_kinds):
            raise ValueError("allowed_source_kinds must be unique")
        if set(source_kinds) - _RESEARCH_GAP_SOURCE_KINDS:
            raise ValueError("unsupported gap source kind")
        if not isinstance(self.acceptance, tuple) or not self.acceptance:
            raise ValueError("acceptance must be a non-empty tuple")
        _texts(self.acceptance, "acceptance")
        if self.status not in _RESEARCH_GAP_STATUSES:
            raise ValueError("unsupported research gap status")
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported research gap schema_version")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version, "id": self.id,
            "claim_ids": list(self.claim_ids), "reason_code": self.reason_code,
            "required": self.required, "allowed_source_kinds": list(self.allowed_source_kinds),
            "acceptance": list(self.acceptance), "status": self.status,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchGap":
        if not isinstance(data, Mapping):
            raise ValueError("research gap must be an object")
        _reject_private_fields(data, "research gap")
        _reject_unknown_fields(data, frozenset({
            "schema_version", "id", "claim_ids", "reason_code", "required",
            "allowed_source_kinds", "acceptance", "status",
        }), "research gap")
        return cls(
            _identifier(data.get("id"), "gap id"),
            _identifiers(data.get("claim_ids", []), "claim_ids"),
            _text(data.get("reason_code"), "reason_code"),
            data.get("required"),
            _texts(data.get("allowed_source_kinds", []), "allowed_source_kinds"),
            _texts(data.get("acceptance", []), "acceptance"),
            _text(data.get("status", "open"), "gap status"),
            data.get("schema_version", 1),
        )


@dataclass(frozen=True)
class ResearchIteration:
    number: int
    gap_id: str
    step_id: str
    source_kind: str
    request_hash: str
    new_fact_ids: tuple[str, ...]
    new_artifact_ids: tuple[str, ...]
    calls_used: int
    elapsed_seconds: float
    decision: str
    stop_reason: str = ""
    schema_version: int = 1

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int) or self.number < 1:
            raise ValueError("number must be a positive integer")
        _identifier(self.gap_id, "gap_id")
        _identifier(self.step_id, "step_id")
        if self.source_kind not in _RESEARCH_GAP_SOURCE_KINDS:
            raise ValueError("unsupported research iteration source kind")
        if not isinstance(self.request_hash, str) or _REQUEST_HASH_RE.fullmatch(self.request_hash) is None:
            raise ValueError("request_hash must be a lowercase SHA-256 hex digest")
        for name in ("new_fact_ids", "new_artifact_ids"):
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise ValueError(f"{name} must be a tuple")
            _identifiers(values, name)
        if isinstance(self.calls_used, bool) or not isinstance(self.calls_used, int) or self.calls_used < 0:
            raise ValueError("calls_used must be a non-negative integer")
        if (isinstance(self.elapsed_seconds, bool)
                or not isinstance(self.elapsed_seconds, (int, float))
                or not math.isfinite(float(self.elapsed_seconds))
                or self.elapsed_seconds < 0):
            raise ValueError("elapsed_seconds must be a finite non-negative number")
        object.__setattr__(self, "elapsed_seconds", float(self.elapsed_seconds))
        if self.decision not in _RESEARCH_ITERATION_DECISIONS:
            raise ValueError("unsupported research iteration decision")
        if not isinstance(self.stop_reason, str):
            raise ValueError("stop_reason must be a string")
        if self.stop_reason and _REASON_CODE_RE.fullmatch(self.stop_reason) is None:
            raise ValueError("stop_reason must be a stable code")
        if self.decision in _ITERATION_STOP_DECISIONS and not self.stop_reason:
            raise ValueError("stop_reason is required for a stopping decision")
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported research iteration schema_version")

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version, "number": self.number,
            "gap_id": self.gap_id, "step_id": self.step_id,
            "source_kind": self.source_kind, "request_hash": self.request_hash,
            "new_fact_ids": list(self.new_fact_ids), "new_artifact_ids": list(self.new_artifact_ids),
            "calls_used": self.calls_used, "elapsed_seconds": self.elapsed_seconds,
            "decision": self.decision, "stop_reason": self.stop_reason,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchIteration":
        if not isinstance(data, Mapping):
            raise ValueError("research iteration must be an object")
        _reject_private_fields(data, "research iteration")
        _reject_unknown_fields(data, frozenset({
            "schema_version", "number", "gap_id", "step_id", "source_kind", "request_hash",
            "new_fact_ids", "new_artifact_ids", "calls_used", "elapsed_seconds", "decision", "stop_reason",
        }), "research iteration")
        return cls(
            data.get("number"), _identifier(data.get("gap_id"), "gap_id"),
            _identifier(data.get("step_id"), "step_id"),
            _text(data.get("source_kind"), "source_kind"),
            _text(data.get("request_hash"), "request_hash"),
            _identifiers(data.get("new_fact_ids", []), "new_fact_ids"),
            _identifiers(data.get("new_artifact_ids", []), "new_artifact_ids"),
            data.get("calls_used"), data.get("elapsed_seconds"),
            _text(data.get("decision"), "decision"),
            _text(data.get("stop_reason", ""), "stop_reason", empty=True),
            data.get("schema_version", 1),
        )


@dataclass(frozen=True)
class ResearchLoopBudgetState:
    max_iterations: int
    max_source_calls: int
    max_elapsed_seconds: float
    schema_version: int = 1

    def __post_init__(self) -> None:
        for name in ("max_iterations", "max_source_calls"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if (isinstance(self.max_elapsed_seconds, bool)
                or not isinstance(self.max_elapsed_seconds, (int, float))
                or not math.isfinite(float(self.max_elapsed_seconds))
                or self.max_elapsed_seconds < 0):
            raise ValueError("max_elapsed_seconds must be a finite non-negative number")
        object.__setattr__(self, "max_elapsed_seconds", float(self.max_elapsed_seconds))
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported loop budget schema_version")

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "max_iterations": self.max_iterations,
                "max_source_calls": self.max_source_calls, "max_elapsed_seconds": self.max_elapsed_seconds}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchLoopBudgetState":
        if not isinstance(data, Mapping):
            raise ValueError("loop budget state must be an object")
        _reject_private_fields(data, "loop budget state")
        _reject_unknown_fields(data, frozenset({"schema_version", "max_iterations", "max_source_calls",
                                                "max_elapsed_seconds"}), "loop budget state")
        return cls(data.get("max_iterations"), data.get("max_source_calls"),
                   data.get("max_elapsed_seconds"), data.get("schema_version", 1))


@dataclass(frozen=True)
class ResearchSourceUsage:
    total: int = 0
    market: int = 0
    web: int = 0
    schema_version: int = 1

    def __post_init__(self) -> None:
        for name in ("total", "market", "web"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if self.market + self.web > self.total:
            raise ValueError("source category usage cannot exceed total")
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int) or self.schema_version != 1:
            raise ValueError("unsupported source usage schema_version")

    def to_dict(self) -> dict[str, Any]:
        return {"schema_version": self.schema_version, "total": self.total,
                "market": self.market, "web": self.web}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchSourceUsage":
        if not isinstance(data, Mapping):
            raise ValueError("source usage must be an object")
        _reject_private_fields(data, "source usage")
        _reject_unknown_fields(data, frozenset({"schema_version", "total", "market", "web"}), "source usage")
        return cls(data.get("total", 0), data.get("market", 0), data.get("web", 0),
                   data.get("schema_version", 1))


@dataclass(frozen=True)
class ResearchStepRun:
    step_id: str
    status: ResearchStepStatus = "pending"
    input_summary: str = ""
    result_summary: str = ""
    artifacts: tuple[dict[str, Any], ...] = ()
    facts: tuple[dict[str, Any], ...] = ()
    conflicts: tuple[dict[str, Any], ...] = ()
    verification: dict[str, Any] | None = None
    error: str = ""
    started_at: str = ""
    finished_at: str = ""
    analysis: ResearchAnalysis | None = None

    def __post_init__(self) -> None:
        _text(self.step_id, "step_id")
        if self.status not in _STEP_STATUSES:
            raise ValueError("unsupported research step status")
        for name in ("input_summary", "result_summary", "error", "started_at", "finished_at"):
            _text(getattr(self, name), name, empty=True)
        for name in ("artifacts", "facts", "conflicts"):
            values = getattr(self, name)
            if not isinstance(values, tuple):
                raise ValueError(f"{name} must be a tuple")
            object.__setattr__(self, name, tuple(_safe_json(item, name) for item in values))
        if self.verification is not None:
            object.__setattr__(self, "verification", _safe_json(self.verification, "verification"))
        if self.analysis is not None and not isinstance(self.analysis, ResearchAnalysis):
            raise ValueError("analysis must be a ResearchAnalysis record")
        if self.status == "completed" and not self.finished_at:
            object.__setattr__(self, "finished_at", _now())

    def transition(self, status: ResearchStepStatus, *, error: str = "") -> "ResearchStepRun":
        if self.status == "completed" and status != "completed":
            raise ValueError("completed research step is immutable")
        if status not in _STEP_STATUSES:
            raise ValueError("unsupported research step status")
        return replace(self, status=status, error=error, started_at=self.started_at or _now(),
                       finished_at=_now() if status in {"completed", "stopped", "failed", "skipped"} else "")

    def to_dict(self) -> dict[str, Any]:
        return {"step_id": self.step_id, "status": self.status, "input_summary": self.input_summary,
                "result_summary": self.result_summary, "artifacts": list(self.artifacts), "facts": list(self.facts), "conflicts": list(self.conflicts),
                "verification": self.verification, "error": self.error, "started_at": self.started_at,
                "finished_at": self.finished_at,
                "analysis": self.analysis.to_dict() if self.analysis is not None else None}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchStepRun":
        if not isinstance(data, Mapping):
            raise ValueError("research step run must be an object")
        verification = data.get("verification")
        analysis = data.get("analysis")
        if analysis is not None and not isinstance(analysis, Mapping):
            raise ValueError("analysis must be an object")
        return cls(_text(data.get("step_id"), "step_id"), _text(data.get("status", "pending"), "step status"),
                   _text(data.get("input_summary", ""), "input_summary", empty=True),
                   _text(data.get("result_summary", ""), "result_summary", empty=True),
                   tuple(_safe_json(item, "artifacts") for item in data.get("artifacts", [])),
                   tuple(_safe_json(item, "facts") for item in data.get("facts", [])),
                   tuple(_safe_json(item, "conflicts") for item in data.get("conflicts", [])),
                   _safe_json(verification, "verification") if verification is not None else None,
                   _text(data.get("error", ""), "error", empty=True), _text(data.get("started_at", ""), "started_at", empty=True),
                   _text(data.get("finished_at", ""), "finished_at", empty=True),
                   ResearchAnalysis.from_dict(analysis) if analysis is not None else None)


@dataclass(frozen=True)
class ResearchRun:
    id: str
    plan: ResearchPlan
    status: ResearchRunStatus = "planned"
    step_runs: tuple[ResearchStepRun, ...] = ()
    started_at: str = ""
    finished_at: str = ""
    resume_from_step_id: str = ""
    loop_schema_version: int = 1
    gaps: tuple[ResearchGap, ...] = ()
    iterations: tuple[ResearchIteration, ...] = ()
    loop_budget_state: ResearchLoopBudgetState | None = None
    source_usage: ResearchSourceUsage | None = None

    def __post_init__(self) -> None:
        _text(self.id, "research run id")
        if not isinstance(self.plan, ResearchPlan) or self.status not in _RUN_STATUSES:
            raise ValueError("invalid research run")
        if not isinstance(self.step_runs, tuple) or not all(isinstance(run, ResearchStepRun) for run in self.step_runs):
            raise ValueError("step_runs must be a tuple of ResearchStepRun")
        plan_step_ids = {step.id for step in self.plan.steps}
        if len({run.step_id for run in self.step_runs}) != len(self.step_runs):
            raise ValueError("step runs must have unique step ids")
        if (isinstance(self.loop_schema_version, bool) or not isinstance(self.loop_schema_version, int)
                or self.loop_schema_version != 1):
            raise ValueError("unsupported research loop schema_version")
        if not isinstance(self.gaps, tuple) or not all(isinstance(gap, ResearchGap) for gap in self.gaps):
            raise ValueError("gaps must be a tuple of ResearchGap records")
        gap_ids = [gap.id for gap in self.gaps]
        if len(set(gap_ids)) != len(gap_ids):
            raise ValueError("research run must have unique gap ids")
        if not isinstance(self.iterations, tuple) or not all(isinstance(item, ResearchIteration) for item in self.iterations):
            raise ValueError("iterations must be a tuple of ResearchIteration records")
        iteration_numbers = [item.number for item in self.iterations]
        if iteration_numbers != sorted(set(iteration_numbers)):
            raise ValueError("research iteration numbers must be unique and ordered")
        if any(item.gap_id not in set(gap_ids) for item in self.iterations):
            raise ValueError("research iteration gap_id must reference a known gap")
        for item in self.iterations:
            if item.step_id not in plan_step_ids and item.step_id != f"gap_loop_step_{item.number}":
                raise ValueError("research iteration step_id must reference a plan step or its generated gap step")
        allowed_step_ids = plan_step_ids | {item.step_id for item in self.iterations}
        if any(run.step_id not in allowed_step_ids for run in self.step_runs):
            raise ValueError("step runs must reference a plan step or a recorded gap iteration")
        if self.loop_budget_state is not None and not isinstance(self.loop_budget_state, ResearchLoopBudgetState):
            raise ValueError("loop_budget_state must be a ResearchLoopBudgetState")
        if self.source_usage is not None and not isinstance(self.source_usage, ResearchSourceUsage):
            raise ValueError("source_usage must be ResearchSourceUsage or null")
        for name in ("started_at", "finished_at", "resume_from_step_id"):
            _text(getattr(self, name), name, empty=True)
        if self.status in _TERMINAL_RESUMABLE and not self.resume_from_step_id:
            object.__setattr__(self, "resume_from_step_id", self._first_resume_step() or "")
        if self.status == "completed":
            object.__setattr__(self, "finished_at", self.finished_at or _now())

    @classmethod
    def new(cls, plan: ResearchPlan, *, run_id: str | None = None) -> "ResearchRun":
        return cls(run_id or uuid4().hex, plan, source_usage=ResearchSourceUsage())

    def _first_resume_step(self) -> str | None:
        runs = {item.step_id: item for item in self.step_runs}
        for step in self.plan.steps:
            item = runs.get(step.id)
            if item is not None and item.status == "completed":
                continue
            if all(runs.get(dep) is not None and runs[dep].status == "completed" for dep in step.depends_on):
                return step.id
        return None

    def transition(self, status: ResearchRunStatus) -> "ResearchRun":
        allowed = {
            "planned": {"running", "stopped", "failed"},
            "running": {"verifying", "awaiting_input", "partial", "stopped", "failed"},
            "verifying": {"completed", "partial", "stopped", "failed"},
        }
        if self.status == "completed":
            raise ValueError("completed research run is terminal")
        if status not in allowed.get(self.status, set()):
            raise ValueError(f"cannot transition {self.status} to {status}; resumable states require resume()")
        return replace(self, status=status, started_at=self.started_at or _now(),
                       finished_at=_now() if status in {"completed", "awaiting_input", "partial", "stopped", "failed"} else "",
                       resume_from_step_id=(self._first_resume_step() or "") if status in _TERMINAL_RESUMABLE else "")

    def resume(self) -> "ResearchRun":
        if self.status not in _TERMINAL_RESUMABLE:
            raise ValueError("only partial, stopped, or failed research runs can resume")
        step_id = self._first_resume_step()
        if not step_id:
            raise ValueError("research run has no dependency-safe incomplete step")
        return replace(self, status="running", started_at=_now(), finished_at="", resume_from_step_id=step_id)

    def stop(self) -> "ResearchRun":
        """Freeze the run as ``stopped``; an already resumable terminal state is kept.

        A parallel batch can persist a sibling failure before a later cooperative
        stop arrives.  ``failed`` and ``partial`` are as resumable as ``stopped``,
        so the stop must not attempt the illegal ``failed → stopped`` transition.
        """
        if self.status in _TERMINAL_RESUMABLE:
            return self
        return self.transition("stopped")

    def result_of_kind(self, kind: ResearchStepKind) -> str:
        """Result summary of the newest completed step of ``kind``.

        Step ids are model-defined in an AI plan, so orchestration must select the
        answer/normalize step by kind instead of by a hardcoded id.
        """
        kinds = {step.id: step.kind for step in self.plan.steps}
        result = ""
        for item in self.step_runs:
            if kinds.get(item.step_id) == kind and item.status == "completed" and item.result_summary:
                result = item.result_summary
        return result

    def with_step_run(self, step_run: ResearchStepRun) -> "ResearchRun":
        allowed = {step.id for step in self.plan.steps} | {item.step_id for item in self.iterations}
        if step_run.step_id not in allowed:
            raise ValueError("step run is outside plan and recorded gap iterations")
        existing = {item.step_id: item for item in self.step_runs}
        prior = existing.get(step_run.step_id)
        if prior is not None and prior.status == "completed" and step_run != prior:
            raise ValueError("completed research step is immutable")
        existing[step_run.step_id] = step_run
        plan_ids = {step.id for step in self.plan.steps}
        ordered_plan = tuple(existing[step.id] for step in self.plan.steps if step.id in existing)
        gap_steps = sorted((item for item in existing.values() if item.step_id not in plan_ids),
                           key=lambda item: int(item.step_id.rsplit("_", 1)[-1]))
        return replace(self, step_runs=ordered_plan + tuple(gap_steps))

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "plan": self.plan.to_dict(), "status": self.status,
                "step_runs": [item.to_dict() for item in self.step_runs], "started_at": self.started_at,
                "finished_at": self.finished_at, "resume_from_step_id": self.resume_from_step_id,
                "loop_schema_version": self.loop_schema_version,
                "gaps": [gap.to_dict() for gap in self.gaps],
                "iterations": [item.to_dict() for item in self.iterations],
                "loop_budget_state": self.loop_budget_state.to_dict() if self.loop_budget_state else None,
                "source_usage": self.source_usage.to_dict() if self.source_usage is not None else None}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "ResearchRun":
        if not isinstance(data, Mapping) or not isinstance(data.get("plan"), Mapping):
            raise ValueError("research run must contain a plan")
        gaps = data.get("gaps", [])
        iterations = data.get("iterations", [])
        budget_state = data.get("loop_budget_state")
        source_usage = data.get("source_usage")
        if not isinstance(gaps, (tuple, list)) or not isinstance(iterations, (tuple, list)):
            raise ValueError("research gaps and iterations must be arrays")
        if budget_state is not None and not isinstance(budget_state, Mapping):
            raise ValueError("loop_budget_state must be an object")
        if source_usage is not None and not isinstance(source_usage, Mapping):
            raise ValueError("source_usage must be an object or null")
        return cls(
            id=_text(data.get("id"), "research run id"),
            plan=ResearchPlan.from_dict(data["plan"]),
            status=_text(data.get("status", "planned"), "research status"),
            step_runs=tuple(ResearchStepRun.from_dict(item) for item in data.get("step_runs", [])),
            started_at=_text(data.get("started_at", ""), "started_at", empty=True),
            finished_at=_text(data.get("finished_at", ""), "finished_at", empty=True),
            resume_from_step_id=_text(data.get("resume_from_step_id", ""), "resume_from_step_id", empty=True),
            loop_schema_version=data.get("loop_schema_version", 1),
            gaps=tuple(ResearchGap.from_dict(item) for item in gaps),
            iterations=tuple(ResearchIteration.from_dict(item) for item in iterations),
            loop_budget_state=(ResearchLoopBudgetState.from_dict(budget_state)
                               if budget_state is not None else None),
            source_usage=(ResearchSourceUsage.from_dict(source_usage) if source_usage is not None else None),
        )
