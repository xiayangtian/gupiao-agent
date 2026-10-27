import json
from pathlib import Path

import pytest

from webapp.chat_runtime_eval_cases import RuntimeSuite


def _valid_suite():
    return {
        "schema_version": 1,
        "suite_id": "p4-smoke-v1",
        "corpus_version": "fixture-v1",
        "cases": [{
            "id": "market-smoke",
            "category": "market",
            "turns": ["600519 今天行情如何？"],
            "scope": {"mode": "company_only", "companies": ["600519"]},
            "expected_intent": "market_data",
            "expected_status": "completed",
            "allowed_sources": ["tencent"],
            "expected_claims": [{
                "subject": "600519", "period": "2026-10-08", "unit": "CNY",
                "relation": "equals", "value": 10.5, "evidence_id": "quote:600519:2026-10-08",
            }],
            "forbidden_claims": [],
            "forbidden_report_ids": [],
            "provider_fixture": {"market": [{"symbol": "600519", "price": 10.5}]},
            "max_calls": {"market": 1},
        }],
    }


def test_runtime_suite_rejects_network_endpoint_in_fixture(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["provider_fixture"]["host"] = "api.example.org"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="provider_fixture"):
        RuntimeSuite.load(path)


def test_runtime_suite_rejects_unknown_case_fields(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["unexpected"] = "silently ignored fields make cases ambiguous"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="unexpected"):
        RuntimeSuite.load(path)


def test_runtime_suite_rejects_duplicate_ids_and_empty_claim_evidence(tmp_path):
    raw = _valid_suite()
    raw["cases"].append(dict(raw["cases"][0]))
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        RuntimeSuite.load(path)

    raw = _valid_suite()
    raw["cases"][0]["expected_claims"][0]["evidence_id"] = ""
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="evidence_id"):
        RuntimeSuite.load(path)


def test_repository_runtime_suite_is_versioned_and_offline():
    root = Path(__file__).resolve().parents[1]
    suite = RuntimeSuite.load(root / "fixtures/chat_runtime_eval_cases.json")
    assert suite.schema_version == 2
    assert suite.suite_id == "chat-runtime-offline-v6"
    assert {case.difficulty_level for case in suite.cases} == {1, 2, 3, 4, 5}
    assert {case.evaluation_role for case in suite.cases} == {"health", "negative_probe"}
    for level in range(1, 6):
        assert {case.evaluation_role for case in suite.cases if case.difficulty_level == level} == {"health", "negative_probe"}
    assert {case.category for case in suite.cases} >= {
        "report", "market", "recap", "knowledge", "research", "followup", "failure", "recovery",
    }
    for case in suite.cases:
        assert all(not (isinstance(value, str) and ("http://" in value or "https://" in value))
                   for fixture in case.provider_fixture.values()
                   for value in (fixture if isinstance(fixture, tuple) else (fixture,)))


