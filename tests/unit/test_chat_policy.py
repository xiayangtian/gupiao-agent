from webapp.chat_models import Scope
from webapp import chat_policy
from webapp.chat_policy import IntentRouter, ToolAvailability, ToolPolicyResolver


class _FakeSearch:
    """让 `_build_chat_tool_defs` 把真实网页搜索工具加进定义（不联网）。"""

    available = True

    def __init__(self, *args, **kwargs):
        pass


def _scope():
    return Scope.company_only("601288", "农业银行", ["601288:2026-06-30:semi_annual"])


def test_question_router_separates_financial_facts_and_trends():
    router_type = getattr(chat_policy, "QuestionRouter", None)
    assert router_type is not None, "QuestionRouter must be implemented before the planner can route chat"
    router = router_type()

    fact = router.classify("贵州茅台2025年营收是多少")
    trend = router.classify("贵州茅台近三年营收趋势")
    missing_period = router.classify("贵州茅台营收趋势")

    assert (fact.intent, fact.requires_company, fact.requires_time_window) == ("report_fact", True, False)
    assert (trend.intent, trend.requires_company, trend.requires_time_window) == ("financial_trend", True, True)
    assert (missing_period.intent, missing_period.requires_company, missing_period.requires_time_window) == ("financial_trend", True, True)


def test_question_router_separates_quotes_price_trends_recap_and_ambiguity():
    router_type = getattr(chat_policy, "QuestionRouter", None)
    assert router_type is not None, "QuestionRouter must be implemented before the planner can route chat"
    router = router_type()

    quote = router.classify("600519最新股价")
    trend = router.classify("600519股价近五交易日走势")
    recap = router.classify("A股上周复盘")
    ambiguous = router.classify("分析趋势")

    assert (quote.intent, quote.requires_company, quote.requires_time_window) == ("market_quote", True, False)
    assert (trend.intent, trend.requires_company, trend.requires_time_window) == ("market_trend", True, True)
    assert (recap.intent, recap.requires_company, recap.requires_time_window) == ("market_recap", False, True)
    assert ambiguous.intent == "clarification"


def test_question_router_preserves_price_quote_and_industry_comparison_routes():
    from webapp.chat_policy import QuestionRouter

    router = QuestionRouter()
    price = router.classify("农业银行今天价格与网页口径冲突如何解释？")
    industry = router.classify("农业银行与同业对比？")

    assert (price.intent, price.requires_company) == ("market_quote", True)
    assert (industry.intent, industry.requires_company) == ("report_fact", True)


def test_question_router_routes_broad_market_without_requesting_a_company():
    from webapp.chat_policy import QuestionRouter

    router = QuestionRouter()
    for question in ("分析今日股票行情", "今日大盘走势", "A股指数行情"):
        route = router.classify(question)
        assert route.intent == "market_recap", question
        assert route.requires_company is False, question


def test_question_router_defaults_unscoped_market_questions_to_a_share_recap():
    from webapp.chat_policy import QuestionRouter

    route = QuestionRouter().classify("帮我看看行情")

    assert (route.intent, route.requires_company, route.requires_time_window) == ("market_recap", False, True)


def test_question_router_defaults_recent_company_market_to_bounded_trend():
    from webapp.chat_policy import QuestionRouter

    route = QuestionRouter().classify("分析福耀玻璃近期行情")

    assert (route.intent, route.requires_company, route.requires_time_window) == ("market_trend", True, True)


def test_orphan_market_window_defaults_to_broad_a_share_market():
    from webapp.chat_policy import QuestionRouter

    route = QuestionRouter().classify("近五交易日")

    assert (route.intent, route.requires_company, route.requires_time_window) == ("market_recap", False, True)


def test_question_router_separates_stable_knowledge_from_current_web_questions():
    router_type = getattr(chat_policy, "QuestionRouter", None)
    assert router_type is not None, "QuestionRouter must be implemented before the planner can route chat"
    router = router_type()

    knowledge = router.classify("什么是市盈率")
    current = router.classify("当前政策有什么变化")

    assert knowledge.intent == "general_knowledge"
    assert current.intent == "general_web"


def test_report_fact_uses_local_pdf_and_disallows_external_tools():
    decision = IntentRouter().classify("农业银行半年报营收是多少？", _scope())
    policy = ToolPolicyResolver().resolve(decision, _scope(), ToolAvailability.available("web_search", "get_quote"))
    assert decision.intent == "report_fact"
    assert policy.allowed_tools == ()


def test_realtime_market_allows_only_available_tools_with_bounded_budget():
    decision = IntentRouter().classify("农业银行今天为什么下跌？", _scope())
    policy = ToolPolicyResolver().resolve(decision, _scope(), ToolAvailability.available("web_search", "get_quote"))
    assert decision.intent == "realtime_market"
    assert policy.max_calls <= 3
    assert "web_search" in policy.allowed_tools
    assert policy.max_rounds == 2


def test_invalid_model_intent_falls_back_to_local_report_fact():
    from webapp.chat_models import IntentDecision
    decision = IntentDecision.from_dict({"intent": "arbitrary"})
    assert decision.intent == "report_fact"
    assert decision.confidence == "low"


def test_event_signals_follow_realtime_priority_and_unavailable_tools_are_removed():
    decision = IntentRouter().classify("近期新闻有什么原因？", _scope())
    policy = ToolPolicyResolver(timeout_seconds=99).resolve(decision, _scope(), ToolAvailability())
    assert decision.intent == "realtime_market"
    assert policy.allowed_tools == ()
    assert policy.timeout_seconds == 30


