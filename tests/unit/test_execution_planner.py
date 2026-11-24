import inspect

from webapp.chat_models import Scope
from webapp.execution_planner import ExecutionPlanner, PlanningCapabilities


def test_planner_accepts_model_market_plan_for_unrecognized_wording():
    planner = ExecutionPlanner(json_planner=lambda *_: {
        "objective": "盘面解读", "source_mode": "external_market",
        "steps": [
            {"id": "quote", "kind": "market_quote", "required": True},
            {"id": "answer", "kind": "answer", "depends_on": ["quote"]},
        ], "acceptance": ["显示截至时间"],
    })
    result = planner.plan("看一下盘面", Scope.whole_corpus(), PlanningCapabilities({"market_quote"}, 1))
    assert result.status == "validated"
    assert [step.kind for step in result.plan.steps] == ["market_quote", "answer"]


def test_safe_market_fallback_keeps_web_enrichment_when_the_model_plan_is_unavailable():
    from webapp.execution_planner import safe_market_plan

    plan = safe_market_plan(
        "market_trend", {"market_kline", "web_search"}, 2,
        proactive_web_search=True,
    )

    assert plan is not None
    assert [step.kind for step in plan.steps] == ["market_kline", "web_search", "answer"]
    assert plan.steps[-1].depends_on == ("market_kline", "web_enrichment")


def test_compound_disclosure_search_obeys_existing_capability_and_budget():
    from webapp.chat_answer_depth import should_proactively_search
    from webapp.execution_planner import safe_market_plan

    question = "股价多少，财报什么时候披露？"
    requested = ("quote", "report_disclosure")
    enabled = should_proactively_search(question, depth="direct", category="market_analysis",
                                        available=True, requested_tasks=requested)
    complete_budget = safe_market_plan("market_quote", {"market_quote", "web_search"}, 2,
                                       proactive_web_search=enabled)
    limited_budget = safe_market_plan("market_quote", {"market_quote", "web_search"}, 1,
                                      proactive_web_search=enabled)
    assert [step.kind for step in complete_budget.steps] == ["market_quote", "web_search", "answer"]
    assert [step.kind for step in limited_budget.steps] == ["market_quote", "answer"]


def test_safe_market_fallback_builds_only_budgeted_authoritative_steps():
    from webapp.execution_planner import safe_market_plan

    available = {"market_indices", "market_overview"}
    full = safe_market_plan("market_recap", available, 7)
    indices_only = safe_market_plan("market_recap", available, 4)

    assert [step.kind for step in full.steps] == ["market_indices", "market_overview", "answer"]
    assert [step.kind for step in indices_only.steps] == ["market_indices", "answer"]
    assert safe_market_plan("market_recap", available, 3) is None
    assert safe_market_plan("market_trend", {"market_indices"}, 9) is None


def test_planner_falls_back_when_model_requests_unavailable_web():
    planner = ExecutionPlanner(json_planner=lambda *_: {
        "objective": "x", "source_mode": "external_market",
        "steps": [{"id": "web", "kind": "web_search", "required": True}, {"id": "answer", "kind": "answer", "depends_on": ["web"]}],
        "acceptance": ["x"],
    })
    result = planner.plan("x", Scope.whole_corpus(), PlanningCapabilities(set(), 0))
    assert result.plan is None and result.status == "fallback"


def test_authoritative_financial_trend_keeps_report_retrieval_instead_of_market_override():
    planner = ExecutionPlanner(lambda question, snapshot: {
        "objective": question, "source_mode": "local_evidence",
        "steps": [{"id": "retrieve", "kind": "retrieve", "required": True},
                  {"id": "answer", "kind": "answer", "required": True}],
        "acceptance": ["报告期间"],
    })
    scope = Scope.company_only("600900", "长江电力", ["600900:2025-12-31:annual"])

    assert "authoritative_intent" in inspect.signature(ExecutionPlanner.plan).parameters
    result = planner.plan(
        "长江电力2025年营收趋势", scope,
        PlanningCapabilities({"retrieve", "market_quote", "market_kline"}, 2),
        authoritative_intent="financial_trend",
    )

    assert result.plan is not None
    assert [step.kind for step in result.plan.steps] == ["retrieve", "answer"]


