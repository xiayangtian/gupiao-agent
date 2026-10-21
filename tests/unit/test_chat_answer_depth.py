import pytest

from webapp.chat_answer_depth import answer_depth_instruction, resolve_answer_depth


@pytest.mark.parametrize("question", [
    "农业银行2026年半年报营业收入是多少？",
    "什么是市盈率？",
])
def test_lookup_and_definition_requests_are_direct(question):
    assert resolve_answer_depth(question) == "direct"


@pytest.mark.parametrize("question", [
    "近三年营收趋势如何？",
    "分析农业银行利润下滑的原因。",
    "比较两家银行的盈利能力。",
    "为什么公司现金流和利润背离？",
    "如果利率上升，对净息差可能有什么影响？",
])
def test_trend_comparison_analysis_causality_and_scenario_are_analytical(question):
    assert resolve_answer_depth(question) == "analytical"


def test_market_recap_task_kind_is_analytical():
    assert resolve_answer_depth("今日市场概况", task_kind="recap", category="market_analysis") == "analytical"


def test_explicit_research_is_research_depth():
    assert resolve_answer_depth("请研究农业银行的经营情况") == "research"
    assert resolve_answer_depth("分析营业收入趋势", task_kind="research") == "research"


def test_explicit_brief_request_wins_over_analytical_depth():
    assert resolve_answer_depth("简要分析近三年营收趋势") == "analytical"
    instruction = answer_depth_instruction("analytical", brief_requested=True)

    assert "简洁" in instruction
    assert "核心判断" not in instruction
    assert "证据" in instruction
    assert "限制" in instruction


def test_instruction_contracts_cover_depth_and_safety_without_private_reasoning():
    direct = answer_depth_instruction("direct")
    analytical = answer_depth_instruction("analytical")
    research = answer_depth_instruction("research")

    assert "简洁" in direct
    for section in ("核心判断", "关键数据", "支持证据", "反向信号", "限制"):
        assert section in analytical
    for section in ("研究范围", "子问题", "证据", "结论"):
        assert section in research
    for instruction in (direct, analytical, research):
        assert "verified_fact" in instruction
        assert "deterministic_calculation" in instruction
        assert "evidence_based_inference" in instruction
        assert "scenario_assumption" in instruction
        assert "unknown_or_unverified" in instruction
        assert "chain-of-thought" in instruction
        assert "unsupported" in instruction


def test_unsupported_depth_is_rejected():
    with pytest.raises(ValueError):
        answer_depth_instruction("verbose")
