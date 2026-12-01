from datetime import datetime
from zoneinfo import ZoneInfo
import pytest

from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_request_resolution import Clarification, ResolvedRequest, resolve_chat_request
from webapp.chat_scope import ScopeRequest

NOW = datetime(2026, 10, 9, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))


def _analysis(category, subject_kind="none", subject_name="", task_kind="none", time_expression="",
              *, stock_code="", needs_clarification=False, clarification_question=""):
    return ChatIntentAnalysis(
        category=category, subject_kind=subject_kind, subject_name=subject_name,
        stock_code=stock_code, task_kind=task_kind, time_expression=time_expression,
        needs_clarification=needs_clarification, clarification_question=clarification_question,
    )


def test_non_equity_subject_without_model_name_never_defaults_to_a_share():
    for subject, kind in (("基金", "other"), ("债券", "other"), ("外汇", "other"),
                          ("加密货币", "other"), ("比特币", "commodity"),
                          ("半导体", "industry")):
        question = f"分析{subject}近五交易日走势"
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", kind, "", "trend"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "general_web", subject
        assert result.allowed_source_kinds == frozenset({"web_search"}), subject
        assert "A股" not in result.effective_question, subject
        assert subject in result.effective_question


def test_explicit_subject_with_missing_model_identity_requires_clarification():
    for subject in ("基金", "债券", "外汇", "半导体", "600001"):
        result = resolve_chat_request(
            f"分析{subject}近五交易日走势", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "none", "", "trend"),
        )
        assert isinstance(result, Clarification), subject
        assert result.missing_field == "subject", subject
        assert "A股大盘" not in result.question, subject