def test_authoritative_window_is_visible_to_planner_but_not_model_selectable():
    snapshots = []
    planner = ExecutionPlanner(lambda question, snapshot: (
        snapshots.append(dict(snapshot)) or {
            "objective": question, "source_mode": "external_market",
            "steps": [{"id": "kline", "kind": "market_kline", "required": True}, {"id": "answer", "kind": "answer"}],
            "acceptance": ["same window"],
        }
    ))
    scope = Scope.company_only("600900", "长江电力", ())
    window = {"label": "上周", "start_date": "2026-09-28", "end_date": "2026-10-04"}

    assert "authoritative_window" in inspect.signature(ExecutionPlanner.plan).parameters
    result = planner.plan(
        "长江电力上周股价走势", scope,
        PlanningCapabilities({"market_kline"}, 1),
        authoritative_intent="market_trend", authoritative_window=window,
    )

    assert result.plan is not None
    assert snapshots[0]["authoritative_intent"] == "market_trend"
    assert snapshots[0]["authoritative_window"] == window


def test_planner_receives_bounded_conversation_context_and_keeps_generated_search_query():
    snapshots = []
    planner = ExecutionPlanner(lambda _question, snapshot: (
        snapshots.append(dict(snapshot)) or {
            "objective": "查询上一轮主体的外部信息", "source_mode": "general_web",
            "steps": [{"id": "web", "kind": "web_search"}, {"id": "answer", "kind": "answer"}],
            "acceptance": ["来源可核验"], "search_query": "长江电力 近期走势 原因",
        }
    ))
    context = '{"previous_user_question":"分析长江电力走势","companies":[{"code":"600900"}]}'
    result = planner.plan(
        "那上涨原因呢？", Scope.whole_corpus(), PlanningCapabilities({"web_search"}, 1),
        conversation_context=context,
    )

    assert result.plan is not None
    assert result.plan.search_query == "长江电力 近期走势 原因"
    assert snapshots[0]["conversation_context"] == context


def test_company_recent_trend_forces_quote_and_kline_not_indices():
    from webapp.chat_models import CompanyRef, Scope
    planner = ExecutionPlanner(lambda question, snapshot: {
        "objective": question, "source_mode": "external_market",
        "steps": [{"id": "indices", "kind": "market_indices", "required": True}, {"id": "answer", "kind": "answer", "required": True}],
        "acceptance": ["trend"],
    })
    scope = Scope("company_only", (CompanyRef("600900", "长江电力"),), ("600900:2025-12-31:annual",))
    result = planner.plan("分析长江电力近期走势", scope, PlanningCapabilities({"market_quote", "market_kline", "market_indices"}, 2))
    assert result.plan is not None
    assert [step.kind for step in result.plan.steps] == ["market_quote", "market_kline", "answer"]


def test_analytical_plan_adds_one_optional_web_enrichment_with_answer_dependency():
    from webapp.execution_plan import ExecutionPlan
    from webapp.execution_planner import ensure_analysis_web_search

    plan = ExecutionPlan.from_dict({
        "objective": "分析个股趋势", "source_mode": "external_market",
        "steps": [
            {"id": "quote", "kind": "market_quote", "required": True},
            {"id": "kline", "kind": "market_kline", "required": True, "depends_on": ["quote"]},
            {"id": "answer", "kind": "answer", "depends_on": ["quote", "kline"]},
        ],
        "acceptance": ["结合多日结构化行情与公开资讯"],
    })

    enriched = ensure_analysis_web_search(
        plan, enabled=True, max_external_calls=3,
        step_costs={"market_quote": 1, "market_kline": 1, "web_search": 1},
    )

    assert [step.kind for step in enriched.steps] == ["market_quote", "market_kline", "web_search", "answer"]
    assert enriched.steps[-1].depends_on == ("quote", "kline", "web_enrichment")
    assert enriched.steps[-2].required is False


