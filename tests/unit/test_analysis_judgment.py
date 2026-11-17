"""分析判断合同的离线边界；不代表模型质量已验收。"""

import pytest

from financial_report_fetcher.analysis_judgment import AnalysisAssessment, parse_assessment


def _proposal():
    return {
        "version": 1,
        "main_judgment": "现金流承压",
        "support_ids": ["f1"],
        "primary_explanation": "经营现金流下降",
        "alternatives": [], "counterevidence": [], "watch_conditions": [], "limitations": [],
        "confidence": "medium", "confidence_reason": "来源覆盖有限",
    }


def test_valid_assessment_round_trips_without_fabricating_quality_pass():
    result = parse_assessment(_proposal(), allowed_support_ids=frozenset({"f1"}))
    assert result.quality_status == "partial"
    assert AnalysisAssessment.from_dict(result.to_dict()) == result


@pytest.mark.parametrize("change", [
    {"support_ids": ["other"]},
    {"support_ids": ["f1", "f1"]},
    {"main_judgment": ""},
    {"main_judgment": "x" * 801},
    {"confidence": "certain"},
    {"confidence": {"unexpected": 1}},
    {"alternatives": ["x"] * 4},
    {"alternatives": [{"prompt": "secret"}]},
    {"unexpected": "value"},
    {"version": True},
    {"quality_issues": [{"prompt": "secret"}]},
])
def test_assessment_rejects_untrusted_or_invalid_proposals(change):
    with pytest.raises(ValueError):
        parse_assessment({**_proposal(), **change}, allowed_support_ids=frozenset({"f1"}))


def test_model_cannot_claim_that_its_own_judgment_passed_review():
    proposal = {**_proposal(), "quality_status": "passed", "generation_mode": "repaired", "quality_issues": []}
    result = parse_assessment(proposal, allowed_support_ids=frozenset({"f1"}))
    assert result.quality_status == "partial"
    assert result.generation_mode == "model"
