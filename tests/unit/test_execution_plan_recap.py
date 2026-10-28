import inspect

from webapp.chat_models import Scope
from webapp.execution_plan import ExecutionPlan, validate_execution_plan


def test_general_knowledge_accepts_only_one_answer_with_server_intent():
    answer = ExecutionPlan.from_dict({"objective": "解释市盈率", "source_mode": "general_knowledge",
                                    "steps": [{"id": "answer", "kind": "answer"}], "acceptance": ["常识标记"]})
    valid, issues = validate_execution_plan(answer, Scope.whole_corpus(), set(), 0,
                                             authoritative_intent="general_knowledge")
    assert valid == answer and not issues
    for kind in ("retrieve", "market_quote", "web_search"):
        plan = ExecutionPlan.from_dict({"objective": "解释市盈率", "source_mode": "general_knowledge",
                                        "steps": [{"id": "source", "kind": kind}, {"id": "answer", "kind": "answer"}],
                                        "acceptance": ["常识标记"]})
        rejected, issues = validate_execution_plan(plan, Scope.whole_corpus(), {kind}, 9,
                                                    authoritative_intent="general_knowledge")
        assert rejected is None and issues


def test_general_web_rejects_rag_and_market_steps():
    plan = ExecutionPlan.from_dict({"objective":"天气", "source_mode":"general_web", "steps":[{"id":"r","kind":"retrieve"},{"id":"a","kind":"answer"}], "acceptance":["来源"]})
    _, issues = validate_execution_plan(plan, Scope.whole_corpus(), {"retrieve"}, 0)
    assert any(issue.code == "general_web_boundary" for issue in issues)


def test_market_recap_rejects_rag_and_accepts_indices_and_breadth():
    plan = ExecutionPlan.from_dict({"objective":"A股周复盘", "source_mode":"market_recap", "steps":[{"id":"i","kind":"market_indices"},{"id":"b","kind":"market_breadth"},{"id":"a","kind":"answer"}], "acceptance":["as_of"]})
    valid, issues = validate_execution_plan(plan, Scope.whole_corpus(), {"market_indices", "market_breadth"}, 2)
    assert valid == plan and not issues


def test_authoritative_financial_trend_rejects_market_plan():
    plan = ExecutionPlan.from_dict({"objective": "营收趋势", "source_mode": "external_market", "steps": [
        {"id": "quote", "kind": "market_quote"}, {"id": "answer", "kind": "answer"},
    ], "acceptance": ["期间"]})

    assert "authoritative_intent" in inspect.signature(validate_execution_plan).parameters
    valid, issues = validate_execution_plan(
        plan, Scope.whole_corpus(), {"market_quote"}, 1,
        authoritative_intent="financial_trend",
    )

    assert valid is None
    assert any(issue.code == "intent_source_mismatch" for issue in issues)


def test_authoritative_market_trend_accepts_kline_but_rejects_indices():
    plan = ExecutionPlan.from_dict({"objective": "股价近五日走势", "source_mode": "external_market", "steps": [
        {"id": "indices", "kind": "market_indices"}, {"id": "answer", "kind": "answer"},
    ], "acceptance": ["窗口"]})

    assert "authoritative_intent" in inspect.signature(validate_execution_plan).parameters
    valid, issues = validate_execution_plan(
        plan, Scope.whole_corpus(), {"market_indices"}, 1,
        authoritative_intent="market_trend",
    )

    assert valid is None
    assert any(issue.code == "intent_source_mismatch" for issue in issues)


def test_authoritative_market_quote_rejects_rag_even_when_company_scope_exists():
    plan = ExecutionPlan.from_dict({"objective": "最新股价", "source_mode": "local_evidence", "steps": [
        {"id": "retrieve", "kind": "retrieve"}, {"id": "answer", "kind": "answer"},
    ], "acceptance": ["as_of"]})

    assert "authoritative_intent" in inspect.signature(validate_execution_plan).parameters
    valid, issues = validate_execution_plan(
        plan, Scope.company_only("600519", "贵州茅台"), {"retrieve"}, 0,
        authoritative_intent="market_quote",
    )

    assert valid is None
    assert any(issue.code == "intent_source_mismatch" for issue in issues)


def test_market_recap_requires_indices_and_uses_overview_when_budget_allows():
    plan = ExecutionPlan.from_dict({"objective":"今日A股复盘", "source_mode":"market_recap", "steps":[
        {"id":"indices","kind":"market_indices","required":True},
        {"id":"overview","kind":"market_overview","required":False,"depends_on":["indices"]},
        {"id":"answer","kind":"answer","depends_on":["indices","overview"]}], "acceptance":["as_of"]})
    valid, issues = validate_execution_plan(
        plan, Scope.whole_corpus(), {"market_indices", "market_overview"}, 7,
        step_costs={"market_indices": 4, "market_overview": 3}, authoritative_intent="market_recap",
    )
    assert valid == plan and not issues


def test_recap_overview_may_be_optional_but_must_be_scheduled_when_budget_allows():
    plan = ExecutionPlan.from_dict({
        "objective": "复盘", "source_mode": "market_recap",
        "steps": [{"id": "indices", "kind": "market_indices", "required": True},
                  {"id": "answer", "kind": "answer", "depends_on": ["indices"]}],
        "acceptance": ["披露覆盖"],
    })
    valid, issues = validate_execution_plan(
        plan, Scope.whole_corpus(), {"market_indices", "market_overview"}, 7,
        step_costs={"market_indices": 4, "market_overview": 3}, authoritative_intent="market_recap",
    )
    assert valid is None
    assert any(issue.code == "missing_optional_overview" for issue in issues)


def test_market_plan_cannot_complete_with_answer_only_or_wrong_required_source():
    for intent, mode, kind, scope in (
        ("market_quote", "external_market", "answer", Scope.company_only("600660", "福耀玻璃")),
        ("market_trend", "external_market", "market_quote", Scope.company_only("600660", "福耀玻璃")),
        ("market_recap", "market_recap", "market_overview", Scope.whole_corpus()),
    ):
        plan = ExecutionPlan.from_dict({"objective":"market", "source_mode":mode,
            "steps":[{"id":"source","kind":kind}, {"id":"answer","kind":"answer"}],
            "acceptance":["matching market evidence"]})
        valid, issues = validate_execution_plan(
            plan, scope, {kind, "market_indices"}, 9, authoritative_intent=intent,
        )
        assert valid is None
        assert any(issue.code == "required_market_source" for issue in issues)


def test_recap_plan_cost_matches_indices_mcp_aggregate_and_web_step_budget():
    plan = ExecutionPlan.from_dict({"objective": "上周 A 股复盘", "source_mode": "market_recap", "steps": [
        {"id": "indices", "kind": "market_indices"},
        {"id": "overview", "kind": "market_overview"},
        {"id": "web", "kind": "web_search"},
        {"id": "answer", "kind": "answer", "depends_on": ["indices", "overview", "web"]},
    ], "acceptance": ["披露覆盖"]})
    costs = {"market_indices": 4, "market_overview": 3, "web_search": 1}
    available = {"market_indices", "market_overview", "web_search"}

    valid, issues = validate_execution_plan(plan, Scope.whole_corpus(), available, 8, step_costs=costs)
    assert valid == plan and not issues
    limited, issues = validate_execution_plan(plan, Scope.whole_corpus(), available, 7, step_costs=costs)
    assert limited is None
    assert any(issue.code == "external_budget" for issue in issues)