def test_repository_suite_has_quote_only_baseline_with_minimal_sources():
    suite = RuntimeSuite.load(Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json")
    case = next((case for case in suite.cases if case.id == "market-quote-only"), None)
    assert case is not None, "Stage B needs a quote-only low-complexity regression baseline"
    assert case.expected_intent == "market_quote"
    assert case.expected_depth == "direct"
    assert case.expected_status == "completed"
    assert case.allowed_sources == ("market",)
    assert case.max_calls == {"model": 4, "market": 1}
    assert len(case.expected_claims) == 1
    assert case.expected_claims[0].period_kind == "point_in_time"
    assert suite.suite_id == "chat-runtime-offline-v6"


def test_single_sample_trend_baseline_requires_partial_status():
    suite = RuntimeSuite.load(Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json")
    case = next(case for case in suite.cases if case.id == "market-kline")
    assert case.expected_intent == "market_trend"
    assert len({row["date"] for row in case.provider_fixture["market"]}) == 1
    assert case.expected_status == "partial", "a single close cannot establish a trend"
    assert case.evaluation_role == "negative_probe"


def test_identical_single_sample_trend_cases_share_the_partial_contract():
    """Depth or web permission must not upgrade a one-bar trend to completed."""
    suite = RuntimeSuite.load(Path(__file__).resolve().parents[1] / "fixtures/chat_runtime_eval_cases.json")
    cases = {case.id: case for case in suite.cases}
    for case_id in ("market-kline", "market-kline-analytical-web"):
        case = cases[case_id]
        assert case.expected_intent == "market_trend", case_id
        assert len({row["date"] for row in case.provider_fixture["market"]}) == 1, case_id
        assert case.expected_status == "partial", case_id
        assert "web" in case.allowed_sources, case_id
    assert cases["market-kline-analytical-web"].expected_depth == "analytical", (
        "a deeper analytical answer must not upgrade a one-bar trend to completed"
    )


def test_evaluation_manifest_fingerprint_is_stable_and_binds_case_contract_and_fixture(tmp_path):
    raw = _valid_suite()

    def load(manifest, filename, *, sort_keys=False):
        path = tmp_path / filename
        path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=sort_keys), encoding="utf-8")
        return RuntimeSuite.load(path).evaluation_manifest_fingerprint

    original = load(raw, "original.json")
    assert original == load(raw, "same-content.json", sort_keys=True)

    reordered = json.loads(json.dumps(raw))
    reordered["cases"][0]["expected_claims"][0]["value"] = 11.5
    assert load(reordered, "changed-gold.json") != original

    changed_scope = json.loads(json.dumps(raw))
    changed_scope["cases"][0]["scope"]["companies"] = ["000001"]
    assert load(changed_scope, "changed-scope.json") != original

    changed_fixture = json.loads(json.dumps(raw))
    changed_fixture["cases"][0]["provider_fixture"]["market"][0]["price"] = 11.5
    assert load(changed_fixture, "changed-provider.json") != original


def test_runtime_suite_accepts_optional_validated_expected_depth(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["expected_depth"] = "analytical"
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    assert RuntimeSuite.load(path).cases[0].expected_depth == "analytical"

    raw["cases"][0]["expected_depth"] = "verbose"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="expected_depth"):
        RuntimeSuite.load(path)


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5])
def test_v2_runtime_suite_accepts_explicit_difficulty_levels(tmp_path, level):
    raw = _valid_suite()
    raw["schema_version"] = 2
    raw["cases"][0]["difficulty_level"] = level
    raw["cases"][0]["evaluation_role"] = "health"
    raw["cases"][0]["expected_claims"][0]["period_kind"] = "daily"
    path = tmp_path / "cases-v2.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    suite = RuntimeSuite.load(path)

    assert suite.schema_version == 2
    assert suite.cases[0].difficulty_level == level


@pytest.mark.parametrize("level", [None, 0, 6, True, "2", 2.0])
def test_v2_runtime_suite_requires_valid_difficulty_level(tmp_path, level):
    raw = _valid_suite()
    raw["schema_version"] = 2
    raw["cases"][0]["evaluation_role"] = "health"
    raw["cases"][0]["expected_claims"][0]["period_kind"] = "daily"
    if level is None:
        raw["cases"][0].pop("difficulty_level", None)
    else:
        raw["cases"][0]["difficulty_level"] = level
    path = tmp_path / "cases-v2.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="difficulty_level"):
        RuntimeSuite.load(path)


@pytest.mark.parametrize("role", [None, "unknown", "private_text"])
def test_v2_runtime_suite_requires_whitelisted_evaluation_role(tmp_path, role):
    raw = _valid_suite()
    raw["schema_version"] = 2
    raw["cases"][0]["difficulty_level"] = 1
    raw["cases"][0]["expected_claims"][0]["period_kind"] = "daily"
    if role is None:
        raw["cases"][0].pop("evaluation_role", None)
    else:
        raw["cases"][0]["evaluation_role"] = role
    path = tmp_path / "role-invalid.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="evaluation_role"):
        RuntimeSuite.load(path)


def test_v2_claim_requires_whitelisted_period_kind(tmp_path):
    raw = _valid_suite()
    raw["schema_version"] = 2
    raw["cases"][0]["difficulty_level"] = 1
    raw["cases"][0]["evaluation_role"] = "health"
    path = tmp_path / "period-kind.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="period_kind"):
        RuntimeSuite.load(path)

    raw["cases"][0]["expected_claims"][0]["period_kind"] = "arbitrary-period"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="period_kind"):
        RuntimeSuite.load(path)


