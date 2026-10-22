import pytest

from webapp.chat_models import Scope
from webapp.execution_plan import ExecutionPlan, validate_execution_plan


def _market_plan():
    return ExecutionPlan.from_dict({
        "objective": "分析今日行情",
        "source_mode": "external_market",
        "steps": [
            {"id": "quote", "kind": "market_quote", "required": True},
            {"id": "news", "kind": "web_search", "required": False, "depends_on": ["quote"]},
            {"id": "answer", "kind": "answer", "depends_on": ["quote", "news"]},
        ],
        "acceptance": ["标注数据截至时间"],
    })


def test_validator_accepts_market_then_web_then_answer_without_retrieve():
    plan = _market_plan()
    valid, issues = validate_execution_plan(
        plan, Scope.whole_corpus(), {"market_quote", "web_search"}, 2,
    )
    assert valid == plan
    assert issues == ()


def test_plan_rejects_unknown_fields_and_unknown_step_kind():
    with pytest.raises(ValueError, match="unsupported execution step"):
        ExecutionPlan.from_dict({
            "objective": "x", "source_mode": "external_market",
            "steps": [{"id": "x", "kind": "unsafe"}],
            "acceptance": ["x"],
        })

    with pytest.raises(ValueError, match="unsupported execution plan fields"):
        ExecutionPlan.from_dict({
            "objective": "x", "source_mode": "local_evidence", "steps": [],
            "acceptance": ["x"], "reasoning": "must not persist",
        })


def test_plan_carries_bounded_search_query_without_granting_source_permission():
    plan = ExecutionPlan.from_dict({
        "objective": "搜索相关事件", "source_mode": "general_web",
        "steps": [{"id": "web", "kind": "web_search"}, {"id": "answer", "kind": "answer"}],
        "acceptance": ["回答附来源"], "search_query": "长江电力 近五日股价变化 原因",
    })
    valid, issues = validate_execution_plan(plan, Scope.whole_corpus(), {"web_search"}, 1)
    assert plan.search_query == "长江电力 近五日股价变化 原因"
    assert valid == plan and issues == ()

    with pytest.raises(ValueError, match="search_query"):
        ExecutionPlan.from_dict({
            "objective": "x", "source_mode": "general_web", "steps": [{"id": "answer", "kind": "answer"}],
            "acceptance": ["x"], "search_query": "x" * 301,
        })


def test_conversation_context_plan_is_answer_only_and_cannot_carry_search_query():
    plan = ExecutionPlan.from_dict({
        "objective": "解释上一轮图表", "source_mode": "conversation_context",
        "steps": [{"id": "answer", "kind": "answer"}], "acceptance": ["只用上一轮上下文"],
    })
    valid, issues = validate_execution_plan(plan, Scope.whole_corpus(), set(), 0)
    assert valid == plan and issues == ()

    search = ExecutionPlan.from_dict({
        "objective": "不应调用来源", "source_mode": "conversation_context",
        "steps": [{"id": "web", "kind": "web_search"}, {"id": "answer", "kind": "answer"}],
        "acceptance": ["x"],
    })
    valid, issues = validate_execution_plan(search, Scope.whole_corpus(), {"web_search"}, 1)
    assert valid is None
    assert "conversation_context_boundary" in {issue.code for issue in issues}


@pytest.mark.parametrize(("intent", "mode", "required_kind", "scope"), [
    ("financial_trend", "local_evidence", "retrieve", Scope.company_only("601288", "农业银行")),
    ("market_trend", "external_market", "market_kline", Scope.company_only("601288", "农业银行")),
])
def test_analytical_plan_can_add_authorized_web_search_after_required_structured_source(intent, mode, required_kind, scope):
    plan = ExecutionPlan.from_dict({
        "objective": "分析趋势并搜索相关背景", "source_mode": mode,
        "steps": [
            {"id": "primary", "kind": required_kind, "required": True},
            {"id": "web", "kind": "web_search", "required": False},
            {"id": "answer", "kind": "answer", "depends_on": ["primary", "web"]},
        ],
        "acceptance": ["结合结构化数据和公开资讯，披露缺失项"],
        "search_query": "农业银行 趋势 公告 新闻",
    })
    valid, issues = validate_execution_plan(
        plan, scope, {required_kind, "web_search"}, 2, authoritative_intent=intent,
        allow_web_enrichment=True,
    )
    assert valid == plan
    assert issues == ()


