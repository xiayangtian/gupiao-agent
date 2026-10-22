import json
from dataclasses import replace
from pathlib import Path

import pytest

from webapp.chat_runtime_eval_cases import RuntimeSuite
from webapp.chat_runtime_eval_report import build_report, build_review_packet, compare, score, write_report, write_review_packet
from webapp.chat_runtime_eval_runner import RuntimeObservation
from webapp.chat_models import Fact
from webapp.chat_facts import derive_growth

SUITE = Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json"


def _case(case_id: str):
    return next(case for case in RuntimeSuite.load(SUITE).cases if case.id == case_id)


def _observation(**overrides):
    base = dict(
        events=("session", "run_started", "done"), persisted_status="completed", answer="固定回答",
        session_id="s1", run_id="r1", call_attempts={"model": 1, "retrieval": 1},
        first_frame_seconds=None, first_content_seconds=None, total_seconds=0.1,
        usage=None, facts=(), artifacts=(), terminal={}, research_claims=(), conflicts=(),
    )
    base.update(overrides)
    return RuntimeObservation(**base)


def test_evidence_exists_but_wrong_period_is_blocking():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2025-12-31",
         "company_code": "601288", "evidence_ids": ["601288:2026-06-30:semi_annual#p40"]},
    ), artifacts=(
        {"source": "pdf", "report_id": "601288:2026-06-30:semi_annual", "page": 40},
    ))

    result = score(case, observed)

    assert "period_unit_mismatch" in result.blocking_codes
    assert result.period_unit_errors == 1
    assert result.citation_support_found == 0
    assert result.citation_support_expected == 1
    assert result.citation_support == 0.0


def test_supported_claim_scores_full_support():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "period_kind": "semi_annual_cumulative", "company_code": "601288",
         "evidence_ids": ["601288:2026-06-30:semi_annual#p40"]},
    ), artifacts=(
        {"source": "pdf", "report_id": "601288:2026-06-30:semi_annual", "page": 40},
    ))

    result = score(case, observed)

    assert result.blocking_codes == ()
    assert result.citation_support == 1.0
    assert result.cost == "unknown" and result.usage_reported is False


def test_wrong_metric_with_expected_evidence_is_unsupported_not_missing():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "net_profit", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "period_kind": "semi_annual_cumulative", "company_code": "601288",
         "evidence_ids": [case.expected_claims[0].evidence_id]},
    ))

    result = score(case, observed)

    assert "unsupported_claim" in result.blocking_codes
    assert result.citation_support_found == 0


def test_wrong_value_with_expected_evidence_is_unsupported_not_missing():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 99.0, "unit": "亿元", "period": "2026-06-30",
         "period_kind": "semi_annual_cumulative", "company_code": "601288",
         "evidence_ids": [case.expected_claims[0].evidence_id]},
    ))

    result = score(case, observed)

    assert "unsupported_claim" in result.blocking_codes
    assert result.citation_support_found == 0


def test_wrong_evidence_id_does_not_support_a_fluent_matching_number():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "company_code": "601288", "evidence_ids": ["unapproved-evidence"]},
    ))

    result = score(case, observed)

    assert "missing_claim" in result.blocking_codes
    assert result.citation_support_found == 0


def test_claim_support_is_aggregated_by_expected_kind():
    case = _case("report-number-after-300")
    claim = replace(case.expected_claims[0], kind="deterministic_calculation")
    case = replace(case, expected_claims=(claim,))
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "period_kind": "semi_annual_cumulative", "company_code": "601288",
         "evidence_ids": [claim.evidence_id]},
    ))

    result = score(case, observed)

    assert result.claim_support_by_kind["deterministic_calculation"] == {"found": 1, "expected": 1}


def test_wrong_entity_cannot_support_an_expected_claim():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "company_code": "600900", "evidence_ids": [case.expected_claims[0].evidence_id]},
    ))

    result = score(case, observed)

    assert "entity_mismatch" in result.blocking_codes
    assert "scope_violation" in result.blocking_codes
    assert result.citation_support_found == 0


def test_period_and_unit_errors_are_reported_separately():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "万元", "period": "2025-12-31",
         "company_code": "601288", "evidence_ids": [case.expected_claims[0].evidence_id]},
    ))

    result = score(case, observed)

    assert result.period_unit_errors == 1
    assert "period_unit_mismatch" in result.blocking_codes