def test_explicit_financial_period_wins_over_conflicting_model_time():
    cases = (
        ("2025年", "2024年第三季度", "2025年"),
        ("2025-01-01至2025-06-30", "2025年", "2025-01-01至2025-06-30"),
        ("2025-1-1到2025-6-30", "2025年", "2025-01-01至2025-06-30"),
        ("2025年第三季度", "近三年", "2025年第3季度"),
        ("2025年半年报", "2025年", "2025-01-01至2025-06-30"),
        ("2025年中报", "2025年", "2025-01-01至2025-06-30"),
        ("2025年半年度报告", "2025年", "2025-01-01至2025-06-30"),
        ("2025年上半年", "2025年", "2025-01-01至2025-06-30"),
        ("2025年半年度", "2025年", "2025-01-01至2025-06-30"),
        ("2025年下半年", "2025年", "2025-07-01至2025-12-31"),
        ("近三年", "2020年至2022年", "近三年"),
    )
    for user_time, model_time, expected in cases:
        result = resolve_chat_request(
            f"分析600001的{user_time}营业收入", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("financial_report", "equity", "合成公司", "report_trend",
                               model_time, stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.financial_period == expected
        assert result.market_window is None
        assert result.allowed_source_kinds == frozenset({"retrieve"})


def test_financial_period_model_hint_remains_compatible_without_explicit_period():
    result = resolve_chat_request(
        "分析600001营业收入变化", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("financial_report", "equity", "合成公司", "report_trend",
                           "近三年", stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.financial_period == "近三年"


def test_equity_price_performance_cannot_be_downgraded_to_snapshot():
    for wording in ("累计涨跌", "股价表现", "区间涨跌", "股价变化"):
        result = resolve_chat_request(
            f"600001近五交易日的{wording}如何？", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                               "今日", stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend", wording
        assert result.allowed_source_kinds == frozenset({"market_kline"})
        assert result.market_window.trading_days == 5
        assert result.window_origin == "explicit"


def test_explicit_daily_price_series_cannot_be_downgraded_to_snapshot():
    for wording in ("每日收盘价", "逐日收盘价", "历史收盘价", "每日股价", "历史股价", "逐日的股价"):
        result = resolve_chat_request(
            f"查询600001近五交易日的{wording}", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                               "今日", stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend", wording
        assert result.allowed_source_kinds == frozenset({"market_kline"})
        assert result.market_window.trading_days == 5
        assert result.window_origin == "explicit"


def test_latest_closing_price_remains_snapshot():
    result = resolve_chat_request(
        "查询600001最新收盘价", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                           stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.allowed_source_kinds == frozenset({"market_quote"})


def test_simple_equity_snapshot_remains_quote():
    result = resolve_chat_request(
        "600001最新股价是多少？", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                           stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.allowed_source_kinds == frozenset({"market_quote"})


def test_explicit_market_window_wins_over_conflicting_model_time():
    from webapp.chat_time import resolve_market_window

    cases = (
        ("近20交易日", "今日"),
        ("今日", "2026-09-01至2026-09-10"),
        ("近五交易日", "近半年"),
    )
    for user_time, model_time in cases:
        question = f"分析600001的股价走势，{user_time}"
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "trend",
                               model_time, stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.market_window == resolve_market_window(question, NOW)
        assert result.window_origin == "explicit"
        assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_unparseable_explicit_equity_window_never_defaults_or_uses_model_time():
    for user_time in ("未来", "未来三个月", "未来20交易日", "未来半年", "2026-02-30", "2026-10-09至2026-10-01",
                      "最近0交易日", "最近零天", "最近0个月"):
        question = f"分析600001的股价走势，{user_time}"
        for model_time in ("", question, user_time, "今日"):
            result = resolve_chat_request(
                question, ScopeRequest.auto(), None, NOW,
                analysis=_analysis("market_analysis", "equity", "合成公司", "trend",
                                   model_time, stock_code="600001"),
            )
            assert isinstance(result, Clarification), (user_time, model_time)
            assert result.missing_field == "window"
            assert result.market_window is None


def test_unspecified_equity_window_ignores_model_time_suggestions():
    for model_time in ("", "今日", "近五交易日", "未来"):
        result = resolve_chat_request(
            "分析600001的股价走势", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "trend",
                               model_time, stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.market_window.trading_days == 20
        assert result.window_origin == "default"
        assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_explicit_equity_analysis_is_not_downgraded_to_model_quote():
    for question in ("分析600001的行情", "看看600001的股价走势", "分析600001的价格"):
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                               "今日", stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend"
        assert result.market_window.trading_days == 20
        assert result.window_origin == "default"
        assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_daily_equity_price_requests_are_not_downgraded_to_snapshots():
    from webapp.chat_time import resolve_market_window

    for wording in ("每天的股价", "逐日价格", "每日的价格"):
        question = f"查询600001近五交易日{wording}"
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                               "今日", stock_code="600001"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend", wording
        assert result.market_window == resolve_market_window(question, NOW)
        assert result.window_origin == "explicit"
        assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_explicit_equity_price_analysis_preserves_user_window():
    from webapp.chat_time import resolve_market_window

    question = "分析600001近五交易日的价格"
    result = resolve_chat_request(
        question, ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                           "今日", stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window == resolve_market_window(question, NOW)
    assert result.window_origin == "explicit"
    assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_explicit_equity_price_quote_stays_minimal():
    result = resolve_chat_request(
        "600001最新价格是多少", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                           stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.allowed_source_kinds == frozenset({"market_quote"})


def test_explicit_equity_quote_stays_minimal():
    result = resolve_chat_request(
        "600001现价多少", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "quote",
                           stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.allowed_source_kinds == frozenset({"market_quote"})


def test_model_time_cannot_bypass_over_limit_user_market_window():
    result = resolve_chat_request(
        "分析600001近801交易日股价走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "trend", "今日",
                           stock_code="600001"),
    )
    assert isinstance(result, Clarification)
    assert result.missing_field == "window"
    assert "安全查询上限" in result.message


def test_versioned_event_task_preserves_web_only_route():
    from webapp.chat_intent import parse_chat_intent_analysis

    for subject_kind, subject_name, code, question in (
        ("equity", "合成公司", "600001", "600001有哪些重要事件需要核实？"),
        ("broad_market", "A股", "", "A股有哪些重要事件需要核实？"),
        ("none", "", "", "有哪些市场事件需要核实？"),
    ):
        analysis = parse_chat_intent_analysis({
            "version": 1, "category": "market_analysis",
            "subject_kind": subject_kind, "subject_name": subject_name,
            "stock_code": code, "task_kinds": ["event"],
            "time_expression": "", "needs_clarification": False,
            "clarification_question": "",
        })
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW, analysis=analysis,
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "general_web"
        assert result.allowed_source_kinds == frozenset({"web_search"})
        assert result.context_only_followup is False


def test_broad_market_attribution_preserves_web_evidence_route():
    cases = (
        ("今天A股指数显著上涨的原因是什么？", "broad_market", "A股"),
        ("大盘为什么上涨？", "broad_market", "A股"),
        ("今天为何上涨？", "none", ""),
    )
    for question, subject_kind, subject_name in cases:
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", subject_kind, subject_name, "attribution", "今日"),
        )

        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "general_web", question
        assert result.route.requires_company is False
        assert result.allowed_source_kinds == frozenset({"web_search"})
        assert result.market_window.label == "今日"
        assert result.context_only_followup is False
    assert "默认范围：A股大盘" in result.effective_question


def test_model_analysis_overrides_case_sensitive_keyword_route_for_a_share():
    result = resolve_chat_request(
        "分析今日a股行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "broad_market", "A股", "recap", "今日"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.route.requires_company is False


def test_low_confidence_implicit_today_market_attribution_defaults_to_market_sources():
    cases = (
        _analysis("financial_knowledge", "none", "", "explain"),
        _analysis("financial_knowledge", "other", "", "explain"),
        _analysis("market_analysis", "none", "", "attribution", "今日"),
        _analysis("market_analysis", "broad_market", "A股", "attribution", "今日"),
    )
    for analysis in cases:
        result = resolve_chat_request(
            "为什么今天跌得这么狠？", ScopeRequest.auto(), None, NOW, analysis=analysis,
        )

        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_recap"
        assert result.market_window.label == "今日"
        assert result.allowed_source_kinds == frozenset({"market_indices", "market_overview", "web_search"})


def test_implicit_market_attribution_does_not_expand_equity_or_non_a_share_subjects():
    equity = resolve_chat_request(
        "为什么600001今天跌得这么狠？", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("financial_knowledge", "equity", "合成公司", "explain", stock_code="600001"),
    )
    commodity = resolve_chat_request(
        "为什么黄金今天跌得这么狠？", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("financial_knowledge", "commodity", "黄金", "explain"),
    )

    assert isinstance(equity, ResolvedRequest)
    assert equity.route.intent == "general_knowledge"
    assert isinstance(commodity, ResolvedRequest)
    assert commodity.route.intent == "general_knowledge"


def test_generic_market_request_defaults_to_a_share_and_today():
    result = resolve_chat_request(
        "分析行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "none", "", "recap"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "今日"
    assert result.window_origin == "default"
    assert "默认范围：A股大盘" in result.effective_question
    assert "默认时间：今日" in result.effective_question


def test_market_intent_without_subject_defaults_to_broad_a_share():
    result = resolve_chat_request(
        "今天表现如何", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "none", "", "trend", "今日"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "今日"
    assert "默认范围：A股大盘" in result.effective_question

    single_stock = resolve_chat_request(
        "个股今日走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "none", "", "trend", "今日"),
    )
    assert isinstance(single_stock, ResolvedRequest)
    assert single_stock.route.intent == "market_recap"
    assert single_stock.route.requires_company is False
    assert "默认范围：A股大盘" in single_stock.effective_question


def test_explicit_market_subject_and_time_are_preserved_while_missing_time_defaults():
    equity = resolve_chat_request(
        "分析福耀玻璃股价表现", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "福耀玻璃", "trend"),
    )
    broad_explicit_window = resolve_chat_request(
        "分析大盘近五交易日走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "broad_market", "A股", "recap", "近五交易日"),
    )

    assert isinstance(equity, ResolvedRequest)
    assert equity.route.intent == "market_trend"
    assert equity.market_window.trading_days == 20
    assert "默认时间：近20交易日" in equity.effective_question
    assert isinstance(broad_explicit_window, ResolvedRequest)
    assert broad_explicit_window.market_window.trading_days == 5
    assert broad_explicit_window.window_origin == "explicit"
    assert "默认时间：今日" not in broad_explicit_window.effective_question


def test_synthetic_equity_trend_default_freezes_twenty_trading_days():
    result = resolve_chat_request(
        "分析合成甲公司走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成甲公司", "trend"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window.trading_days == 20
    assert result.market_window.label == "近20交易日"
    assert result.window_origin == "default"
    assert "默认时间：近20交易日" in result.effective_question
    assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_synthetic_equity_explicit_windows_and_quote_do_not_inherit_trend_default():
    for text, task, time, expected_days in (
        ("合成甲公司今日走势", "trend", "今日", None),
        ("合成甲公司近5交易日走势", "trend", "近5交易日", 5),
        ("合成甲公司现价多少", "quote", "", None),
    ):
        result = resolve_chat_request(
            text, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "equity", "合成甲公司", task, time),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.market_window.trading_days == expected_days
        assert "近20交易日" not in result.effective_question
        assert result.route.intent == ("market_quote" if task == "quote" else "market_trend")


def test_report_quarter_does_not_suppress_default_equity_trend_window():
    result = resolve_chat_request(
        "分析600001股价走势及第三季度报告披露日期", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "合成公司", "trend", stock_code="600001"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window.trading_days == 20
    assert result.window_origin == "default"
    assert result.allowed_source_kinds == frozenset({"market_kline"})


def test_unparseable_market_time_still_requires_clarification():
    result = resolve_chat_request(
        "分析长江电力未来行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "长江电力", "trend", "未来"),
    )

    assert isinstance(result, Clarification)
    assert result.missing_field == "window"


def test_market_request_with_model_assigned_broad_scope_defaults_explicitly():
    result = resolve_chat_request(
        "分析行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "broad_market", "A股", "recap", "",
                           needs_clarification=True, clarification_question="请补充时间范围。"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "今日"
    assert "默认范围：A股大盘" in result.effective_question


def test_financial_trend_is_not_given_market_defaults():
    result = resolve_chat_request(
        "农业银行营收趋势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("financial_report", "equity", "农业银行", "report_trend"),
    )

    assert isinstance(result, Clarification)
    assert result.intent == "financial_trend"
    assert result.missing_field == "window"


def test_orphan_seven_days_defaults_to_a_share_market_recap():
    result = resolve_chat_request(
        "7天", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="请补充分析对象。"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "近7自然日"
    assert result.market_window.start_date.isoformat() == "2026-10-03"
    assert result.market_window.end_date.isoformat() == "2026-10-09"
    assert result.window_origin == "explicit"
    assert "默认范围：A股大盘" in result.effective_question


def test_short_cause_followup_preserves_prior_market_and_window():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="分析A股今日行情", answer="指数分化", run_id="r-market", status="partial",
        source_mode="market_recap", steps=("market_indices",), companies=(), facts=(), tools=(),
        market_window={"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                       "end_date": "2026-10-09", "trading_days": None, "timezone": "Asia/Shanghai"},
    )
    result = resolve_chat_request(
        "分析下原因", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True, clarification_question="请说明对象。"),
        previous_context=previous,
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.start_date.isoformat() == "2026-10-09"
    assert result.window_origin == "inherited"
    assert "A股" in result.effective_question
    classified = resolve_chat_request(
        "为什么涨这么多，是什么原因", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "none", "", "attribution"),
        previous_context=previous,
    )
    assert isinstance(classified, ResolvedRequest)
    assert classified.route.intent == "market_recap"
    assert classified.window_origin == "inherited"


def test_completed_broad_market_context_allows_short_horizon_correction():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="分析A股今日行情", answer="A股今日复盘。", run_id="r-market",
        status="completed", source_mode="market_recap", steps=("market_indices",),
        companies=(), facts=(), tools=(),
    )
    result = resolve_chat_request(
        "7天", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="请补充分析对象。"),
        previous_context=previous,
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "近7自然日"
    assert "A股" in result.effective_question


def test_short_market_followup_retains_resolved_company_and_original_intent():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="海尔智家", answer="海尔智家今日行情。", run_id="r-haier",
        status="completed", source_mode="external_market", steps=("market_quote",),
        companies=({"code": "600690", "name": "海尔智家"},), facts=(), tools=(),
        market_window={"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                       "end_date": "2026-10-09", "trading_days": None,
                       "timezone": "Asia/Shanghai"},
    )
    result = resolve_chat_request(
        "今日行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="请说明具体分析对象。"),
        previous_context=previous,
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.market_window.label == "今日"
    assert "海尔智家 (600690)" in result.effective_question
    assert result.consumed_pending_version is None


def test_natural_equity_trend_followup_inherits_prior_company_and_window():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="海尔智家近期怎么样", answer="海尔智家近20个交易日行情。", run_id="r-haier",
        status="partial", source_mode="external_market", steps=("market_kline",),
        companies=({"code": "600690", "name": "海尔智家"},), facts=(), tools=(),
        market_window={"kind": "rolling_trading_days", "label": "近20交易日",
                       "start_date": None, "end_date": "2026-10-27", "trading_days": 20,
                       "timezone": "Asia/Shanghai"},
    )
    for analysis in (
        _analysis("unclear", "none", "", "none", needs_clarification=True,
                  clarification_question="请说明分析对象。"),
        _analysis("market_analysis", "none", "", "attribution"),
    ):
        result = resolve_chat_request(
            "分析一下后面的走势会如何，目前算在低点吗", ScopeRequest.auto(), None, NOW,
            analysis=analysis, previous_context=previous,
        )

        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend"
        assert result.route.requires_company is True
        assert result.market_window.label == "近20交易日"
        assert result.window_origin == "inherited"
        assert "海尔智家 (600690)" in result.effective_question

    other_company = resolve_chat_request(
        "分析600001后续走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "新公司", "trend", "近20交易日",
                           stock_code="600001"),
        previous_context=previous,
    )
    assert isinstance(other_company, ResolvedRequest)
    assert "海尔智家" not in other_company.effective_question
    assert "600001" in other_company.effective_question


def test_quote_followup_horizon_requires_trend_sources():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="600001最新报价", answer="合成报价。", run_id="r-quote-horizon",
        status="completed", source_mode="external_market", steps=("market_quote",),
        companies=({"code": "600001", "name": "合成公司"},), facts=(), tools=(),
    )
    for question in ("7天", "近20交易日", "短期"):
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("unclear", needs_clarification=True,
                               clarification_question="请补充分析对象。"),
            previous_context=previous,
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "market_trend"
        assert result.market_window is not None
        assert result.allowed_source_kinds == frozenset({"market_kline"})
        assert "合成公司 (600001)" in result.effective_question


def test_followup_window_keeps_a_previous_overseas_market():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="港股", answer="港股行情来源有限。", run_id="r-hk",
        status="partial", source_mode="general_web", steps=("web_search",),
        companies=(), facts=(), tools=(),
        market_window={"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                       "end_date": "2026-10-09", "trading_days": None,
                       "timezone": "Asia/Shanghai"},
    )
    result = resolve_chat_request(
        "7天", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="请说明分析对象。"),
        previous_context=previous,
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_web"
    assert result.market_window.label == "近7自然日"
    assert "港股" in result.effective_question
    assert "A股" not in result.effective_question
    assert result.allowed_source_kinds == frozenset({"web_search"})


def test_explicit_market_change_inherits_previous_window_not_previous_market():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="分析近期行情", answer="A股近7自然日复盘。", run_id="r-market",
        status="completed", source_mode="market_recap", steps=("market_indices",),
        companies=(), facts=(), tools=(),
        market_window={"kind": "explicit", "label": "近7自然日", "start_date": "2026-10-03",
                       "end_date": "2026-10-09", "trading_days": None,
                       "timezone": "Asia/Shanghai"},
    )
    result = resolve_chat_request(
        "港股", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "overseas_market", "港股", "recap"),
        previous_context=previous,
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_web"
    assert result.market_window.label == "近7自然日"
    assert "港股" in result.effective_question
    assert "A股" not in result.effective_question


def test_explicit_overseas_market_defaults_only_the_missing_window():
    result = resolve_chat_request(
        "港股行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "overseas_market", "港股", "recap"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_web"
    assert result.market_window.label == "今日"
    assert "港股" in result.effective_question
    assert "A股" not in result.effective_question


def test_orphan_overseas_market_defaults_to_today_without_rewriting_market():
    result = resolve_chat_request(
        "港股", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="请说明分析哪方面。"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_web"
    assert result.market_window.label == "今日"
    assert "港股" in result.effective_question
    assert "A股" not in result.effective_question
    assert result.allowed_source_kinds == frozenset({"web_search"})


def test_pending_subject_reply_overrides_unclear_intent_without_losing_original_slots():
    pending = {
        "version": "pending-haier", "created_at": NOW.isoformat(),
        "missing_field": "subject", "intent": "market_quote", "company_code": None,
        "market_window": {"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                          "end_date": "2026-10-09", "trading_days": None,
                          "timezone": "Asia/Shanghai"},
        "financial_period": None, "question": "再分析下海尔的今日行情",
    }
    result = resolve_chat_request(
        "海尔智家", ScopeRequest.auto(), pending, NOW,
        analysis=_analysis("unclear", needs_clarification=True,
                           clarification_question="您想了解海尔智家的哪方面内容？"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_quote"
    assert result.market_window.label == "今日"
    assert result.consumed_pending_version == "pending-haier"
    assert "再分析下海尔的今日行情" in result.effective_question
    assert "海尔智家" in result.effective_question


@pytest.mark.parametrize("analysis", [
    _analysis("market_analysis", "broad_market", "大盘", "recap"),
    _analysis("unclear", needs_clarification=True, clarification_question="请说明具体请求。"),
])
def test_broad_market_subject_reply_retains_pending_today_and_uses_recap(analysis):
    pending = {
        "version": "pending-market", "created_at": NOW.isoformat(),
        "missing_field": "subject", "intent": "market_trend", "company_code": None,
        "market_window": {"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                          "end_date": "2026-10-09", "trading_days": None,
                          "timezone": "Asia/Shanghai"},
        "financial_period": None, "question": "分析下今日行情",
    }
    result = resolve_chat_request("大盘", ScopeRequest.auto(), pending, NOW, analysis=analysis)
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.label == "今日"
    assert result.consumed_pending_version == "pending-market"
    assert "分析下今日行情" in result.effective_question


def test_market_assets_without_stock_identity_are_not_blocked_by_company_scope():
    for kind, name in (("commodity", "黄金"), ("overseas_market", "美股"), ("industry", "半导体")):
        result = resolve_chat_request(
            f"分析{name}走势", ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", kind, name, "trend", "近期"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.requires_company is False
        assert result.route.intent == "general_web"


def test_model_can_classify_a_phrase_differently_without_resolver_reclassification():
    result = resolve_chat_request(
        "分析今日A股行情", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("financial_knowledge", task_kind="explain"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_knowledge"
    assert result.allowed_source_kinds == frozenset()


def test_broad_market_request_does_not_require_a_company():
    result = resolve_chat_request("分析今日股票行情", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("market_analysis", "broad_market", "A股", "recap", "今日"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.route.requires_company is False
    assert result.market_window.label == "今日"
    assert result.allowed_source_kinds == frozenset({"market_indices", "market_overview", "web_search"})

    recent = resolve_chat_request("分析A股近5个交易日整体表现", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("market_analysis", "broad_market", "A股", "recap", "近5个交易日"))
    assert isinstance(recent, ResolvedRequest)
    assert recent.route.intent == "market_recap"
    assert recent.route.requires_company is False
    assert recent.market_window.trading_days == 5


def test_company_market_request_without_period_defaults_to_twenty_trading_days():
    result = resolve_chat_request(
        "分析福耀玻璃股价走势", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "equity", "福耀玻璃", "trend"),
    )

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window.trading_days == 20
    assert result.window_origin == "default"
    assert result.effective_question.endswith("默认时间：近20交易日）")


def test_company_recent_market_request_defaults_to_five_trading_days():
    result = resolve_chat_request("分析福耀玻璃近期行情", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("market_analysis", "equity", "福耀玻璃", "trend", "近期"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window.trading_days == 5
    assert result.window_origin == "fuzzy_default"
    assert "market_kline" in result.allowed_source_kinds
    assert "retrieve" not in result.allowed_source_kinds


def test_ambiguous_request_exposes_clickable_kind_options():
    result = resolve_chat_request(
        "分析这个", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("unclear", needs_clarification=True, clarification_question="请补充说明。"),
    )

    assert isinstance(result, Clarification)
    assert result.options == ("财报经营指标", "证券价格走势")


def test_orphan_market_horizon_defaults_to_a_share_recap_without_clarification():
    result = resolve_chat_request("近五交易日", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("market_analysis", "none", "", "trend", "近五交易日",
                                                     needs_clarification=True,
                                                     clarification_question="请说明分析对象。"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.market_window.trading_days == 5
    assert "A股" in result.effective_question


def test_window_reply_consumes_only_a_matching_pending_market_slot():
    pending = {
        "version": "pending-v1", "created_at": NOW.isoformat(),
        "missing_field": "window", "intent": "market_trend", "company_code": "600660",
        "market_window": None, "financial_period": None,
        "question": "福耀玻璃股价走势",
    }
    result = resolve_chat_request("近五交易日", ScopeRequest.auto(), pending, NOW,
                                  analysis=_analysis("market_analysis", "none", "", "trend", "近五交易日"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_trend"
    assert result.market_window.trading_days == 5
    assert "福耀玻璃股价走势" in result.effective_question
    assert "近五交易日" in result.effective_question
    assert result.consumed_pending_version == "pending-v1"


def test_financial_window_reply_restores_pending_period_without_market_sources():
    pending = {
        "version": "pending-financial-v1", "created_at": NOW.isoformat(),
        "missing_field": "window", "intent": "financial_trend", "company_code": "600001",
        "market_window": None, "financial_period": None,
        "question": "分析600001营业收入变化",
    }
    for reply, expected in (("近三年", "近三年"), ("2025年第三季度", "2025年第3季度")):
        result = resolve_chat_request(
            reply, ScopeRequest.auto(), pending, NOW,
            analysis=_analysis("unclear", needs_clarification=True,
                               clarification_question="请说明分析对象。"),
        )
        assert isinstance(result, ResolvedRequest)
        assert result.route.intent == "financial_trend"
        assert result.financial_period == expected
        assert result.market_window is None
        assert result.allowed_source_kinds == frozenset({"retrieve"})
        assert result.consumed_pending_version == "pending-financial-v1"
        assert result.effective_question == f"分析600001营业收入变化 {reply}"


def test_financial_subject_reply_preserves_frozen_fiscal_period():
    pending = {
        "version": "pending-financial-v2", "created_at": NOW.isoformat(),
        "missing_field": "subject", "intent": "financial_trend", "company_code": None,
        "market_window": None, "financial_period": "近三年",
        "question": "近三年营业收入变化",
    }
    result = resolve_chat_request(
        "600001", ScopeRequest.auto(), pending, NOW,
        analysis=_analysis("financial_report", "equity", "合成公司", "report_trend",
                           "2025年", stock_code="600001"),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.financial_period == "近三年"
    assert result.market_window is None
    assert result.allowed_source_kinds == frozenset({"retrieve"})


def test_subject_reply_keeps_the_frozen_market_window():
    pending = {
        "version": "pending-v2", "created_at": NOW.isoformat(),
        "missing_field": "subject", "intent": "market_trend", "company_code": None,
        "market_window": {"kind": "rolling_trading_days", "label": "近五交易日",
                          "start_date": None, "end_date": "2026-10-09", "trading_days": 5,
                          "timezone": "Asia/Shanghai"},
        "financial_period": None, "question": "分析近五交易日股价走势",
    }
    result = resolve_chat_request("福耀玻璃", ScopeRequest.auto(), pending, NOW,
                                  analysis=_analysis("market_analysis", "equity", "福耀玻璃", "trend"))

    assert isinstance(result, ResolvedRequest)
    assert result.market_window.trading_days == 5
    assert result.window_origin == "clarification"
    assert result.effective_question == "分析近五交易日股价走势 福耀玻璃"


def test_new_broad_market_topic_does_not_inherit_pending_company():
    pending = {
        "version": "pending-v3", "created_at": NOW.isoformat(),
        "missing_field": "window", "intent": "market_trend", "company_code": "600660",
        "market_window": None, "financial_period": None,
        "question": "福耀玻璃股价走势",
    }
    result = resolve_chat_request("分析今日大盘", ScopeRequest.auto(), pending, NOW,
                                  analysis=_analysis("market_analysis", "broad_market", "大盘", "recap", "今日"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "market_recap"
    assert result.effective_question == "分析今日大盘"
    assert result.consumed_pending_version is None


def test_financial_trend_keeps_fiscal_period_contract():
    result = resolve_chat_request("农业银行近三年营收趋势", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("financial_report", "equity", "农业银行", "report_trend", "近三年"))

    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "financial_trend"
    assert result.financial_period == "近三年"
    assert result.market_window is None
    assert result.allowed_source_kinds == frozenset({"retrieve"})


def test_contextual_display_followup_is_answer_only_but_market_causation_is_not():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="分析长江电力近五日走势", answer="长江电力行情。", run_id="r1",
        status="completed", source_mode="external_market", steps=("market_kline",),
        companies=({"code": "600900", "name": "长江电力"},), facts=(), tools=(),
    )
    display = resolve_chat_request("这个为什么没画图？", ScopeRequest.auto(), None, NOW,
                                  analysis=_analysis("financial_knowledge", task_kind="explain"),
                                  previous_context=previous)
    assert isinstance(display, ResolvedRequest)
    assert display.context_only_followup is True
    assert display.route.intent == "general_knowledge"
    assert display.allowed_source_kinds == frozenset()

    cause = resolve_chat_request("长江电力股价为什么涨了？", ScopeRequest.auto(), None, NOW,
                                 analysis=_analysis("market_analysis", "equity", "长江电力", "attribution"),
                                 previous_context=previous)
    assert isinstance(cause, ResolvedRequest)
    assert cause.context_only_followup is False


def test_chart_referenced_attribution_keeps_authorized_web_evidence():
    from webapp.chat_followups import PreviousTurnContext

    previous = PreviousTurnContext(
        question="分析今日A股指数走势", answer="合成行情背景。", run_id="synthetic-prior",
        status="completed", source_mode="market_recap", steps=("market_indices",),
        companies=(), facts=(), tools=(),
    )
    for question in (
        "刚才图表中的A股指数上涨由什么驱动？",
        "这次图表里的A股指数为何大涨？",
        "上面的指数曲线变化有什么原因？",
    ):
        result = resolve_chat_request(
            question, ScopeRequest.auto(), None, NOW,
            analysis=_analysis("market_analysis", "broad_market", "A股", "attribution", "今日"),
            previous_context=previous,
        )
        assert isinstance(result, ResolvedRequest)
        assert result.context_only_followup is False, question
        assert result.route.intent == "general_web", question
        assert result.allowed_source_kinds == frozenset({"web_search"})


def test_market_request_conflicting_with_whole_corpus_scope_clarifies():
    result = resolve_chat_request("分析福耀玻璃近期行情", ScopeRequest.whole_corpus(), None, NOW,
                                  analysis=_analysis("market_analysis", "equity", "福耀玻璃", "trend", "近期"))

    assert isinstance(result, Clarification)
    assert result.missing_field == "kind"
    assert "范围" in result.message

def test_inherited_market_evidence_question_keeps_sources():
    from webapp.chat_followups import PreviousTurnContext
    previous = PreviousTurnContext(
        question="分析今日A股行情", answer="成长弱于权重", run_id="prior", status="partial",
        source_mode="market_recap", steps=("market_indices",), companies=(), facts=(), tools=(),
        market_window={"kind": "explicit", "label": "今日", "start_date": "2026-10-09",
                       "end_date": "2026-10-09", "trading_days": None, "timezone": "Asia/Shanghai"},
    )
    result = resolve_chat_request(
        "A股大盘 刚才的判断有哪些数据支持 今日", ScopeRequest.auto(), None, NOW,
        analysis=_analysis("market_analysis", "broad_market", "", "recap"),
        previous_context=previous, inherited_broad_subject=True,
    )
    assert result.route.intent == "market_recap"
    assert not result.context_only_followup
    assert "market_indices" in result.allowed_source_kinds