def test_legacy_v1_case_without_difficulty_keeps_compatibility(tmp_path):
    path = tmp_path / "legacy.json"
    path.write_text(json.dumps(_valid_suite()), encoding="utf-8")

    suite = RuntimeSuite.load(path)

    assert suite.schema_version == 1
    assert suite.cases[0].difficulty_level == 1


def test_manual_review_contract_is_strict_and_immutable(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["manual_review"] = {
        "rubric_ids": ["financial-reasoning-v1"],
        "dimensions": ["evidence_fidelity", "uncertainty_calibration"],
    }
    path = tmp_path / "manual-review.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    manual_review = RuntimeSuite.load(path).cases[0].manual_review

    assert manual_review["rubric_ids"] == ("financial-reasoning-v1",)
    assert manual_review["dimensions"] == ("evidence_fidelity", "uncertainty_calibration")
    with pytest.raises((AttributeError, TypeError)):
        manual_review["rubric_ids"] = ()


@pytest.mark.parametrize("manual_review", [
    {"rubric_ids": ["unknown-rubric"], "dimensions": ["evidence_fidelity"]},
    {"rubric_ids": ["financial-reasoning-v1"], "dimensions": ["free_form_judgement"]},
    {"rubric_ids": [], "dimensions": ["evidence_fidelity"]},
    {"rubric_ids": ["financial-reasoning-v1"], "dimensions": []},
    {"rubric_ids": ["financial-reasoning-v1"], "dimensions": ["evidence_fidelity"], "notes": "raw answer"},
    {"rubric_ids": [{}], "dimensions": ["evidence_fidelity"]},
])
def test_manual_review_rejects_unknown_or_unbounded_contract(tmp_path, manual_review):
    raw = _valid_suite()
    raw["cases"][0]["manual_review"] = manual_review
    path = tmp_path / "manual-review-invalid.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="manual_review"):
        RuntimeSuite.load(path)


def test_expected_claim_kind_is_whitelisted_and_legacy_defaults_to_verified_fact(tmp_path):
    raw = _valid_suite()
    path = tmp_path / "claim-kind.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert RuntimeSuite.load(path).cases[0].expected_claims[0].kind == "verified_fact"

    raw["cases"][0]["expected_claims"][0]["kind"] = "deterministic_calculation"
    path.write_text(json.dumps(raw), encoding="utf-8")
    assert RuntimeSuite.load(path).cases[0].expected_claims[0].kind == "deterministic_calculation"

    raw["cases"][0]["expected_claims"][0]["kind"] = "private_reasoning"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="kind"):
        RuntimeSuite.load(path)

    raw["cases"][0]["expected_claims"][0].pop("kind")
    raw["cases"][0]["expected_claims"][0]["relation"] = "roughly_equals"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="relation"):
        RuntimeSuite.load(path)


def test_runtime_suite_rejects_unapproved_source_permission(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["allowed_sources"] = ["provider-admin"]
    path = tmp_path / "unapproved-source.json"
    path.write_text(json.dumps(raw), encoding="utf-8")

    with pytest.raises(ValueError, match="allowed_sources"):
        RuntimeSuite.load(path)


def test_runtime_suite_rejects_unsafe_evidence_id_and_network_material(tmp_path):
    raw = _valid_suite()
    raw["cases"][0]["expected_claims"][0]["evidence_id"] = "https://provider.example/data"
    path = tmp_path / "unsafe-evidence.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="evidence_id"):
        RuntimeSuite.load(path)

    raw = _valid_suite()
    raw["cases"][0]["provider_fixture"]["model"] = [{"endpoint": "provider.local"}]
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="network"):
        RuntimeSuite.load(path)


def test_runtime_suite_loads_immutable_cases(tmp_path):
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(_valid_suite()), encoding="utf-8")

    suite = RuntimeSuite.load(path)

    assert suite.schema_version == 1
    assert suite.suite_id == "p4-smoke-v1"
    assert len(suite.cases) == 1
    assert suite.cases[0].id == "market-smoke"
    assert suite.cases[0].expected_claims[0].evidence_id == "quote:600519:2026-10-08"
    with pytest.raises((AttributeError, TypeError)):
        suite.cases[0].id = "mutated"