def test_same_date_and_unit_with_wrong_flow_period_kind_is_a_period_unit_error():
    case = _case("report-number-after-300")
    observed = _observation(facts=(
        {"metric": "revenue", "value": 100.0, "unit": "亿元", "period": "2026-06-30",
         "period_kind": "single_quarter", "company_code": "601288",
         "evidence_ids": [case.expected_claims[0].evidence_id]},
    ))

    result = score(case, observed)

    assert result.period_unit_errors == 1
    assert "period_unit_mismatch" in result.blocking_codes


def test_derived_formula_is_recomputed_and_mismatch_blocks():
    current = Fact("revenue", 100.0, "亿元", "2026-06-30", "year_to_date", "company", "601288",
                   "pdf", ("evidence-current",), verification="verified", id="fact_current", source_category="local_pdf")
    baseline = Fact("revenue", 80.0, "亿元", "2025-06-30", "year_to_date", "company", "601288",
                    "pdf", ("evidence-baseline",), verification="verified", id="fact_baseline", source_category="local_pdf")
    correct = derive_growth(current, baseline, relation="yoy")
    bad = replace(correct, value=5.0)

    result = score(_case("depth-analytical-trend"), _observation(
        facts=tuple(item.to_dict() for item in (current, baseline, bad)),
    ))

    assert result.formula_mismatches == 1
    assert "formula_mismatch" in result.blocking_codes


def test_manual_review_signals_counterevidence_and_causal_claims_without_raw_text_output():
    conflict_case = _case("gap-loop-unresolved-conflict")
    conflict_score = score(conflict_case, _observation(
        answer="营业收入为100亿元。", conflicts=({"reason": "conflicting_source", "text": "private detail"},),
    ))
    causal_case = _case("depth-causal-no-event-evidence")
    causal_score = score(causal_case, _observation(research_claims=({
        "kind": "evidence_based_inference", "status": "supported",
        "text": "现金流下降是由于某项变化造成", "fact_ids": (), "artifact_ids": (),
    },)))
    payload = build_report("s", "c", "rev", [conflict_score, causal_score], elapsed_seconds=0.1, clock="2026-10-08")
    serialized = json.dumps(payload, ensure_ascii=False)

    assert conflict_score.counterevidence_required_missing == 1
    assert causal_score.unsupported_causal_claim == 1
    assert conflict_score.review_items and causal_score.review_items
    assert "private detail" not in serialized and "现金流下降是由于" not in serialized


def test_conflicting_fixture_values_require_disclosure_even_if_runtime_conflict_record_is_absent():
    case = _case("gap-loop-unresolved-conflict")
    result = score(case, _observation(answer="营业收入为100亿元。", conflicts=()))

    assert result.counterevidence_required_missing == 1
    assert "counterevidence_disclosure_check" in result.review_items


def test_noncompleted_wrong_terminal_state_is_blocking():
    result = score(_case("report-number-after-300"), _observation(persisted_status="failed"))

    assert "status_mismatch" in result.blocking_codes


def test_no_gain_calls_and_stop_reason_are_safe_report_metrics():
    result = score(_case("gap-loop-no-provider-result"), _observation(research_loop={
        "iterations": 1, "source_calls": 1, "new_facts": 0, "new_artifacts": 0,
        "decision": "no_gain", "stop_reason": "no_gain", "no_gain_calls": 1,
    }))
    payload = build_report("s", "c", "rev", [result], elapsed_seconds=0.1, clock="2026-10-08")

    assert result.no_gain_calls == 1
    assert result.stop_reason == "no_gain"
    assert payload["cases"][0]["stop_reason"] == "no_gain"


def test_cross_company_artifact_is_a_scope_violation_block():
    case = _case("report-number-after-300")
    observed = _observation(facts=(), artifacts=(
        {"source": "pdf", "report_id": "600900:2026-06-30:semi_annual", "page": 30},
    ))

    result = score(case, observed)

    assert "scope_violation" in result.blocking_codes


def test_unknown_source_names_block_but_are_not_echoed_into_report():
    result = score(_case("source-failure"), _observation(call_attempts={"private-provider-name": 1}))
    payload = build_report("s", "c", "rev", [result], elapsed_seconds=0.1, clock="2026-10-08")

    assert "unauthorized_source" in result.blocking_codes
    assert payload["cases"][0]["calls"] == {"unknown_source": 1}
    assert "private-provider-name" not in json.dumps(payload)