def test_analysis_search_is_not_added_if_disabled_unavailable_or_over_budget():
    from webapp.execution_plan import ExecutionPlan
    from webapp.execution_planner import ensure_analysis_web_search

    plan = ExecutionPlan.from_dict({
        "objective": "趋势", "source_mode": "external_market",
        "steps": [{"id": "kline", "kind": "market_kline"}, {"id": "answer", "kind": "answer"}],
        "acceptance": ["保留已有结论"],
    })
    assert ensure_analysis_web_search(plan, enabled=False, max_external_calls=2) == plan
    assert ensure_analysis_web_search(plan, enabled=True, max_external_calls=1) == plan


def test_analysis_search_injection_is_idempotent_and_respects_four_step_cap():
    from webapp.execution_plan import ExecutionPlan
    from webapp.execution_planner import ensure_analysis_web_search

    existing = ExecutionPlan.from_dict({
        "objective": "已搜索", "source_mode": "local_evidence",
        "steps": [{"id": "retrieve", "kind": "retrieve"},
                  {"id": "web", "kind": "web_search"},
                  {"id": "answer", "kind": "answer", "depends_on": ["retrieve", "web"]}],
        "acceptance": ["来源保留"],
    })
    full = ExecutionPlan.from_dict({
        "objective": "已有四步", "source_mode": "local_evidence",
        "steps": [{"id": "r", "kind": "retrieve"}, {"id": "w1", "kind": "web_search"},
                  {"id": "w2", "kind": "web_search"}, {"id": "answer", "kind": "answer"}],
        "acceptance": ["不扩步数"],
    })

    assert ensure_analysis_web_search(existing, enabled=True, max_external_calls=4) == existing
    assert ensure_analysis_web_search(full, enabled=True, max_external_calls=4) == full


def test_planner_automatically_enriches_only_when_analysis_depth_is_enabled():
    from webapp.execution_plan import ExecutionPlan

    def make_plan(*_args):
        return {
            "objective": "公司趋势", "source_mode": "local_evidence",
            "steps": [{"id": "retrieve", "kind": "retrieve", "required": True},
                      {"id": "answer", "kind": "answer", "required": True}],
            "acceptance": ["比较口径一致"],
        }

    planner = ExecutionPlanner(make_plan)
    scope = Scope.company_only("600900", "长江电力", ["600900:2025-12-31:annual"])
    capabilities = PlanningCapabilities({"retrieve", "web_search"}, 2)
    direct = planner.plan("营收是多少", scope, capabilities, authoritative_intent="report_fact")
    analytical = planner.plan("分析近年营收趋势", scope, capabilities,
                              authoritative_intent="financial_trend", proactive_web_search=True)

    assert direct.plan is not None and [step.kind for step in direct.plan.steps] == ["retrieve", "answer"]
    analytical_fact = planner.plan("分析福耀玻璃最新财报", scope, capabilities,
                                   authoritative_intent="report_fact", proactive_web_search=True)

    assert analytical.plan is not None
    assert [step.kind for step in analytical.plan.steps] == ["retrieve", "web_search", "answer"]
    assert analytical.plan.steps[-1].depends_on == ("retrieve", "web_enrichment")
    assert analytical_fact.plan is not None
    assert [step.kind for step in analytical_fact.plan.steps] == ["retrieve", "web_search", "answer"]


def test_daily_market_recap_planning_accounts_for_twelve_index_attempts_and_optional_overview():
    from webapp.execution_planner import safe_market_plan

    available = {"market_indices", "market_overview"}
    costs = {"market_indices": 12, "market_overview": 3}

    full = safe_market_plan("market_recap", available, 15, step_costs=costs)
    assert full is not None
    assert [step.kind for step in full.steps] == ["market_indices", "market_overview", "answer"]

    without_overview = safe_market_plan("market_recap", available, 14, step_costs=costs)
    assert without_overview is not None
    assert [step.kind for step in without_overview.steps] == ["market_indices", "answer"]

    constrained = safe_market_plan(
        "market_recap", available, 6,
        step_costs={"market_indices": 6, "market_overview": 3},
    )
    assert constrained is not None
    assert [step.kind for step in constrained.steps] == ["market_indices", "answer"]
