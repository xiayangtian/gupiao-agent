import pytest

from webapp.chat_answer_depth import answer_depth_instruction, resolve_answer_depth, search_is_explicitly_disabled


@pytest.mark.parametrize("question", [
    "农业银行2026年半年报营业收入是多少？",
    "什么是市盈率？",
    "经营现金流是多少？",
    "什么是盈利质量？",
    "现在离高点多远？",
])
def test_lookup_and_definition_requests_are_direct(question):
    assert resolve_answer_depth(question) == "direct"


@pytest.mark.parametrize("question", [
    "近三年营收趋势如何？",
    "最近的下跌还在延续吗？",
    "增长质量如何？",
    "现金少了是不是经营变差？",
    "市盈率降了就更便宜吗？",
    "降息会利好这家公司吗？",
    "这个反弹算见底了吗？",
    "那下一期主要看什么？",
    "分析农业银行利润下滑的原因。",
    "比较两家银行的盈利能力。",
    "为什么公司现金流和利润背离？",
    "如果利率上升，对净息差可能有什么影响？",
    "福耀玻璃的最新财报怎么样？",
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


def test_analytical_contract_requires_decisive_supported_judgment():
    instruction = answer_depth_instruction("analytical")
    assert "先给明确主判断" in instruction
    assert "风险提示不能替代判断" in instruction
    assert "按证据支持程度排序" in instruction
    assert "失效条件" in instruction
    assert "不能编造" in instruction


def test_explicit_local_only_requests_disable_proactive_web_search():
    assert search_is_explicitly_disabled("分析这份财报，不要联网搜索")
    assert search_is_explicitly_disabled("只基于我提供的材料分析")
    assert not search_is_explicitly_disabled("分析公司近期公告和新闻")


def test_analysis_depth_requests_optional_web_search_only_when_authorized():
    analytical = answer_depth_instruction("analytical", web_search_available=True)
    research = answer_depth_instruction("research", web_search_available=True)
    direct = answer_depth_instruction("direct", web_search_available=True)
    unavailable = answer_depth_instruction("analytical", web_search_available=False)

    assert "主动调用一次已授权的 WebSearch" in analytical
    assert "搜索失败时仍须基于已取得证据作答" in research
    assert "主动调用一次已授权的 WebSearch" not in direct
    assert "主动调用一次已授权的 WebSearch" not in unavailable


def test_unsupported_depth_is_rejected():
    with pytest.raises(ValueError):
        answer_depth_instruction("verbose")


def test_requested_tasks_are_advisory_and_do_not_require_unavailable_evidence():
    from webapp.chat_answer_depth import analysis_task_instruction

    instruction = analysis_task_instruction(("trend", "report_disclosure"))
    assert "走势" in instruction and "披露日期" in instruction
    assert "来源不足" in instruction and "不得编造" in instruction
    assert analysis_task_instruction(()) == ""
    assert "不可信" not in analysis_task_instruction(("不可信",))


def test_explicit_disclosure_date_subtask_can_trigger_authorized_search():
    from webapp.chat_answer_depth import should_proactively_search

    kwargs = dict(depth="direct", category="market_analysis", available=True,
                  requested_tasks=("quote", "report_disclosure"))
    assert should_proactively_search("股价多少，财报什么时候披露？", **kwargs)
    assert not should_proactively_search("股价多少？", **kwargs)
    assert not should_proactively_search("不要联网，财报什么时候披露？", **kwargs)
    assert not should_proactively_search("财报什么时候披露？", **{**kwargs, "available": False})
    assert not should_proactively_search("财报什么时候披露？", **kwargs, scope_mode="company_only")