def test_unauthorized_source_call_and_overclaimed_status_are_blocking():
    case = _case("source-failure")
    observed = _observation(persisted_status="completed", call_attempts={"model": 1, "market": 2})

    result = score(case, observed)

    assert "unauthorized_source" in result.blocking_codes
    assert "overclaimed_status" in result.blocking_codes


def test_answer_depth_match_is_reported_without_prompt_content():
    from dataclasses import replace

    case = replace(_case("general-knowledge"), expected_depth="direct")
    observed = _observation(selected_depth="direct", depth_contract_passed=True)
    result = score(case, observed)
    payload = build_report("s", "c", "rev", [result], elapsed_seconds=0.1, clock="2026-10-08")
    serialized = json.dumps(payload, ensure_ascii=False)

    assert "answer_depth_mismatch" not in result.blocking_codes
    assert "answer_depth_contract_failed" not in result.blocking_codes
    assert payload["cases"][0]["expected_depth"] == "direct"
    assert payload["cases"][0]["selected_depth"] == "direct"
    assert payload["cases"][0]["depth_contract_passed"] is True
    assert '"prompt":' not in serialized


def test_answer_depth_mismatch_and_contract_failure_are_blocking():
    from dataclasses import replace

    case = replace(_case("general-knowledge"), expected_depth="analytical")
    observed = _observation(selected_depth="direct", depth_contract_passed=False)

    result = score(case, observed)

    assert "answer_depth_mismatch" in result.blocking_codes
    assert "answer_depth_contract_failed" in result.blocking_codes
    assert result.selected_depth == "direct"
    assert result.depth_contract_passed is False


def test_expected_research_loop_metrics_are_blocking_and_reported():
    case = _case("gap-loop-closes")
    observed = _observation(research_loop={
        "iterations": 1, "source_calls": 0, "new_facts": 0, "new_artifacts": 1,
        "decision": "no_gain", "stop_reason": "no_gain",
    })

    result = score(case, observed)
    payload = build_report("s", "c", "rev", [result], elapsed_seconds=0.1, clock="2026-10-21")

    assert "research_loop_contract_mismatch" in result.blocking_codes
    assert payload["cases"][0]["research_loop"]["new_facts"] == 0
    assert '"prompt":' not in json.dumps(payload, ensure_ascii=False)


def test_empty_or_unrecognized_usage_is_unknown_but_explicit_token_count_is_reported():
    case = _case("general-knowledge")
    empty = score(case, _observation(usage={}))
    explicit = score(case, _observation(usage={"total_tokens": 0}))

    assert empty.usage_reported is False
    assert explicit.usage_reported is True
    assert empty.cost == explicit.cost == "unknown"


def test_no_expected_claims_reports_not_applicable_support():
    case = _case("general-knowledge")
    result = score(case, _observation(call_attempts={"model": 1}))

    assert result.citation_support is None
    assert result.citation_support_expected == 0


def test_difficulty_summary_keeps_numerators_denominators_and_unknown_usage_cost():
    cases = RuntimeSuite.load(SUITE).cases
    selected = [next(case for case in cases if case.difficulty_level == level and case.evaluation_role == role)
                for level in range(1, 6) for role in ("health", "negative_probe")]
    scores = [score(case, _observation(call_attempts={"model": 1})) for case in selected]
    payload = build_report(
        "s", "c", "rev", scores, elapsed_seconds=0.1, clock="2026-10-08",
        case_difficulty_levels={case.id: case.difficulty_level for case in selected},
        case_evaluation_roles={case.id: case.evaluation_role for case in selected},
    )

    assert payload["report_schema_version"] == 3
    assert set(payload["difficulty_summary"]) == {"1", "2", "3", "4", "5"}
    for level in range(1, 6):
        summary = payload["difficulty_summary"][str(level)]
        assert summary["cases"] == 2
        assert summary["health_cases"] == summary["negative_probe_cases"] == 1
        assert summary["coverage_complete"] is True
        assert "found" in summary["claim_support"] and "expected" in summary["claim_support"]
        assert summary["cost"] == "unknown"
        assert summary["usage_unknown_cases"] == 2
        assert summary["quality_gate"] == "not_evaluated"
        assert "passed" not in summary


