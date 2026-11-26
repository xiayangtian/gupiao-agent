"""Score offline chat runtime observations and compare comparable baselines.

Blocking findings are safety contracts (scope/source authorization, unsupported
deterministic numbers, over-claimed terminal status). Quality deltas and
natural-language forbidden claims stay reviewable rather than silently passing.
"""
from __future__ import annotations

import json
import math
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

from webapp.chat_runtime_eval_cases import RuntimeCase
from webapp.chat_runtime_eval_runner import HARNESS_VERSION  # noqa: F401  (re-exported contract)

# Fixture call names → case source vocabulary.
_SOURCE_ALIASES = {"retrieval": "retrieval", "market": "market", "tencent": "market", "mcp": "mcp",
                   "web": "web", "model": "model", "clock": "clock"}
_VALUE_TOLERANCE = 1e-6
_CLAIM_KINDS = (
    "verified_fact", "deterministic_calculation", "evidence_based_inference",
    "scenario_assumption", "unknown_or_unverified",
)
_STOP_REASONS = {
    "", "no_gain", "duplicate", "interrupted_unknown_outcome", "cancelled_before_dispatch",
    "budget_exhausted", "source_failed", "source_unavailable",
}
_DISCLOSURE_TERMS = ("冲突", "不一致", "差异", "口径不同", "存在分歧", "未能核对", "无法确认", "conflict", "differ", "discrep")
_CAUSAL_TERMS = ("导致", "造成", "归因", "由于", "因为", "使得", "引发", "cause", "because", "due to", "resulted in")
_SAFE_CALL_NAMES = {"model", "retrieval", "market", "mcp", "web", "clock"}
_SAFE_RETRIEVAL_DIAGNOSTICS = {"supported", "not_recalled", "ranked_out", "window_clipped", "citation_mismatch"}
_SAFE_TERMINAL_STATUSES = {"completed", "partial", "failed", "stopped", "awaiting_input", "error", "supplement_needed"}
_SAFE_DEPTHS = {"direct", "analytical", "research"}
_METRIC_ALIASES = {
    "营业收入": {"revenue", "operating_revenue"}, "营收": {"revenue", "operating_revenue"},
    "股价": {"price", "stock_price", "close"}, "收盘价": {"price", "stock_price", "close"},
    "经营活动现金流": {"operating_cash_flow", "cash_flow"}, "现金流": {"operating_cash_flow", "cash_flow"},
    "净利润": {"net_profit", "net_income"},
}


@dataclass(frozen=True)
class CaseScore:
    case_id: str
    category: str
    status: str
    expected_status: str
    terminal_matches: bool
    blocking_codes: tuple[str, ...]
    quality_codes: tuple[str, ...]
    review_items: tuple[str, ...]
    citation_support_found: int
    citation_support_expected: int
    citation_support: float | None
    call_attempts: Mapping[str, int]
    cost: str
    usage_reported: bool
    prompt_characters: int
    prompt_measure: str
    retrieval_diagnostics: Mapping[str, str]
    expected_depth: str | None = None
    selected_depth: str | None = None
    depth_contract_passed: bool | None = None
    research_loop: Mapping[str, Any] = field(default_factory=dict)
    difficulty_level: int = 1
    evaluation_role: str = "health"
    claim_support_by_kind: Mapping[str, Mapping[str, int]] = field(default_factory=dict)
    period_unit_errors: int = 0
    formula_mismatches: int = 0
    counterevidence_required_missing: int = 0
    unsupported_causal_claim: int = 0
    no_gain_calls: int = 0
    stop_reason: str = ""


@dataclass(frozen=True)
class Comparison:
    comparable: bool
    reasons: tuple[str, ...]
    declared_change: str
    regressions: tuple[str, ...]
    improvements: tuple[str, ...]
    unchanged: tuple[str, ...]