def test_financial_fact_contract_does_not_allow_extra_web_search_step():
    plan = ExecutionPlan.from_dict({
        "objective": "查询单一财报事实", "source_mode": "local_evidence",
        "steps": [
            {"id": "retrieve", "kind": "retrieve", "required": True},
            {"id": "web", "kind": "web_search"},
            {"id": "answer", "kind": "answer", "depends_on": ["retrieve", "web"]},
        ],
        "acceptance": ["报告数字与来源期间匹配"],
    })
    valid, issues = validate_execution_plan(
        plan, Scope.company_only("601288", "农业银行"), {"retrieve", "web_search"}, 1,
        authoritative_intent="report_fact",
    )
    assert valid is None
    assert "intent_source_mismatch" in {issue.code for issue in issues}


def test_analytical_report_fact_may_opt_in_to_web_but_default_fact_contract_stays_local():
    plan = ExecutionPlan.from_dict({
        "objective": "分析公司近期经营情况", "source_mode": "local_evidence",
        "steps": [{"id": "retrieve", "kind": "retrieve", "required": True},
                  {"id": "web", "kind": "web_search", "required": False},
                  {"id": "answer", "kind": "answer", "depends_on": ["retrieve", "web"]}],
        "acceptance": ["结合财报证据和相关公开资讯"],
    })
    scope = Scope.company_only("601288", "农业银行")

    denied, denied_issues = validate_execution_plan(
        plan, scope, {"retrieve", "web_search"}, 1, authoritative_intent="report_fact",
    )
    allowed, allowed_issues = validate_execution_plan(
        plan, scope, {"retrieve", "web_search"}, 1, authoritative_intent="report_fact",
        allow_web_enrichment=True,
    )

    assert denied is None and "intent_source_mismatch" in {issue.code for issue in denied_issues}
    assert allowed == plan and allowed_issues == ()


@pytest.mark.parametrize(("intent", "source_mode", "required_kind", "scope"), [
    ("financial_trend", "local_evidence", "retrieve", Scope.company_only("601288", "农业银行")),
    ("market_trend", "external_market", "market_kline", Scope.company_only("600900", "长江电力")),
    ("market_recap", "market_recap", "market_indices", Scope.whole_corpus()),
])
def test_optional_web_enrichment_requires_server_opt_in(intent, source_mode, required_kind, scope):
    plan = ExecutionPlan.from_dict({
        "objective": "分析趋势并搜索相关背景", "source_mode": source_mode,
        "steps": [{"id": "primary", "kind": required_kind, "required": True},
                  {"id": "web", "kind": "web_search"},
                  {"id": "answer", "kind": "answer", "depends_on": ["primary", "web"]}],
        "acceptance": ["结合结构化数据和公开资讯"],
    })

    denied, issues = validate_execution_plan(
        plan, scope, {required_kind, "web_search"}, 3, authoritative_intent=intent,
    )

    assert denied is None
    assert "intent_source_mismatch" in {issue.code for issue in issues}


def test_validator_rejects_plan_without_terminal_answer_or_with_unavailable_step():
    plan = ExecutionPlan.from_dict({
        "objective": "x", "source_mode": "external_market",
        "steps": [{"id": "quote", "kind": "market_quote", "required": True}],
        "acceptance": ["x"],
    })
    valid, issues = validate_execution_plan(plan, Scope.whole_corpus(), set(), 0)
    assert valid is None
    assert {issue.code for issue in issues} >= {"missing_answer", "unavailable_step"}