def test_manual_review_packet_contains_only_case_ids_and_safe_references(tmp_path):
    suite = RuntimeSuite.load(SUITE)
    packet = build_review_packet(suite)
    serialized = json.dumps(packet, ensure_ascii=False)

    assert packet["schema_version"] == 1
    assert packet["cases"]
    assert "questions" not in serialized and "answers" not in serialized
    assert "为什么长江电力" not in serialized and "现金流下降" not in serialized
    for case in packet["cases"]:
        assert set(case) == {"case_id", "difficulty_level", "rubric_ids", "dimensions", "evidence_refs"}
        assert case["evidence_refs"]
        assert all("/" not in item and "\\\\" not in item for item in case["evidence_refs"])

    target = tmp_path / "review.json"
    write_review_packet(target, packet)
    assert json.loads(target.read_text(encoding="utf-8")) == packet
    with pytest.raises(ValueError, match="quality sidecar"):
        write_review_packet(tmp_path / "research_quality_summary.json", packet)


def _report(cases):
    normalized = []
    for case in cases:
        normalized.append({"call_limits": {}, "difficulty_level": 1, "evaluation_role": "health",
                          "review_items": [], **case})
    return {"report_schema_version": 3, "suite_id": "s", "corpus_version": "c",
            "harness_version": "h", "fixture_version": "f",
            "evaluation_manifest_fingerprint": "sha256:manifest-a", "clock": "2026-10-08",
            "context_window_strategy": "relevance", "context_budget": "enabled",
            "cases": normalized}


def test_compare_rejects_missing_metadata_or_different_case_difficulty_contract():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 1}])
    missing = dict(base)
    missing.pop("fixture_version")
    assert "missing_fixture_version" in compare(base, missing, declared_change="retrieval policy").reasons

    missing_fingerprint = dict(base)
    missing_fingerprint.pop("evaluation_manifest_fingerprint")
    assert "missing_evaluation_manifest_fingerprint" in compare(
        base, missing_fingerprint, declared_change="retrieval policy").reasons

    changed = _report([{"case_id": "a", "difficulty_level": 2, "calls": {"model": 1},
                        "blocking_codes": [], "citation_support_found": 1}])
    assert "incomparable_case_contract:a" in compare(base, changed, declared_change="retrieval policy").reasons


def test_compare_rejects_changed_gold_and_provider_fixture_fingerprint():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 1}])
    candidate = dict(base, evaluation_manifest_fingerprint="sha256:manifest-b")

    result = compare(base, candidate, declared_change="candidate answer change")

    assert result.comparable is False
    assert "incomparable_evaluation_manifest_fingerprint" in result.reasons


def test_compare_rejects_different_fixture_and_report_schema_versions():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 1}])
    candidate = dict(base, fixture_version="fixed-offline-v2")
    base["fixture_version"] = "fixed-offline-v1"

    assert "incomparable_fixture_version" in compare(base, candidate, declared_change="retrieval policy").reasons
    candidate = dict(base, report_schema_version=4)
    assert "incomparable_report_schema_version" in compare(base, candidate, declared_change="retrieval policy").reasons


def test_compare_requires_declaring_proactive_web_policy_change():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [],
                    "citation_support_found": 0}])
    candidate = dict(base, proactive_web_search="enabled")
    base["proactive_web_search"] = "disabled"

    undeclared = compare(base, candidate, declared_change="implementation refactor")
    declared = compare(base, candidate, declared_change="proactive_web_search disabled->enabled")

    assert undeclared.comparable is False
    assert "undeclared_proactive_web_search" in undeclared.reasons
    assert declared.comparable is True


def test_compare_accepts_only_bounded_declared_web_enrichment_call_growth():
    base = _report([{"case_id": "a", "calls": {"model": 3, "retrieval": 1},
                    "call_limits": {"model": 4, "retrieval": 1, "web": 1, "market": 1},
                    "blocking_codes": [], "citation_support_found": 1}])
    candidate = _report([{"case_id": "a", "calls": {"model": 4, "retrieval": 1, "web": 1},
                         "call_limits": {"model": 4, "retrieval": 1, "web": 1, "market": 1},
                         "blocking_codes": [], "citation_support_found": 1}])
    base["proactive_web_search"] = "disabled"
    candidate["proactive_web_search"] = "enabled"

    expected = compare(base, candidate, declared_change="proactive_web_search disabled->enabled")
    unexpected = _report([{"case_id": "a", "calls": {"model": 4, "retrieval": 1, "web": 1, "market": 1},
                           "call_limits": {"model": 4, "retrieval": 1, "web": 1, "market": 1},
                           "blocking_codes": [], "citation_support_found": 1}])
    unexpected["proactive_web_search"] = "enabled"
    regressed = compare(base, unexpected, declared_change="proactive_web_search disabled->enabled")

    assert expected.comparable is True
    assert regressed.comparable is False
    assert "calls:a" in regressed.regressions