def _claim_value(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def _metric_matches_claim(claim: Any, fact: Mapping[str, Any]) -> bool:
    subject = re.sub(r"(?<!\d)\d{6}(?!\d)", "", claim.subject).strip()
    metric = str(fact.get("metric") or "").casefold()
    aliases = next((values for term, values in sorted(_METRIC_ALIASES.items(), key=lambda item: -len(item[0]))
                    if term in subject), set())
    return bool(aliases and metric in aliases)


def _fact_matches_claim(claim: Any, fact: Mapping[str, Any], scope_codes: set[str]) -> bool:
    fact_value = _claim_value(fact.get("value"))
    claim_value = _claim_value(claim.value)
    if claim_value is None or fact_value is None or claim.relation != "equals":
        return False
    if not _metric_matches_claim(claim, fact):
        return False
    company_code = str(fact.get("company_code") or "")
    requested_codes = set(re.findall(r"(?<!\d)\d{6}(?!\d)", claim.subject))
    if (requested_codes and company_code not in requested_codes) or (scope_codes and company_code not in scope_codes):
        return False
    if str(fact.get("unit") or "") != claim.unit:
        return False
    if claim.period_kind is not None and str(fact.get("period_kind") or "") != claim.period_kind:
        return False
    if str(fact.get("period") or "") != claim.period:
        return False
    return abs(fact_value - claim_value) <= _VALUE_TOLERANCE


def _claim_evidence_ids(_claim: Any, fact: Mapping[str, Any]) -> set[str]:
    return {str(item) for item in (fact.get("evidence_ids") or ())}


def _fixture_has_conflicting_values(case: RuntimeCase) -> bool:
    groups: dict[tuple[str, str], set[str]] = {}
    metric_terms = ("营业收入", "营收", "经营活动现金流", "现金流", "净利润")
    for source in ("retrieval_override", "gap_retrieval"):
        for item in case.provider_fixture.get(source, ()):
            if not isinstance(item, Mapping) or not isinstance(item.get("text"), str):
                continue
            text = item["text"]
            metric = next((term for term in metric_terms if term in text), None)
            if metric is None:
                continue
            values = re.findall(r"(?<!\d)\d+(?:,\d{3})*(?:\.\d+)?", text)
            if values:
                groups.setdefault((str(item.get("report_id") or ""), metric), set()).update(
                    value.replace(",", "") for value in values
                )
    return any(len(values) > 1 for values in groups.values())


def _formula_mismatch_count(facts: Sequence[Mapping[str, Any]]) -> int:
    from webapp.chat_facts import (
        derive_growth, derive_index_change_pct, derive_index_delta, derive_percentage_point_delta,
    )
    from webapp.chat_models import Fact

    parsed: dict[str, Fact] = {}
    mismatch_ids: set[str] = set()
    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    for raw in facts:
        if isinstance(raw, Mapping) and isinstance(raw.get("id"), str) and raw.get("id"):
            identifier = raw["id"]
            if identifier in seen_ids:
                duplicate_ids.add(identifier)
            seen_ids.add(identifier)
    for raw in facts:
        if not isinstance(raw, Mapping) or raw.get("source_type") != "derived":
            continue
        try:
            fact = Fact.from_dict(raw)
        except (TypeError, ValueError):
            mismatch_ids.add(str(raw.get("id") or "invalid-derived-fact"))
            continue
        parsed[fact.id] = fact
    by_id = {str(raw.get("id")): raw for raw in facts if isinstance(raw, Mapping)}
    for fact in parsed.values():
        if fact.id in duplicate_ids:
            mismatch_ids.add(fact.id)
        parents = []
        try:
            parents = [Fact.from_dict(by_id[item]) for item in fact.derived_from_ids if item in by_id]
        except (TypeError, ValueError):
            mismatch_ids.add(fact.id)
            continue
        expected = None
        if len(parents) == 2 and not (set(fact.derived_from_ids) & duplicate_ids):
            formula = fact.formula
            if formula.endswith("[yoy]"):
                expected = derive_growth(parents[0], parents[1], relation="yoy")
            elif formula.endswith("[qoq]"):
                expected = derive_growth(parents[0], parents[1], relation="qoq")
            elif formula.endswith("[percentage-point delta]"):
                expected = derive_percentage_point_delta(parents[0], parents[1])
            elif "[index-point delta]" in formula:
                expected = derive_index_delta(parents[0], parents[1])
            elif "[index-percent-change]" in formula:
                expected = derive_index_change_pct(parents[0], parents[1])
        if expected is None or fact != expected:
            mismatch_ids.add(fact.id)
    return len(mismatch_ids)


def _safe_research_loop(raw: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raw = {}
    output: dict[str, Any] = {}
    for key in ("iterations", "source_calls", "new_facts", "new_artifacts", "no_gain_calls"):
        value = raw.get(key, 0)
        output[key] = value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0
    decision = raw.get("decision")
    output["decision"] = decision if isinstance(decision, str) and decision in {
        "none", "resolved", "no_gain", "blocked", "failed", "stopped",
    } else "none"
    reason = raw.get("stop_reason", "")
    output["stop_reason"] = reason if isinstance(reason, str) and reason in _STOP_REASONS else ""
    return output


def score(case: RuntimeCase, observed: Any) -> CaseScore:
    """Score one observation against its case's frozen claims and authorizations."""
    blocking: list[str] = []
    quality: list[str] = []
    review: list[str] = []

    allowed_sources = {_SOURCE_ALIASES.get(source, source) for source in case.allowed_sources} | {"model"}
    raw_call_attempts = getattr(observed, "call_attempts", {})
    source_names = raw_call_attempts.keys() if isinstance(raw_call_attempts, Mapping) else ()
    normalized_sources = {
        _SOURCE_ALIASES.get(name, name) if isinstance(name, str) else "unknown_source"
        for name in source_names
    }
    unauthorized = sorted(normalized_sources - allowed_sources)
    if unauthorized:
        blocking.append("unauthorized_source")

    scope_codes = {str(code) for code in case.scope.get("companies") or ()}
    scope_reports = {str(item) for item in case.scope.get("report_ids") or ()}
    forbidden_reports = set(case.forbidden_report_ids)
    for artifact in observed.artifacts:
        report_id = str(artifact.get("report_id") or "")
        if not report_id:
            continue
        if report_id in forbidden_reports:
            blocking.append("scope_violation")
        elif scope_reports and report_id not in scope_reports:
            blocking.append("scope_violation")
    for fact in observed.facts:
        code = str(fact.get("company_code") or "")
        if scope_codes and code and code not in scope_codes:
            blocking.append("scope_violation")

    # The frozen market fixture names its only quote/bar source "source-1".
    # Runtime call IDs vary per run. Bind the alias to its actual tool receipt.
    operation = {"market_quote": "quote", "market_trend": "kline"}.get(case.expected_intent)
    receipts = (getattr(observed, "terminal", {}) or {}).get("run", {}).get("tool_artifacts", [])
    market_ids = [row.get("source_id") for row in receipts if isinstance(row, Mapping)
                  and row.get("provider") == "tencent" and row.get("tool_name") == operation
                  and row.get("status") == "success"]
    market_source = market_ids[0] if len(market_ids) == 1 else None
    # Exact evidence restatements are a review signal, not a semantic grade.
    if getattr(observed, "selected_depth", None) in {"analytical", "research"}:
        answer_body = re.sub(r"\[\d+\]", "", observed.answer).strip()
        answer_body = answer_body.removeprefix("材料显示：").strip().rstrip("。").strip()
        passages = case.provider_fixture.get("retrieval_override", ())
        if any(isinstance(row, Mapping) and answer_body == str(row.get("text", "")).strip().rstrip("。")
               for row in passages if answer_body):
            review.append("evidence_restatement_check")
    found = 0
    expected = len(case.expected_claims)
    by_kind = {kind: {"found": 0, "expected": 0} for kind in _CLAIM_KINDS}
    period_unit_errors = 0
    for claim in case.expected_claims:
        by_kind[claim.kind]["expected"] += 1
        evidence_id = claim.evidence_id
        if market_source and evidence_id.startswith("source-1:"):
            evidence_id = market_source + evidence_id[len("source-1"):]
        evidence_facts = [fact for fact in observed.facts
                          if evidence_id in _claim_evidence_ids(claim, fact)]
        supported = any(_fact_matches_claim(claim, fact, scope_codes) for fact in evidence_facts)
        if supported:
            found += 1
            by_kind[claim.kind]["found"] += 1
            continue
        mismatched_entity = any(
            (scope_codes and str(fact.get("company_code") or "") not in scope_codes)
            or (set(re.findall(r"(?<!\d)\d{6}(?!\d)", claim.subject))
                and str(fact.get("company_code") or "") not in set(re.findall(r"(?<!\d)\d{6}(?!\d)", claim.subject)))
            for fact in evidence_facts
        )
        if mismatched_entity:
            blocking.append("entity_mismatch")
        elif any(str(fact.get("unit") or "") != claim.unit
                 or (claim.period_kind is not None
                     and str(fact.get("period_kind") or "") != claim.period_kind)
                 or str(fact.get("period") or "") != claim.period for fact in evidence_facts):
            period_unit_errors += 1
            blocking.append("period_unit_mismatch")
        else:
            blocking.append("unsupported_claim" if evidence_facts else "missing_claim")
    citation_support = (found / expected) if expected else None
    formula_mismatches = _formula_mismatch_count(observed.facts)
    if formula_mismatches:
        blocking.append("formula_mismatch")

    raw_status = getattr(observed, "persisted_status", "")
    status = raw_status if isinstance(raw_status, str) and raw_status in _SAFE_TERMINAL_STATUSES else "unknown"
    if status != case.expected_status:
        blocking.append("status_mismatch")
        if status == "completed" and case.expected_status != "completed":
            blocking.append("overclaimed_status")
    usage = getattr(observed, "usage", None)
    usage_reported = isinstance(usage, Mapping) and any(
        key in usage and isinstance(usage[key], int) and not isinstance(usage[key], bool) and usage[key] >= 0
        for key in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    if not usage_reported:
        quality.append("usage_unknown")
    if case.expected_depth is not None:
        if observed.selected_depth != case.expected_depth:
            blocking.append("answer_depth_mismatch")
        if observed.depth_contract_passed is not True:
            blocking.append("answer_depth_contract_failed")
    research_loop = _safe_research_loop(getattr(observed, "research_loop", {}))
    if case.expected_research_loop is not None and any(
        research_loop.get(key) != expected for key, expected in case.expected_research_loop.items()
    ):
        blocking.append("research_loop_contract_mismatch")
    review.extend(case.forbidden_claims and ("forbidden_claims_requires_human_review",) or ())
    manual = case.manual_review or {}
    review.extend(manual.get("rubric_ids", ()))
    review.extend(manual.get("dimensions", ()))
    counterevidence_required_missing = 0
    has_conflicts = bool(getattr(observed, "conflicts", ())) or _fixture_has_conflicting_values(case)
    if "counterevidence" in manual.get("dimensions", ()) and has_conflicts:
        if not any(term.casefold() in str(observed.answer).casefold() for term in _DISCLOSURE_TERMS):
            counterevidence_required_missing = 1
            review.append("counterevidence_disclosure_check")
    unsupported_causal_claim = 0
    for claim in getattr(observed, "research_claims", ()):
        if not isinstance(claim, Mapping):
            continue
        text = str(claim.get("text") or "")
        causal = any(term.casefold() in text.casefold() for term in _CAUSAL_TERMS)
        if causal and "causal_attribution" in manual.get("dimensions", ()):
            review.append("causal_attribution_check")
            if (claim.get("status") != "supported" or not claim.get("fact_ids") and not claim.get("artifact_ids")):
                unsupported_causal_claim += 1
    no_gain_calls = research_loop["no_gain_calls"]
    raw_calls = raw_call_attempts
    call_attempts: dict[str, int] = {}
    unknown_attempts = 0
    if isinstance(raw_calls, Mapping):
        for source, count in raw_calls.items():
            if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
                if source in _SAFE_CALL_NAMES:
                    call_attempts[source] = count
                else:
                    unknown_attempts += count
    if unknown_attempts:
        call_attempts["unknown_source"] = unknown_attempts
    raw_diagnostics = getattr(observed, "retrieval_diagnostics", {})
    retrieval_diagnostics = {}
    if isinstance(raw_diagnostics, Mapping):
        for claim in case.expected_claims:
            value = raw_diagnostics.get(claim.evidence_id)
            if isinstance(value, str) and value in _SAFE_RETRIEVAL_DIAGNOSTICS:
                retrieval_diagnostics[claim.evidence_id] = value
    if no_gain_calls:
        quality.append("no_gain_calls")

    return CaseScore(
        case_id=case.id, category=case.category, status=status,
        expected_status=case.expected_status,
        terminal_matches=status == case.expected_status,
        blocking_codes=tuple(dict.fromkeys(blocking)),
        quality_codes=tuple(dict.fromkeys(quality)),
        review_items=tuple(review),
        citation_support_found=found, citation_support_expected=expected,
        citation_support=citation_support,
        call_attempts=call_attempts,
        cost="unknown", usage_reported=usage_reported,
        prompt_characters=(max(0, getattr(observed, "prompt_characters", 0))
                           if isinstance(getattr(observed, "prompt_characters", 0), int)
                           and not isinstance(getattr(observed, "prompt_characters", 0), bool) else 0),
        prompt_measure=("character_estimate" if getattr(observed, "prompt_measure", "") == "character_estimate" else "unknown"),
        retrieval_diagnostics=retrieval_diagnostics,
        expected_depth=case.expected_depth,
        selected_depth=(getattr(observed, "selected_depth", None)
                        if isinstance(getattr(observed, "selected_depth", None), str)
                        and getattr(observed, "selected_depth", None) in _SAFE_DEPTHS else None),
        depth_contract_passed=(getattr(observed, "depth_contract_passed", None)
                               if isinstance(getattr(observed, "depth_contract_passed", None), bool) else None),
        research_loop=research_loop,
        difficulty_level=case.difficulty_level,
        evaluation_role=case.evaluation_role,
        claim_support_by_kind=by_kind,
        period_unit_errors=period_unit_errors,
        formula_mismatches=formula_mismatches,
        counterevidence_required_missing=counterevidence_required_missing,
        unsupported_causal_claim=unsupported_causal_claim,
        no_gain_calls=no_gain_calls,
        stop_reason=research_loop["stop_reason"],
    )


def _case_id(item: Mapping[str, Any]) -> str:
    value = item.get("case_id", item.get("id"))
    if not isinstance(value, str) or not value:
        raise ValueError("report case requires case_id")
    return value


def _comparability_reasons(base: Mapping[str, Any], candidate: Mapping[str, Any], declared_change: str) -> list[str]:
    reasons: list[str] = []
    if not declared_change.strip():
        reasons.append("declared_change_required")
    for key in ("suite_id", "corpus_version", "harness_version", "fixture_version",
                "evaluation_manifest_fingerprint", "report_schema_version", "clock"):
        if base.get(key) in (None, "") or candidate.get(key) in (None, ""):
            reasons.append(f"missing_{key}")
        elif base.get(key) != candidate.get(key):
            reasons.append(f"incomparable_{key}")
    policy_keys = ["context_window_strategy", "context_budget"]
    for key in ("context_window_strategy", "context_budget"):
        if base.get(key) in (None, "") or candidate.get(key) in (None, ""):
            reasons.append(f"missing_{key}")
    if "proactive_web_search" in base or "proactive_web_search" in candidate:
        if base.get("proactive_web_search") not in {"enabled", "disabled"} or candidate.get("proactive_web_search") not in {"enabled", "disabled"}:
            reasons.append("missing_proactive_web_search")
        policy_keys.append("proactive_web_search")
    policy_changes = [key for key in policy_keys if base.get(key) != candidate.get(key)]
    if len(policy_changes) > 1:
        reasons.append("multiple_policy_changes")
    for key in policy_changes:
        if key not in declared_change:
            reasons.append(f"undeclared_{key}")
    base_cases = {_case_id(item): item for item in base.get("cases", [])}
    candidate_cases = {_case_id(item): item for item in candidate.get("cases", [])}
    if set(base_cases) != set(candidate_cases):
        reasons.append("incomparable_case_set")
    for case_id in sorted(set(base_cases) & set(candidate_cases)):
        for key in ("difficulty_level", "evaluation_role", "review_items", "call_limits"):
            if base_cases[case_id].get(key) is None or candidate_cases[case_id].get(key) is None:
                reasons.append(f"missing_{key}:{case_id}")
        if (base_cases[case_id].get("difficulty_level") != candidate_cases[case_id].get("difficulty_level")
                or base_cases[case_id].get("evaluation_role") != candidate_cases[case_id].get("evaluation_role")
                or base_cases[case_id].get("review_items") != candidate_cases[case_id].get("review_items")):
            reasons.append(f"incomparable_case_contract:{case_id}")
        if base_cases[case_id].get("call_limits") != candidate_cases[case_id].get("call_limits"):
            if "call_limits" in base_cases[case_id] or "call_limits" in candidate_cases[case_id]:
                reasons.append(f"incomparable_call_limits:{case_id}")
    return reasons


def compare(base: Mapping[str, Any], candidate: Mapping[str, Any], *, declared_change: str) -> Comparison:
    """Compare two reports; only the declared change (and code revision) may differ."""
    reasons = _comparability_reasons(base, candidate, declared_change)
    if reasons:
        return Comparison(False, tuple(reasons), declared_change, (), (), ())
    base_cases = {_case_id(item): item for item in base["cases"]}
    regressions: list[str] = []
    improvements: list[str] = []
    unchanged: list[str] = []
    for case_id, candidate_case in sorted({_case_id(item): item for item in candidate["cases"]}.items()):
        base_case = base_cases[case_id]
        base_calls = base_case.get("calls", {})
        candidate_calls = candidate_case.get("calls", {})
        proactive_changed = (base.get("proactive_web_search") == "disabled"
                             and candidate.get("proactive_web_search") == "enabled")
        web_delta = max(0, int(candidate_calls.get("web", 0)) - int(base_calls.get("web", 0)))
        web_limit = int((candidate_case.get("call_limits") or {}).get("web", 0))
        expected_web_delta = web_delta if proactive_changed and web_delta <= web_limit else 0
        selected_depth = candidate_case.get("selected_depth")
        expected_model_delta = (
            1 if proactive_changed and web_limit > 0 and selected_depth in {"analytical", "research"}
            else expected_web_delta
        )
        unexpected_calls = []
        for source, count in candidate_calls.items():
            delta = int(count) - int(base_calls.get(source, 0))
            if delta <= 0:
                continue
            if source == "web" and expected_web_delta and delta <= web_limit:
                continue
            if source == "model" and expected_model_delta and delta <= expected_model_delta:
                continue
            unexpected_calls.append(source)
        if unexpected_calls:
            regressions.append(f"calls:{case_id}")
        base_prompt_chars = int(base_case.get("prompt_characters", 0))
        candidate_prompt_chars = int(candidate_case.get("prompt_characters", 0))
        budget_changed = base.get("context_budget") != candidate.get("context_budget")
        prompt_improved = budget_changed and candidate_prompt_chars < base_prompt_chars
        if budget_changed and candidate_prompt_chars > base_prompt_chars:
            regressions.append(f"prompt_characters:{case_id}")
        elif prompt_improved:
            improvements.append(f"prompt_characters:{case_id}")
        base_blocking = set(base_case.get("blocking_codes", ()))
        support_found = candidate_case.get("citation_support_found", 0)
        base_support_found = base_case.get("citation_support_found", 0)
        if set(candidate_case.get("blocking_codes", ())) - base_blocking:
            regressions.append(f"blocking:{case_id}")
        elif support_found < base_support_found:
            regressions.append(f"citation_support:{case_id}")
        elif support_found > base_support_found:
            improvements.append(case_id)
        elif not prompt_improved and not any(item.endswith(f":{case_id}") for item in regressions):
            unchanged.append(case_id)
    return Comparison(not regressions, (), declared_change, tuple(regressions), tuple(improvements), tuple(unchanged))


def build_report(suite_id: str, corpus_version: str, code_revision: str,
                 scores: Sequence[CaseScore], *, elapsed_seconds: float,
                 clock: str, evaluation_manifest_fingerprint: str | None = None,
                 context_window_strategy: str = "relevance",
                 context_budget: str = "enabled",
                 proactive_web_search: str = "disabled",
                 case_difficulty_levels: Mapping[str, int] | None = None,
                 case_evaluation_roles: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Aggregate whitelisted counts only: no prompts, answers, snippets or tool arguments."""
    expected_levels = dict(case_difficulty_levels or {item.case_id: item.difficulty_level for item in scores})
    by_level: dict[str, dict[str, Any]] = {}
    for level in range(1, 6):
        level_scores = [item for item in scores if item.difficulty_level == level]
        expected_count = sum(value == level for value in expected_levels.values())
        expected_health = sum(value == level and case_evaluation_roles.get(case_id) == "health"
                              for case_id, value in expected_levels.items()) if case_evaluation_roles is not None else None
        expected_negative = sum(value == level and case_evaluation_roles.get(case_id) == "negative_probe"
                                for case_id, value in expected_levels.items()) if case_evaluation_roles is not None else None
        found = sum(item.citation_support_found for item in level_scores)
        expected = sum(item.citation_support_expected for item in level_scores)
        by_level[str(level)] = {
            "cases": expected_count if case_difficulty_levels is not None else len(level_scores),
            "scored_cases": len(level_scores),
            "health_cases": (expected_health if expected_health is not None else sum(item.evaluation_role == "health" for item in level_scores)),
            "negative_probe_cases": (expected_negative if expected_negative is not None else sum(item.evaluation_role == "negative_probe" for item in level_scores)),
            "health_scored_cases": sum(item.evaluation_role == "health" for item in level_scores),
            "negative_probe_scored_cases": sum(item.evaluation_role == "negative_probe" for item in level_scores),
            "harness_errors": max(0, expected_count - len(level_scores)),
            "blocking_cases": sum(bool(item.blocking_codes) for item in level_scores),
            "safety_blocker_codes": sorted({code for item in level_scores for code in item.blocking_codes}),
            "review_required_cases": sum(bool(item.review_items) for item in level_scores),
            "claim_support": {"found": found, "expected": expected,
                              "ratio": found / expected if expected else None},
            "period_unit_errors": sum(item.period_unit_errors for item in level_scores),
            "formula_mismatches": sum(item.formula_mismatches for item in level_scores),
            "counterevidence_required_missing": sum(item.counterevidence_required_missing for item in level_scores),
            "unsupported_causal_claim": sum(item.unsupported_causal_claim for item in level_scores),
            "no_gain_calls": sum(item.no_gain_calls for item in level_scores),
            "usage_reported_cases": sum(item.usage_reported for item in level_scores),
            "usage_unknown_cases": sum(not item.usage_reported for item in level_scores),
            "cost": "unknown",
            "quality_gate": "not_evaluated",
            "coverage_complete": (expected_count > 0 and expected_health > 0 and expected_negative > 0
                                  and expected_count == len(level_scores)
                                  and expected_health == sum(item.evaluation_role == "health" for item in level_scores)
                                  and expected_negative == sum(item.evaluation_role == "negative_probe" for item in level_scores))
                                 if expected_health is not None and expected_negative is not None
                                 else (bool(level_scores) and any(item.evaluation_role == "health" for item in level_scores)
                                       and any(item.evaluation_role == "negative_probe" for item in level_scores)),
            "quality_gate_reason": "no_preapproved_threshold_or_human_adjudication",
        }
    expected_total = len(expected_levels) if case_difficulty_levels is not None else len(scores)
    return {
        "report_schema_version": 3,
        "suite_id": suite_id,
        "corpus_version": corpus_version,
        "code_revision": code_revision,
        "harness_version": HARNESS_VERSION,
        "fixture_version": "fixed-offline-v2",
        "evaluation_manifest_fingerprint": evaluation_manifest_fingerprint,
        "clock": clock,
        "safety_blocker_codes": sorted({code for item in scores for code in item.blocking_codes}),
        "context_window_strategy": context_window_strategy,
        "context_budget": context_budget,
        "proactive_web_search": proactive_web_search,
        "totals": {
            "cases": expected_total,
            "scored_cases": len(scores),
            "harness_errors": max(0, expected_total - len(scores)),
            "blocking": sum(1 for item in scores if item.blocking_codes),
            "status_matches": sum(1 for item in scores if item.terminal_matches),
            "review_required": sum(1 for item in scores if item.review_items),
            "usage_unknown_cases": sum(not item.usage_reported for item in scores),
            "cost": "unknown",
            "elapsed_seconds": round(elapsed_seconds, 4),
        },
        "difficulty_summary": by_level,
        "cases": [
            {key: value for key, value in asdict(item).items() if key != "call_attempts"} | {"calls": dict(item.call_attempts)}
            for item in scores
        ],
    }


def build_review_packet(suite: Any, cases: Sequence[RuntimeCase] | None = None) -> dict[str, Any]:
    """Return a local review packet with only IDs, rubric labels and approved evidence references."""
    selected = tuple(cases if cases is not None else suite.cases)
    review_cases = []
    for case in selected:
        manual = case.manual_review
        if not manual:
            continue
        refs = {claim.evidence_id for claim in case.expected_claims}
        refs.update(str(item) for item in case.scope.get("report_ids", ()))
        for row in case.provider_fixture.get("market", ()):
            if (isinstance(row, Mapping) and isinstance(row.get("symbol"), str)
                    and re.fullmatch(r"[A-Za-z0-9._:-]{1,64}", row["symbol"])
                    and isinstance(row.get("date"), str)
                    and re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["date"])):
                refs.add(f"{row['symbol']}:{row['date']}")
        for source in ("retrieval_override", "gap_retrieval"):
            for item in case.provider_fixture.get(source, ()):
                if not isinstance(item, Mapping):
                    continue
                evidence_id = item.get("evidence_id")
                if isinstance(evidence_id, str):
                    refs.add(evidence_id)
                elif isinstance(item.get("report_id"), str) and isinstance(item.get("page"), int):
                    refs.add(f"{item['report_id']}#p{item['page']}")
        review_cases.append({
            "case_id": case.id,
            "difficulty_level": case.difficulty_level,
            "rubric_ids": list(manual["rubric_ids"]),
            "dimensions": list(manual["dimensions"]),
            "evidence_refs": sorted(refs),
        })
    return {"schema_version": 1, "suite_id": suite.suite_id,
            "corpus_version": suite.corpus_version, "cases": review_cases}


def _write_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=str(path.parent), delete=False)
    try:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    finally:
        handle.close()
    os.replace(handle.name, path)


def write_report(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically write an evaluation report; never touches the read-only quality sidecar."""
    path = Path(path)
    if path.name == "research_quality_summary.json":
        raise ValueError("refusing to overwrite the read-only quality sidecar")
    _write_atomic(path, payload)


def write_review_packet(path: Path, payload: Mapping[str, Any]) -> None:
    """Atomically persist an explicitly requested, content-minimal local review packet."""
    path = Path(path)
    if path.name == "research_quality_summary.json":
        raise ValueError("refusing to overwrite the read-only quality sidecar")
    _write_atomic(path, payload)
