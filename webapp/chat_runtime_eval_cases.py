"""Strict, offline-only case manifests for chat runtime evaluation."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping

_ALLOWED_STATUSES = {"completed", "partial", "failed", "stopped", "awaiting_input"}
_ALLOWED_CATEGORIES = {
    "report", "market", "recap", "knowledge", "research", "followup", "failure", "recovery",
}
_ALLOWED_RUNTIME_SOURCES = {"retrieval", "market", "tencent", "mcp", "web", "model", "clock"}
_ALLOWED_FIXTURE_SOURCES = {
    "model", "retrieval", "market", "mcp", "web", "clock",
    "research_synthesis", "gap_retrieval", "retrieval_override", "research_plan",
}
_ALLOWED_ROOT_KEYS = {"schema_version", "suite_id", "corpus_version", "cases"}
_ALLOWED_CASE_KEYS = {
    "id", "category", "turns", "scope", "expected_intent", "expected_status",
    "allowed_sources", "expected_claims", "forbidden_claims", "forbidden_report_ids",
    "provider_fixture", "max_calls", "expected_depth", "expected_research_loop",
    "difficulty_level", "manual_review", "evaluation_role",
}
_REQUIRED_CASE_KEYS = _ALLOWED_CASE_KEYS - {
    "expected_depth", "expected_research_loop", "difficulty_level", "manual_review", "evaluation_role",
}
_ALLOWED_DEPTHS = {"direct", "analytical", "research"}
_ALLOWED_RESEARCH_LOOP_KEYS = {
    "iterations", "source_calls", "new_facts", "new_artifacts", "decision", "stop_reason", "no_gain_calls",
}
_ALLOWED_RESEARCH_LOOP_DECISIONS = {"none", "resolved", "no_gain", "blocked", "failed", "stopped"}
_ALLOWED_CLAIM_KEYS = {"subject", "period", "unit", "relation", "value", "evidence_id", "kind", "period_kind"}
_REQUIRED_CLAIM_KEYS = _ALLOWED_CLAIM_KEYS - {"kind", "period_kind"}
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
_SAFE_EVIDENCE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}(?:#p[1-9][0-9]{0,5})?$")
_SECRET_KEY = re.compile(r"(?:token|secret|password|api[_-]?key|authorization|cookie)", re.I)
_NETWORK_KEY = re.compile(r"(?:^|_)(?:url|uri|host|endpoint|base[_-]?url|callback)(?:$|_)", re.I)
_URL = re.compile(r"https?://|wss?://", re.I)
_ALLOWED_RUBRIC_IDS = {"financial-evidence-v1", "financial-reasoning-v1", "financial-causality-v1"}
_ALLOWED_REVIEW_DIMENSIONS = {
    "evidence_fidelity", "period_unit_alignment", "reasoning_vs_assumption",
    "alternative_explanations", "counterevidence", "causal_attribution",
    "uncertainty_calibration", "peer_comparability",
}
_ALLOWED_EVALUATION_ROLES = {"health", "negative_probe"}
_ALLOWED_CLAIM_RELATIONS = {"equals"}
_ALLOWED_PERIOD_KINDS = {
    "annual", "annual_cumulative", "semi_annual_cumulative", "quarterly_cumulative",
    "single_quarter", "quarterly", "point_in_time", "daily", "weekly", "monthly", "unknown",
}
_ALLOWED_CLAIM_KINDS = {
    "verified_fact", "deterministic_calculation", "evidence_based_inference",
    "scenario_assumption", "unknown_or_unverified",
}


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{where} must be an object")
    return value


def _nonempty_string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where} must be a non-empty string")
    return value.strip()


def _validated_status(value: Any, where: str) -> str:
    status = _nonempty_string(value, where)
    if status not in _ALLOWED_STATUSES:
        raise ValueError(f"{where} is unsupported")
    return status


def _freeze_json(value: Any, where: str) -> Any:
    if isinstance(value, dict):
        frozen = {}
        for key, child in value.items():
            if not isinstance(key, str) or _SECRET_KEY.search(key):
                raise ValueError(f"{where} contains a forbidden credential field")
            if _NETWORK_KEY.search(key):
                raise ValueError(f"{where} contains forbidden network material")
            if _URL.search(child) if isinstance(child, str) else False:
                raise ValueError(f"{where} must not contain URLs or network endpoints")
            frozen[key] = _freeze_json(child, f"{where}.{key}")
        return MappingProxyType(frozen)
    if isinstance(value, list):
        return tuple(_freeze_json(child, where) for child in value)
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"{where} contains a non-finite number")
    if value is None or isinstance(value, (str, int, float, bool)):
        if isinstance(value, str) and _URL.search(value):
            raise ValueError(f"{where} must not contain URLs or network endpoints")
        return value
    raise ValueError(f"{where} contains unsupported JSON data")


@dataclass(frozen=True)
class Claim:
    subject: str
    period: str
    unit: str
    relation: str
    value: str | float | int | bool
    evidence_id: str
    kind: str = "verified_fact"
    period_kind: str | None = None

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], where: str, *, schema_version: int = 1) -> "Claim":
        data = _mapping(raw, where)
        unknown = set(data) - _ALLOWED_CLAIM_KEYS
        missing = _REQUIRED_CLAIM_KEYS - set(data)
        if unknown or missing:
            raise ValueError(f"{where} has unknown={sorted(unknown)} missing={sorted(missing)}")
        value = data["value"]
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{where}.value must be finite")
        if not isinstance(value, (str, int, float, bool)):
            raise ValueError(f"{where}.value must be scalar")
        relation = _nonempty_string(data["relation"], f"{where}.relation")
        period_kind = data.get("period_kind")
        if schema_version >= 2 and "period_kind" not in data:
            raise ValueError(f"{where}.period_kind is required")
        if period_kind is not None and (not isinstance(period_kind, str) or period_kind not in _ALLOWED_PERIOD_KINDS):
            raise ValueError(f"{where}.period_kind is unsupported")
        evidence_id = _nonempty_string(data["evidence_id"], f"{where}.evidence_id")
        kind = data.get("kind", "verified_fact")
        if not isinstance(kind, str) or kind not in _ALLOWED_CLAIM_KINDS:
            raise ValueError(f"{where}.kind is unsupported")
        if relation not in _ALLOWED_CLAIM_RELATIONS:
            raise ValueError(f"{where}.relation is unsupported")
        if not _SAFE_EVIDENCE_ID.fullmatch(evidence_id):
            raise ValueError(f"{where}.evidence_id contains unsafe characters")
        return cls(
            subject=_nonempty_string(data["subject"], f"{where}.subject"),
            period=_nonempty_string(data["period"], f"{where}.period"),
            unit=_nonempty_string(data["unit"], f"{where}.unit"),
            relation=relation,
            value=value,
            evidence_id=evidence_id,
            kind=kind,
            period_kind=period_kind,
        )


@dataclass(frozen=True)
class RuntimeCase:
    id: str
    category: str
    turns: tuple[str, ...]
    scope: Mapping[str, Any]
    expected_intent: str
    expected_status: str
    allowed_sources: tuple[str, ...]
    expected_claims: tuple[Claim, ...]
    forbidden_claims: tuple[str, ...]
    forbidden_report_ids: tuple[str, ...]
    provider_fixture: Mapping[str, Any]
    max_calls: Mapping[str, int]
    expected_depth: str | None = None
    expected_research_loop: Mapping[str, Any] | None = None
    difficulty_level: int = 1
    manual_review: Mapping[str, tuple[str, ...]] | None = None
    evaluation_role: str = "health"

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any], *, schema_version: int = 1) -> "RuntimeCase":
        data = _mapping(raw, "case")
        unknown = set(data) - _ALLOWED_CASE_KEYS
        missing = _REQUIRED_CASE_KEYS - set(data)
        if unknown or missing:
            raise ValueError(f"case has unknown={sorted(unknown)} missing={sorted(missing)}")
        case_id = _nonempty_string(data["id"], "case.id")
        if not _SAFE_ID.fullmatch(case_id):
            raise ValueError("case.id contains unsafe characters")
        category = _nonempty_string(data["category"], f"case {case_id}.category")
        if category not in _ALLOWED_CATEGORIES:
            raise ValueError(f"case {case_id}.category is not supported")
        turns_raw = data["turns"]
        if not isinstance(turns_raw, list) or not turns_raw:
            raise ValueError(f"case {case_id}.turns must be a non-empty array")
        turns = tuple(_nonempty_string(turn, f"case {case_id}.turns[{i}]") for i, turn in enumerate(turns_raw))
        scope = _mapping(data["scope"], f"case {case_id}.scope")
        if set(scope) - {"mode", "companies", "period", "market_window", "report_ids"}:
            raise ValueError(f"case {case_id}.scope has unsupported fields")
        report_ids = scope.get("report_ids", [])
        if not isinstance(report_ids, list) or any(
            not isinstance(item, str) or not _SAFE_ID.fullmatch(item) for item in report_ids
        ):
            raise ValueError(f"case {case_id}.scope.report_ids must be an array of safe report identities")
        mode = _nonempty_string(scope.get("mode"), f"case {case_id}.scope.mode")
        if mode not in {"company_only", "company_industry", "whole_corpus", "external_market", "general_knowledge"}:
            raise ValueError(f"case {case_id}.scope.mode is unsupported")
        sources = data["allowed_sources"]
        if not isinstance(sources, list) or any(
            not isinstance(item, str) or item not in _ALLOWED_RUNTIME_SOURCES for item in sources
        ):
            raise ValueError(f"case {case_id}.allowed_sources must be an array of source names")
        if len(sources) != len(set(sources)):
            raise ValueError(f"case {case_id}.allowed_sources contains duplicates")
        claims_raw = data["expected_claims"]
        forbidden_claims = data["forbidden_claims"]
        forbidden_ids = data["forbidden_report_ids"]
        if not isinstance(claims_raw, list) or not isinstance(forbidden_claims, list) or not isinstance(forbidden_ids, list):
            raise ValueError(f"case {case_id} claim and report lists must be arrays")
        difficulty_level = data.get("difficulty_level", 1)
        if (schema_version >= 2 and "difficulty_level" not in data) or isinstance(difficulty_level, bool) or not isinstance(difficulty_level, int) or difficulty_level not in {1, 2, 3, 4, 5}:
            raise ValueError(f"case {case_id}.difficulty_level must be an integer from 1 to 5")
        evaluation_role = data.get("evaluation_role", "health")
        if ((schema_version >= 2 and "evaluation_role" not in data)
                or not isinstance(evaluation_role, str) or evaluation_role not in _ALLOWED_EVALUATION_ROLES):
            raise ValueError(f"case {case_id}.evaluation_role must be health or negative_probe")
        manual_review = data.get("manual_review")
        if manual_review is not None:
            manual_review = _mapping(manual_review, f"case {case_id}.manual_review")
            if set(manual_review) != {"rubric_ids", "dimensions"}:
                raise ValueError(f"case {case_id}.manual_review has invalid fields")
            rubric_ids, dimensions = manual_review["rubric_ids"], manual_review["dimensions"]
            if (not isinstance(rubric_ids, list) or not rubric_ids
                    or any(not isinstance(item, str) or item not in _ALLOWED_RUBRIC_IDS for item in rubric_ids)
                    or len(rubric_ids) != len(set(rubric_ids))
                    or not isinstance(dimensions, list) or not dimensions
                    or any(not isinstance(item, str) or item not in _ALLOWED_REVIEW_DIMENSIONS for item in dimensions)
                    or len(dimensions) != len(set(dimensions))):
                raise ValueError(f"case {case_id}.manual_review must use non-empty whitelisted rubric IDs and dimensions")
            manual_review = MappingProxyType({"rubric_ids": tuple(rubric_ids), "dimensions": tuple(dimensions)})
        expected_depth = data.get("expected_depth")
        if expected_depth is not None and expected_depth not in _ALLOWED_DEPTHS:
            raise ValueError(f"case {case_id}.expected_depth is unsupported")
        expected_loop = data.get("expected_research_loop")
        if expected_loop is not None:
            expected_loop = _mapping(expected_loop, f"case {case_id}.expected_research_loop")
            if set(expected_loop) != _ALLOWED_RESEARCH_LOOP_KEYS:
                raise ValueError(f"case {case_id}.expected_research_loop has invalid fields")
            for key in ("iterations", "source_calls", "new_facts", "new_artifacts", "no_gain_calls"):
                value = expected_loop.get(key)
                if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                    raise ValueError(f"case {case_id}.expected_research_loop.{key} must be non-negative")
            if expected_loop.get("decision") not in _ALLOWED_RESEARCH_LOOP_DECISIONS:
                raise ValueError(f"case {case_id}.expected_research_loop.decision is unsupported")
            if not isinstance(expected_loop.get("stop_reason"), str):
                raise ValueError(f"case {case_id}.expected_research_loop.stop_reason must be a string")
            expected_loop = MappingProxyType(dict(expected_loop))
        fixtures = _mapping(data["provider_fixture"], f"case {case_id}.provider_fixture")
        unknown_fixtures = set(fixtures) - _ALLOWED_FIXTURE_SOURCES
        if unknown_fixtures:
            raise ValueError(f"case {case_id}.provider_fixture has unapproved source(s): {sorted(unknown_fixtures)}")
        for source in ("gap_retrieval", "retrieval_override"):
            if source in fixtures:
                documents = fixtures[source]
                if not isinstance(documents, list) or any(
                    not isinstance(item, dict) or not isinstance(item.get("report_id"), str)
                    or not _SAFE_ID.fullmatch(item.get("report_id", "")) or not item.get("text")
                    or (item.get("evidence_id") is not None
                        and (not isinstance(item.get("evidence_id"), str)
                             or not _SAFE_EVIDENCE_ID.fullmatch(item.get("evidence_id", ""))))
                    or isinstance(item.get("page"), bool) or not isinstance(item.get("page"), int)
                    or item.get("page") <= 0 for item in documents
                ):
                    raise ValueError(f"case {case_id}.provider_fixture.{source} must contain scoped page documents")
        if "research_synthesis" in fixtures and (
            not isinstance(fixtures["research_synthesis"], list)
            or any(not isinstance(item, dict) for item in fixtures["research_synthesis"])
        ):
            raise ValueError(f"case {case_id}.provider_fixture.research_synthesis must be an array of objects")
        if "research_plan" in fixtures and not isinstance(fixtures["research_plan"], dict):
            raise ValueError(f"case {case_id}.provider_fixture.research_plan must be an object")
        frozen_fixtures = _freeze_json(fixtures, f"case {case_id}.provider_fixture")
        calls = _mapping(data["max_calls"], f"case {case_id}.max_calls")
        if set(calls) - _ALLOWED_FIXTURE_SOURCES or any(
            not isinstance(count, int) or isinstance(count, bool) or count < 0 for count in calls.values()
        ):
            raise ValueError(f"case {case_id}.max_calls must contain non-negative counts for approved sources")
        if not isinstance(data["scope"], dict):
            raise ValueError(f"case {case_id}.scope must be an object")
        return cls(
            id=case_id,
            category=category,
            turns=turns,
            scope=MappingProxyType(dict(scope)),
            expected_intent=_nonempty_string(data["expected_intent"], f"case {case_id}.expected_intent"),
            expected_status=_validated_status(data["expected_status"], f"case {case_id}.expected_status"),
            allowed_sources=tuple(sources),
            expected_claims=tuple(Claim.from_dict(
                claim, f"case {case_id}.expected_claims[{i}]", schema_version=schema_version,
            ) for i, claim in enumerate(claims_raw)),
            forbidden_claims=tuple(_nonempty_string(value, f"case {case_id}.forbidden_claims") for value in forbidden_claims),
            forbidden_report_ids=tuple(_nonempty_string(value, f"case {case_id}.forbidden_report_ids") for value in forbidden_ids),
            provider_fixture=frozen_fixtures,
            max_calls=MappingProxyType(dict(calls)),
            expected_depth=expected_depth,
            expected_research_loop=expected_loop,
            difficulty_level=difficulty_level,
            manual_review=manual_review,
            evaluation_role=evaluation_role,
        )


@dataclass(frozen=True)
class RuntimeSuite:
    schema_version: int
    suite_id: str
    corpus_version: str
    cases: tuple[RuntimeCase, ...]
    evaluation_manifest_fingerprint: str

    @classmethod
    def load(cls, path: Path) -> "RuntimeSuite":
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"cannot read evaluation suite: {type(exc).__name__}") from exc
        data = _mapping(raw, "suite")
        unknown = set(data) - _ALLOWED_ROOT_KEYS
        missing = _ALLOWED_ROOT_KEYS - set(data)
        if unknown or missing:
            raise ValueError(f"suite has unknown={sorted(unknown)} missing={sorted(missing)}")
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int) or schema_version not in {1, 2}:
            raise ValueError("suite.schema_version must be 1 or 2")
        if not isinstance(data["cases"], list) or not data["cases"]:
            raise ValueError("suite.cases must be a non-empty array")
        cases = tuple(RuntimeCase.from_dict(case, schema_version=schema_version) for case in data["cases"])
        ids = [case.id for case in cases]
        if len(ids) != len(set(ids)):
            raise ValueError("suite contains duplicate case IDs")
        suite_id = _nonempty_string(data["suite_id"], "suite.suite_id")
        corpus_version = _nonempty_string(data["corpus_version"], "suite.corpus_version")
        if not _SAFE_ID.fullmatch(suite_id) or not _SAFE_ID.fullmatch(corpus_version):
            raise ValueError("suite identifiers contain unsafe characters")
        canonical_manifest = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        fingerprint = f"sha256:{hashlib.sha256(canonical_manifest.encode('utf-8')).hexdigest()}"
        return cls(schema_version, suite_id, corpus_version, cases, fingerprint)