def _real_chat_tool_names(monkeypatch):
    """真实 provider 工具名：复用生产定义来源，避免白名单与实际工具名分叉。"""
    import webapp.server as server

    monkeypatch.setattr(server, "TavilyWebSearch", _FakeSearch)
    monkeypatch.setattr(server, "_mcp_tool_defs", lambda: [
        {"type": "function", "function": {"name": "get_realtime_quote", "parameters": {}}},
        {"type": "function", "function": {"name": "get_realtime_data", "parameters": {}}},
        {"type": "function", "function": {"name": "get_financial_metrics", "parameters": {}}},
        {"type": "function", "function": {"name": "get_balance_sheet", "parameters": {}}},
    ])
    cfg = type("C", (), {"mcp_tools": True, "web_search": True, "web_search_timeout": 15})()
    defs = server._build_chat_tool_defs(cfg) or []
    return [item["function"]["name"] for item in defs]


def test_realtime_and_event_policies_grant_real_provider_quote_tools(monkeypatch):
    """允许集必须来自真实工具名：实时/事件意图能拿到行情工具家族 + 网页搜索。"""
    names = _real_chat_tool_names(monkeypatch)
    assert "get_realtime_quote" in names and "get_realtime_data" in names
    availability = ToolAvailability.available(*names)

    for question, intent in (("农业银行今天涨跌如何？", "realtime_market"), ("农业银行异动原因？", "event_attribution")):
        decision = IntentRouter().classify(question, _scope())
        policy = ToolPolicyResolver().resolve(decision, _scope(), availability)
        assert decision.intent == intent
        assert set(policy.allowed_tools) == {"get_realtime_quote", "get_realtime_data", "web_search"}
        assert set(policy.allowed_tools) <= set(names)
        assert policy.source_policy.market_data is True
        assert policy.source_policy.web is True
        assert policy.max_calls == 3 and policy.max_rounds == 2


def test_policy_never_grants_tools_outside_the_allow_list(monkeypatch):
    """未列入的财务/报表工具即使可用也不得进入允许集。"""
    names = _real_chat_tool_names(monkeypatch)
    availability = ToolAvailability.available(*names)
    decision = IntentRouter().classify("农业银行今天涨跌如何？", _scope())

    policy = ToolPolicyResolver().resolve(decision, _scope(), availability)

    assert "get_financial_metrics" not in policy.allowed_tools
    assert "get_balance_sheet" not in policy.allowed_tools
    assert "request_missing_reports" not in policy.allowed_tools


def test_quote_family_follows_the_provider_names_not_one_literal(monkeypatch):
    """行情工具家族由 provider 名单决定，新增/改名行情工具后策略不失效。"""
    availability = ToolAvailability.available("get_realtime_quote_v2", "web_search")
    decision = IntentRouter().classify("农业银行今天涨跌如何？", _scope())

    policy = ToolPolicyResolver().resolve(decision, _scope(), availability)

    assert set(policy.allowed_tools) == {"get_realtime_quote_v2", "web_search"}


def test_realtime_market_policy_does_not_offer_financial_pdf_fallback():
    decision = IntentRouter().classify("福耀玻璃近期股价走势", _scope())
    policy = ToolPolicyResolver().resolve(decision, _scope(), ToolAvailability.available())

    assert policy.source_policy.local_pdf is False
    assert "本地披露为准" not in policy.fallback_message
    assert "行情" in policy.fallback_message


def test_realtime_policy_without_provider_quote_tools_falls_back_to_local_only():
    """只有网页搜索可用时，行情来源不得被标记为可用。"""
    decision = IntentRouter().classify("农业银行今天涨跌如何？", _scope())
    policy = ToolPolicyResolver().resolve(decision, _scope(), ToolAvailability.available("web_search"))

    assert policy.allowed_tools == ("web_search",)
    assert policy.source_policy.market_data is False
    assert policy.source_policy.web is True
    assert policy.fallback_message


def test_only_standalone_stable_definition_is_eligible_for_unretrieved_knowledge():
    from webapp.chat_policy import QuestionRouter

    assert QuestionRouter.is_knowledge_question("什么是市盈率？")
    assert QuestionRouter.is_knowledge_question("如何理解现金流")
    assert not QuestionRouter.is_knowledge_question("什么是农业银行的市盈率？")
    assert not QuestionRouter.is_knowledge_question("600519今天的市盈率是多少")
    assert not QuestionRouter.is_knowledge_question("当前政策是什么？")
    assert QuestionRouter().classify("什么是农业银行的市盈率？").intent == "clarification"


def test_analytical_company_trend_and_research_allow_search_but_fact_lookup_does_not():
    from webapp.chat_models import IntentDecision

    resolver = ToolPolicyResolver()
    available = ToolAvailability.available("web_search", "get_financial_metrics", "get_quote")

    trend = resolver.resolve(IntentDecision("company_trend", "high", True), _scope(), available)
    research = resolver.resolve(IntentDecision("research_task", "high", True), _scope(), available)
    direct = resolver.resolve(IntentDecision("report_fact", "high", True), _scope(), available)

    assert trend.allowed_tools == ("web_search",)
    assert research.allowed_tools == ("web_search",)
    assert direct.allowed_tools == ()
    assert trend.source_policy.web is True and research.source_policy.web is True
    assert trend.max_calls <= 3 and research.max_calls <= 3