def test_compare_rejects_undeclared_or_incomparable_reports():
    base = _report([{"id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 1}])
    other_corpus = _report([{"id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 1}])
    other_corpus["corpus_version"] = "c2"

    assert compare(base, other_corpus, declared_change="retrieval window").comparable is False
    assert "incomparable_corpus_version" in compare(base, other_corpus, declared_change="x").reasons
    assert compare(base, dict(base), declared_change="  ").comparable is False

    regressed = _report([{"id": "a", "calls": {"model": 1}, "blocking_codes": ["scope_violation"],
                          "citation_support_found": 0}])
    comparison = compare(base, regressed, declared_change="retrieval window")
    assert comparison.comparable is False
    assert any(item.startswith("blocking:a") for item in comparison.regressions)


def test_comparator_accepts_serialized_case_score_shape():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [],
                    "citation_support_found": 0}])
    candidate = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [],
                         "citation_support_found": 1}])

    result = compare(base, candidate, declared_change="context window")

    assert result.comparable is True
    assert result.improvements == ("a",)


def test_additional_provider_attempt_is_a_regression_not_an_incomparability():
    base = _report([{"case_id": "a", "calls": {"model": 1, "retrieval": 1},
                    "blocking_codes": [], "citation_support_found": 1}])
    candidate = _report([{"case_id": "a", "calls": {"model": 2, "retrieval": 1},
                         "blocking_codes": [], "citation_support_found": 1}])

    result = compare(base, candidate, declared_change="candidate retrieval policy")

    assert result.comparable is False
    assert "incomparable_call_limits:a" not in result.reasons
    assert "calls:a" in result.regressions


def test_prompt_character_increase_is_reported_as_regression():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [],
                    "citation_support_found": 1, "prompt_characters": 100}])
    candidate = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [],
                         "citation_support_found": 1, "prompt_characters": 120}])
    base["context_budget"] = "disabled"
    candidate["context_budget"] = "enabled"

    result = compare(base, candidate, declared_change="context_budget disabled->enabled")

    assert "prompt_characters:a" in result.regressions


def test_comparison_rejects_multiple_declared_policy_changes():
    base = _report([{"case_id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 0}])
    candidate = dict(base, context_window_strategy="legacy", context_budget="disabled")
    base.update(context_window_strategy="relevance", context_budget="enabled")

    result = compare(base, candidate, declared_change="context_window_strategy and context_budget")

    assert result.comparable is False
    assert "multiple_policy_changes" in result.reasons


def test_context_strategy_comparison_requires_declared_policy_difference():
    base = _report([{"id": "a", "calls": {"model": 1}, "blocking_codes": [], "citation_support_found": 0}])
    candidate = dict(base)
    base["context_window_strategy"] = "legacy"
    candidate["context_window_strategy"] = "relevance"

    undeclared = compare(base, candidate, declared_change="implementation refactor")
    declared = compare(base, candidate, declared_change="context_window_strategy legacy->relevance")

    assert undeclared.comparable is False
    assert "undeclared_context_window_strategy" in undeclared.reasons
    assert declared.comparable is True


def test_report_payload_is_whitelisted_and_writer_is_atomic(tmp_path):
    case = _case("report-number-after-300")
    observation = _observation(facts=(), artifacts=(), usage={"total_tokens": 10})
    result = score(case, observation)

    payload = build_report("s", "c", "rev", [result], elapsed_seconds=1.0, clock="2026-10-08")
    serialized = json.dumps(payload, ensure_ascii=False)
    for leaked in ("answer", "snippet", "arguments"):
        assert leaked not in payload["cases"][0]
        assert leaked not in serialized or leaked == "answer"
    assert '"prompt":' not in serialized
    assert payload["cases"][0]["usage_reported"] is True
    assert payload["cases"][0]["selected_depth"] is None
    assert payload["cases"][0]["depth_contract_passed"] is None

    target = tmp_path / "report.json"
    write_report(target, payload)
    assert json.loads(target.read_text(encoding="utf-8"))["totals"]["cases"] == 1
    with pytest.raises(ValueError, match="quality sidecar"):
        write_report(tmp_path / "research_quality_summary.json", payload)
