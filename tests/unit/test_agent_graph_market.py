from dataclasses import replace
from datetime import date

from langgraph.checkpoint.sqlite import SqliteSaver

from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.source_runtime import CallBudget, SourceCall, SourceCoverage, SourceResult, SourceRuntime
from webapp.agent_graph.nodes.market import source_result_from_state, source_result_to_state
from webapp.agent_graph.checkpoint_store import GraphCheckpointStore
from webapp.agent_graph.runtime import AgentGraphRuntime
from webapp.chat_time import MarketWindow
from webapp.chat_runs import ChatRunControl
from financial_report_fetcher.rag.qa import RagQA
import webapp.server as server
from webapp.agent_graph.builder import build_market_graph
from webapp.agent_graph.market_plan import build_market_plan


def _plan_data(plan):
    return {
        "objective": plan.objective, "source_mode": plan.source_mode,
        "steps": [{"id": step.id, "kind": step.kind, "required": step.required,
                   "depends_on": list(step.depends_on)} for step in plan.steps],
        "acceptance": list(plan.acceptance), "search_query": plan.search_query,
    }


def _state(*, mode="external_market", budget=1):
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = replace(Scope.company_only("600519", "Synthetic Company"), source_policy=source_policy)
    plan = build_market_plan("market_quote", scope, {"market_quote"}, budget)
    return {
        "state_version": 1,
        "session_id": "session-market-synthetic-1",
        "run_id": "run-market-synthetic-1",
        "question": "SYNTHETIC: 获取贵州茅台今日行情",
        "scope": scope.to_dict(),
        "intent_decision": IntentDecision(
            "realtime_market", "high", False, True,
        ).to_dict(),
        "tool_policy": ToolPolicy(
            intent="realtime_market", max_calls=budget,
            source_policy=source_policy,
        ).to_dict(),
        "source_mode": mode,
        "budget": {
            "model_calls": 0, "source_calls": 0,
            "max_model_calls": 1, "max_source_calls": budget,
        },
        "stage": "planning",
        "events": [],
        "market_intent": "market_quote",
        "market_window": {
            "kind": "explicit", "label": "今日",
            "start_date": "2026-10-28", "end_date": "2026-10-28",
            "trading_days": None, "timezone": "Asia/Shanghai",
        },
        "market_plan": _plan_data(plan), "market_plan_budget": budget,
        "market_step_index": 0,
        "market_step_results": [],
    }


def test_multi_period_recap_provides_window_bounded_index_comparison_before_generation():
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = Scope.whole_corpus(source_policy=source_policy)
    window = MarketWindow("区间", "explicit", date(2026, 10, 1), date(2026, 10, 28), None)
    source = SourceResult(
        "source-index", "tencent", "kline", "market", "success", as_of="2026-10-28",
        payload=tuple({"symbol": "sh000001", "date": day, "close": price}
                      for day, price in ([(f"2026-09-{day:02d}", 2000) for day in range(1, 25)]
                                         + [("2026-10-01", 3000), ("2026-10-27", 3750), ("2026-10-28", 3300)])),
        coverage=SourceCoverage(data_window="2026-09-01至2026-10-28"),
        request_context={"symbol": "sh000001"},
    )
    seen = []

    class CaptureQA:
        def answer_from_context(self, _question, **kwargs):
            assert kwargs["requested_tasks"] == ("trend", "report_disclosure")
            seen.extend(fact for item in kwargs["context"].sources for fact in item.facts)
            yield {"type": "done", "answer": "外部参考", "market_claims": [], "market_draft_error": "", "model": "fixture"}

    synthesize, _ = server._market_graph_callbacks(
        chat_qa=CaptureQA(), scope=scope, question="分析区间大盘走势", market_intent="market_recap",
        market_window=window, history=[], personal_background="", answer_depth="analytical", brief_requested=False,
        requested_tasks=("trend", "report_disclosure"),
    )
    synthesize({"market_step_results": [{"result": {"sources": [source_result_to_state(source)]}}]})
    changes = [fact for fact in seen if fact.metric == "index_close_pct_change"]
    inputs = {fact.id: fact.period for fact in seen}
    changes_by_window = {tuple(sorted(inputs[parent] for parent in fact.derived_from_ids)): round(fact.value, 2)
                         for fact in changes}
    assert changes_by_window == {("2026-10-01", "2026-10-28"): 10, ("2026-10-27", "2026-10-28"): -12}



def test_daily_recap_comparison_uses_nearest_preceding_sample():
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = Scope.whole_corpus(source_policy=source_policy)
    day = date(2026, 10, 28)
    source = SourceResult(
        "source-index", "tencent", "kline", "market", "success", as_of="2026-10-28",
        payload=tuple({"symbol": "sh000001", "date": d, "close": value}
                      for d, value in (("2026-10-26", 100), ("2026-10-27", 200), ("2026-10-28", 220))),
        coverage=SourceCoverage(data_window="2026-10-26至2026-10-28"),
        request_context={"symbol": "sh000001"},
    )
    seen = []

    class CaptureQA:
        def answer_from_context(self, _question, **kwargs):
            seen.extend(fact for item in kwargs["context"].sources for fact in item.facts)
            yield {"type": "done", "answer": "外部参考", "market_claims": [], "market_draft_error": "", "model": "fixture"}

    synthesize, _ = server._market_graph_callbacks(
        chat_qa=CaptureQA(), scope=scope, question="分析今日大盘", market_intent="market_recap",
        market_window=MarketWindow("今日", "explicit", day, day, None), history=[], personal_background="",
        answer_depth="analytical", brief_requested=False,
    )
    synthesize({"market_step_results": [{"result": {"sources": [source_result_to_state(source)]}}]})
    changes = [fact for fact in seen if fact.metric == "index_close_pct_change"]
    assert len(changes) == 1 and changes[0].value == 10
    periods = {fact.id: fact.period for fact in seen}
    assert {periods[identifier] for identifier in changes[0].derived_from_ids} == {"2026-10-27", "2026-10-28"}


def test_server_market_execution_uses_checkpointed_graph_steps(tmp_path, monkeypatch):
    store = GraphCheckpointStore.open(tmp_path / "server-market.sqlite3")
    monkeypatch.setattr(server, "agent_graph_checkpoint_store", store)
    calls = []
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = replace(Scope.company_only("600519", "Synthetic Company"), source_policy=source_policy)
    runtime = SourceRuntime(scope, CallBudget(total=1, market=1, web=0), lambda call: True)

    def quote(_question, _scope):
        call = SourceCall("tencent", "quote", "market", {"symbol": "600519"})
        return runtime.call(call, lambda: (
            calls.append(call.operation) or SourceResult(
                "source-market-server-1", "tencent", "quote", "market", "success",
                as_of="2026-10-28", payload=({"symbol": "600519", "price": 123.4, "date": "2026-10-28"},),
                request_context={"symbol": "600519"},
            )
        ))

    plan = build_market_plan("market_quote", scope, {"market_quote"}, 1)
    decision = IntentDecision("realtime_market", "high", False, True)
    policy = ToolPolicy("realtime_market", max_calls=1, source_policy=source_policy)
    try:
        class SyntheticMarketQA:
            def answer_from_context(self, _question, **kwargs):
                yield {"type": "done", "answer": "Synthetic market quote available.",
                       "market_claims": [], "market_draft_error": "", "model": "synthetic"}

        result, draft = server._run_market_plan_graph(
            session_id="session-market-server-1", run_id="run-market-server-1",
            question="SYNTHETIC: 获取贵州茅台今日行情", scope=scope, decision=decision,
            policy=policy, market_intent="market_quote", source_mode="external_market",
            market_window=MarketWindow("今日", "explicit", __import__("datetime").date(2026, 10, 28),
                                       __import__("datetime").date(2026, 10, 28), None),
            plan=plan, budget_runtime=runtime, source_handlers={"market_quote": quote},
            available_kinds={"market_quote"}, step_costs={}, plan_budget=1,
            chat_qa=SyntheticMarketQA(), history=[], personal_background="",
            answer_depth="brief", brief_requested=True,
        )
        persisted = build_market_graph(checkpointer=store.checkpointer, services={}).get_state({
            "configurable": {"thread_id": AgentGraphRuntime.thread_id_for_run("run-market-server-1")},
        }).values
    finally:
        store.close()

    assert calls == ["quote"]
    assert [step.status for step in result.steps] == ["completed", "completed"]
    assert len(result.context.sources) == 1
    assert result.context.sources[0].payload[0]["price"] == 123.4
    assert draft == {
        "answer": "Synthetic market quote available.", "market_claims": [],
        "market_draft_error": "", "model": "synthetic",
    }
    assert persisted["answer_status"] == "completed"
    assert persisted["verification_report"]["status"] == "passed"
    assert persisted["budget"]["model_calls"] == 1


def test_market_recap_graph_preserves_no_event_attribution_gate(tmp_path, monkeypatch):
    store = GraphCheckpointStore.open(tmp_path / "market-attribution.sqlite3")
    monkeypatch.setattr(server, "agent_graph_checkpoint_store", store)
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = Scope.whole_corpus(source_policy=source_policy)
    runtime = SourceRuntime(scope, CallBudget(total=4, market=4, web=0), lambda _call: True)
    symbols = ("sh000001", "sz399001", "sz399006", "sh000688")

    def indices(_question, _scope):
        results = []
        for index, symbol in enumerate(symbols):
            call = SourceCall("tencent", "kline", "market", {
                "symbol": symbol, "period": "day", "count": 1,
            })
            results.append(runtime.call(call, lambda i=index, s=symbol: SourceResult(
                f"index-{i}", "tencent", "kline", "market", "success",
                as_of="2026-10-28", payload=(
                    {"symbol": s, "date": "2026-10-27", "close": 3000},
                    {"symbol": s, "date": "2026-10-28", "close": (2970, 2940, 2910, 3030)[i]},
                ), coverage=SourceCoverage(data_window="2026-10-27至2026-10-28"),
                request_context={"symbol": s},
            )))
        return tuple(results)

    class UnsafeAttributionAI:
        calls = 0

        def chat_stream(self, **_kwargs):
            self.calls += 1
            raise AssertionError("price-only recap must not generate event attribution")

    unsafe_ai = UnsafeAttributionAI()
    qa = RagQA(object(), unsafe_ai)
    plan = build_market_plan(
        "market_recap", scope, {"market_indices"}, 4, step_costs={"market_indices": 4},
    )
    try:
        _result, draft = server._run_market_plan_graph(
            session_id="session-market-attribution-1", run_id="run-market-attribution-1",
            question="SYNTHETIC: 今天A股指数上涨的原因是什么？", scope=scope,
            decision=IntentDecision("realtime_market", "high", False, True),
            policy=ToolPolicy("realtime_market", max_calls=4, source_policy=source_policy),
            market_intent="market_recap", source_mode="market_recap",
            market_window=MarketWindow("今日", "explicit", date(2026, 10, 28),
                                       date(2026, 10, 28), None),
            plan=plan, budget_runtime=runtime, source_handlers={"market_indices": indices},
            available_kinds={"market_indices"}, step_costs={"market_indices": 4}, plan_budget=4,
            chat_qa=qa, history=[], personal_background="", answer_depth="analytical",
            brief_requested=False,
        )
        persisted = build_market_graph(checkpointer=store.checkpointer, services={}).get_state({
            "configurable": {"thread_id": AgentGraphRuntime.thread_id_for_run("run-market-attribution-1")},
        }).values
    finally:
        store.close()

    assert persisted["verification_report"]["status"] == "passed"
    assert unsafe_ai.calls == 0
    assert "不能确认归因" in draft["answer"]
    assert "分化" in draft["answer"] and "创业板指" in draft["answer"]
    assert "政策利好" not in draft["answer"]


def test_recap_overview_failure_is_optional_when_index_evidence_is_usable(tmp_path, monkeypatch):
    store = GraphCheckpointStore.open(tmp_path / "market-optional-overview.sqlite3")
    monkeypatch.setattr(server, "agent_graph_checkpoint_store", store)
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = Scope.whole_corpus(source_policy=source_policy)
    runtime = SourceRuntime(scope, CallBudget(total=7, market=7, web=0), lambda _call: True)
    symbols = ("sh000001", "sz399001", "sz399006", "sh000688")

    def indices(_question, _scope):
        results = []
        for index, symbol in enumerate(symbols):
            call = SourceCall("tencent", "kline", "market", {
                "symbol": symbol, "period": "day", "count": 1,
            })
            results.append(runtime.call(call, lambda i=index, s=symbol: SourceResult(
                f"optional-index-{i}", "tencent", "kline", "market", "success",
                as_of="2026-10-28", payload=({"symbol": s, "date": "2026-10-28", "close": 3000 + i},),
                request_context={"symbol": s},
            )))
        return tuple(results)

    def overview(_question, _scope):
        call = SourceCall("mcp", "market_overview", "market", {"window": "today"})
        return runtime.call(call, lambda: SourceResult(
            "optional-overview-failed", "mcp", "market_overview", "market", "unavailable",
            error_code="provider_unavailable",
        ))

    class SyntheticMarketQA:
        calls = 0

        def answer_from_context(self, _question, *, context, **_kwargs):
            self.calls += 1
            assert sum(source.operation == "kline" and source.status == "success"
                       for source in context.sources) == 4
            yield {"type": "done", "answer": "Synthetic recap uses the available index samples.",
                   "market_claims": [], "market_draft_error": "", "model": "synthetic"}

    qa = SyntheticMarketQA()
    plan = build_market_plan(
        "market_recap", scope, {"market_indices", "market_overview"}, 7,
        step_costs={"market_indices": 4, "market_overview": 3},
    )
    assert next(step for step in plan.steps if step.kind == "market_overview").required is False
    try:
        result, draft = server._run_market_plan_graph(
            session_id="session-market-optional-overview", run_id="run-market-optional-overview",
            question="SYNTHETIC: 复盘今日大盘", scope=scope,
            decision=IntentDecision("realtime_market", "high", False, True),
            policy=ToolPolicy("realtime_market", max_calls=7, source_policy=source_policy),
            market_intent="market_recap", source_mode="market_recap",
            market_window=MarketWindow("今日", "explicit", date(2026, 10, 28),
                                       date(2026, 10, 28), None),
            plan=plan, budget_runtime=runtime,
            source_handlers={"market_indices": indices, "market_overview": overview},
            available_kinds={"market_indices", "market_overview"},
            step_costs={"market_indices": 4, "market_overview": 3}, plan_budget=7,
            chat_qa=qa, history=[], personal_background="", answer_depth="analytical",
            brief_requested=False,
        )
        persisted = build_market_graph(checkpointer=store.checkpointer, services={}).get_state({
            "configurable": {"thread_id": AgentGraphRuntime.thread_id_for_run("run-market-optional-overview")},
        }).values
    finally:
        store.close()

    assert qa.calls == 1
    assert persisted["answer_status"] == "partial"
    assert result.context.required_missing is False
    assert [step.status for step in result.steps] == ["completed", "unavailable", "completed"]
    assert draft["answer"] == "Synthetic recap uses the available index samples."


def test_market_graph_never_returns_a_draft_rejected_by_market_claim_verification(tmp_path, monkeypatch):
    store = GraphCheckpointStore.open(tmp_path / "server-market-claim-blocked.sqlite3")
    monkeypatch.setattr(server, "agent_graph_checkpoint_store", store)
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scope = replace(Scope.company_only("600519", "Synthetic Company"), source_policy=source_policy)
    runtime = SourceRuntime(scope, CallBudget(total=1, market=1, web=0), lambda _call: True)

    def quote(_question, _scope):
        call = SourceCall("tencent", "quote", "market", {"symbol": "600519"})
        return runtime.call(call, lambda: SourceResult(
            "quote-claim-1", "tencent", "quote", "market", "success", as_of="2026-10-28",
            payload=({"symbol": "600519", "price": 123.4},), request_context={"symbol": "600519"},
        ))

    class UnsafeMarketQA:
        def answer_from_context(self, _question, **kwargs):
            yield {"type": "done", "answer": "股价为999.99元/股。",
                   "market_claims": [], "market_draft_error": "", "model": "synthetic"}

    plan = build_market_plan("market_quote", scope, {"market_quote"}, 1)
    try:
        _result, draft = server._run_market_plan_graph(
            session_id="session-market-claim-1", run_id="run-market-claim-1",
            question="SYNTHETIC: 获取贵州茅台今日行情", scope=scope,
            decision=IntentDecision("realtime_market", "high", False, True),
            policy=ToolPolicy("realtime_market", max_calls=1, source_policy=source_policy),
            market_intent="market_quote", source_mode="external_market",
            market_window=MarketWindow("今日", "explicit", date(2026, 10, 28),
                                       date(2026, 10, 28), None),
            plan=plan, budget_runtime=runtime, source_handlers={"market_quote": quote},
            available_kinds={"market_quote"}, step_costs={}, plan_budget=1,
            chat_qa=UnsafeMarketQA(),
            history=[], personal_background="", answer_depth="brief", brief_requested=True,
        )
        persisted = build_market_graph(checkpointer=store.checkpointer, services={}).get_state({
            "configurable": {"thread_id": AgentGraphRuntime.thread_id_for_run("run-market-claim-1")},
        }).values
    finally:
        store.close()

    assert persisted["verification_report"]["status"] == "blocked"
    assert draft["market_draft_error"] == "invalid_market_draft"
    assert "999.99" not in draft["answer"]


def test_server_market_graph_honors_dependencies_across_single_step_executor_calls(tmp_path, monkeypatch):
    store = GraphCheckpointStore.open(tmp_path / "server-market-dependency.sqlite3")
    monkeypatch.setattr(server, "agent_graph_checkpoint_store", store)
    source_policy = SourcePolicy(local_pdf=False, market_data=True, web=True)
    scope = replace(Scope.company_only("600519", "Synthetic Company"), source_policy=source_policy)
    runtime = SourceRuntime(scope, CallBudget(total=2, market=1, web=1), lambda _call: True)
    calls = []

    def quote(_question, _scope):
        call = SourceCall("tencent", "quote", "market", {"symbol": "600519"})
        return runtime.call(call, lambda: calls.append("quote") or SourceResult(
            "quote-1", "tencent", "quote", "market", "success", as_of="2026-10-28",
            payload=({"symbol": "600519", "price": 123.4},), request_context={"symbol": "600519"},
        ))

    def web_search(_question, _scope):
        call = SourceCall("web", "web_search", "web", {"query": "SYNTHETIC: quote context"})
        return runtime.call(call, lambda: calls.append("web") or SourceResult(
            "web-1", "web", "web_search", "web", "success", as_of="2026-10-28",
            payload=({"title": "Synthetic context", "url": "https://example.invalid/market"},),
        ))

    plan = build_market_plan(
        "market_quote", scope, {"market_quote", "web_search"}, 2,
        proactive_web_search=True,
    )

    class SyntheticMarketQA:
        def answer_from_context(self, _question, **kwargs):
            yield {"type": "done", "answer": "Synthetic quote context was retrieved.",
                   "market_claims": [], "market_draft_error": "", "model": "synthetic"}

    try:
        result, draft = server._run_market_plan_graph(
            session_id="session-market-dependency-1", run_id="run-market-dependency-1",
            question="SYNTHETIC: 获取贵州茅台今日行情", scope=scope,
            decision=IntentDecision("realtime_market", "high", False, True, True),
            policy=ToolPolicy("realtime_market", max_calls=2, allowed_tools=("web_search",),
                              source_policy=source_policy),
            market_intent="market_quote", source_mode="external_market",
            market_window=MarketWindow("今日", "explicit", date(2026, 10, 28),
                                       date(2026, 10, 28), None),
            plan=plan, budget_runtime=runtime,
            source_handlers={"market_quote": quote, "web_search": web_search},
            available_kinds={"market_quote", "web_search"}, step_costs={}, plan_budget=2,
            chat_qa=SyntheticMarketQA(), history=[], personal_background="",
            answer_depth="brief", brief_requested=True,
        )
    finally:
        store.close()

    assert calls == ["quote", "web"]
    assert [step.status for step in result.steps] == ["completed", "completed", "completed"]
    assert [source.operation for source in result.context.sources] == ["quote", "web_search"]
    assert draft["answer"] == "Synthetic quote context was retrieved."


def test_cancelled_market_graph_does_not_start_source_or_answer_model(tmp_path):
    store = GraphCheckpointStore.open(tmp_path / "market-cancel.sqlite3")
    control = ChatRunControl("session-market-cancel-1", "run-market-cancel-1", 60)
    control.cancel("user")
    calls = []
    provider_calls = []

    def execute_step(_step, _state):
        calls.append("executor")
        control.check_active()
        provider_calls.append("source")

    def synthesize(_state):
        calls.append("synthesis")
        return {"answer": "unexpected", "market_claims": [], "market_draft_error": "", "model": ""}

    graph = build_market_graph(checkpointer=store.checkpointer, services={
        "market_step_executor": execute_step, "available_market_kinds": {"market_quote"},
        "market_synthesizer": synthesize,
        "market_verifier": lambda _state: calls.append("verify") or {},
        "control": control,
    })
    result = graph.invoke(_state(), config={"configurable": {"thread_id": "market-cancel-1"}})
    store.close()

    assert result["answer_status"] == "stopped"
    assert result["market_draft"]["answer"] == "行情请求已停止，未继续执行后续来源步骤。"
    assert calls == ["executor"]
    assert provider_calls == []


def test_market_cancellation_after_one_source_prevents_next_step_and_synthesis(tmp_path):
    store = GraphCheckpointStore.open(tmp_path / "market-cancel-mid-step.sqlite3")
    control = ChatRunControl("session-market-cancel-2", "run-market-cancel-2", 60)
    calls = []
    state = _state(budget=2)
    scope = Scope.from_dict(state["scope"])
    source_policy = replace(scope.source_policy, web=True)
    scope = replace(scope, source_policy=source_policy)
    state["scope"] = scope.to_dict()
    state["intent_decision"] = IntentDecision("realtime_market", "high", False, True, True).to_dict()
    state["tool_policy"] = ToolPolicy(
        "realtime_market", max_calls=2, allowed_tools=("web_search",),
        source_policy=source_policy,
    ).to_dict()
    plan = build_market_plan(
        "market_quote", scope, {"market_quote", "web_search"}, 2, proactive_web_search=True,
    )
    state["market_plan"] = _plan_data(plan)

    def execute_step(step, _state):
        calls.append(step["id"])
        control.cancel("user")
        return {"status": "success", "source_calls": 1, "payload": {"synthetic": True}}

    graph = build_market_graph(checkpointer=store.checkpointer, services={
        "market_step_executor": execute_step, "available_market_kinds": {"market_quote", "web_search"},
        "market_plan_max_calls": 2,
        "market_synthesizer": lambda _state: calls.append("synthesis") or {},
        "market_verifier": lambda _state: calls.append("verify") or {},
        "control": control,
    })
    result = graph.invoke(state, config={"configurable": {"thread_id": "market-cancel-mid-step-1"}})
    store.close()

    assert calls == ["market_quote"]
    assert result["answer_status"] == "stopped"
    assert result["budget"]["source_calls"] == 1
    assert result["stage"] == "terminal"


def test_source_result_round_trips_only_closed_json_safe_fields():

    original = SourceResult(
        call_id="source-synthetic-1", provider="tencent", operation="quote", category="market",
        status="success", content="Synthetic quote", as_of="2026-10-28",
        payload=({"symbol": "600519", "price": 123.4},),
        coverage=SourceCoverage(returned_rows=1, query_window="今日"),
        request_context={"symbol": "600519"},
    )

    restored = source_result_from_state(source_result_to_state(original))

    assert restored == original
    assert restored.request_context["symbol"] == "600519"


def test_market_graph_executes_each_frozen_source_step_once_and_keeps_result(tmp_path):
    calls = []

    def execute_step(step, state):
        calls.append(step["id"])
        return {"status": "success", "payload": {"synthetic": True, "step": step["id"]}}

    with SqliteSaver.from_conn_string(str(tmp_path / "market.sqlite3")) as saver:
        graph = build_market_graph(
            checkpointer=saver,
            services={"market_step_executor": execute_step, "available_market_kinds": {"market_quote"}},
        )
        result = graph.invoke(
            _state(), config={"configurable": {"thread_id": "market-synthetic-thread-1"}},
        )

    assert result["route"] == "market_graph"
    assert result["market_step_index"] == 1
    assert calls == ["market_quote"]
    assert result["market_step_results"] == [{
        "id": "market_quote", "kind": "market_quote", "status": "success", "error": "",
        "result": {"status": "success", "payload": {"synthetic": True, "step": "market_quote"}},
    }]


def test_market_graph_accepts_quote_trend_and_budgeted_recap_contracts(tmp_path):
    source_policy = SourcePolicy(local_pdf=False, market_data=True)
    scenarios = [
        ("market_quote", {"market_quote"}, 2, {}, ["market_quote"]),
        ("market_trend", {"market_kline"}, 2, {}, ["market_kline"]),
        ("market_recap", {"market_indices", "market_overview"}, 8,
         {"market_indices": 4, "market_overview": 3}, ["market_indices", "overview"]),
        ("market_recap", {"market_indices", "market_overview"}, 6,
         {"market_indices": 4, "market_overview": 3}, ["market_indices"]),
    ]
    for index, (intent, kinds, budget, costs, expected_calls) in enumerate(scenarios):
        scope = (Scope.whole_corpus(source_policy=source_policy) if intent == "market_recap" else
                 replace(Scope.company_only("600519", "Synthetic Company"), source_policy=source_policy))
        plan = build_market_plan(intent, scope, kinds, budget, step_costs=costs)
        state = _state(mode=plan.source_mode, budget=budget)
        state.update({"scope": scope.to_dict(), "market_intent": intent,
                      "source_mode": plan.source_mode, "market_plan": _plan_data(plan),
                      "market_plan_budget": budget,
                      "tool_policy": ToolPolicy("realtime_market", max_calls=budget,
                                                 source_policy=source_policy).to_dict()})
        calls = []
        with SqliteSaver.from_conn_string(str(tmp_path / f"market-contract-{index}.sqlite3")) as saver:
            graph = build_market_graph(checkpointer=saver, services={
                "market_step_executor": lambda step, _state: calls.append(step["id"]) or {
                    "status": "success", "source_calls": costs.get(step["kind"], 1),
                    "payload": {"synthetic": True},
                },
                "available_market_kinds": kinds, "market_step_costs": costs,
                "market_plan_max_calls": budget,
            })
            result = graph.invoke(state, config={"configurable": {"thread_id": f"market-contract-{index}"}})

        assert result["route"] == "market_graph"
        assert calls == expected_calls


def test_market_graph_resume_after_source_checkpoint_does_not_replay_step(tmp_path):
    calls = []

    def execute_step(step, state):
        calls.append(step["id"])
        return {"status": "success", "payload": {"synthetic": True}, "source_calls": 1}

    db = tmp_path / "market-resume.sqlite3"
    store = GraphCheckpointStore.open(db)
    graph = build_market_graph(
        checkpointer=store.checkpointer,
        services={"market_step_executor": execute_step, "available_market_kinds": {"market_quote"}},
    )
    config = {"configurable": {"thread_id": "market-resume-thread-1"}}
    stream = graph.stream(_state(), config=config, stream_mode="updates", durability="sync")
    for update in stream:
        if "execute_market_step" in update:
            break
    stream.close()
    checkpoint = graph.get_state(config)
    assert checkpoint.values["market_step_index"] == 1
    assert checkpoint.values["budget"]["source_calls"] == 1
    store.close()

    restarted_store = GraphCheckpointStore.open(db)
    restarted_graph = build_market_graph(
        checkpointer=restarted_store.checkpointer,
        services={"market_step_executor": execute_step, "available_market_kinds": {"market_quote"}},
    )
    resumed = restarted_graph.stream(None, config=config, stream_mode="updates", durability="sync")
    list(resumed)
    resumed.close()
    final_state = restarted_graph.get_state(config).values
    restarted_store.close()

    assert calls == ["market_quote"]
    assert final_state["market_step_index"] == 1
    assert final_state["market_step_results"][0]["status"] == "success"


def test_market_graph_resume_before_first_source_uses_frozen_budget_once(tmp_path):
    db = tmp_path / "market-before-source.sqlite3"
    calls = []
    services = {
        "available_market_kinds": {"market_quote"},
        "market_step_executor": lambda _step, _state: calls.append("source") or {
            "status": "success", "source_calls": 1, "payload": {"synthetic": True},
        },
    }
    store = GraphCheckpointStore.open(db)
    graph = build_market_graph(checkpointer=store.checkpointer, services=services)
    config = {"configurable": {"thread_id": "market-before-source-thread-1"}}
    stream = graph.stream(_state(), config=config, stream_mode="updates", durability="sync")
    for update in stream:
        if "validate_market" in update:
            break
    stream.close()
    checkpoint = graph.get_state(config)
    assert checkpoint.values["market_step_index"] == 0
    assert checkpoint.values["budget"]["source_calls"] == 0
    assert calls == []
    store.close()

    restarted = GraphCheckpointStore.open(db)
    resumed_graph = build_market_graph(checkpointer=restarted.checkpointer, services=services)
    resumed = resumed_graph.stream(None, config=config, stream_mode="updates", durability="sync")
    list(resumed)
    resumed.close()
    final_state = resumed_graph.get_state(config).values
    restarted.close()

    assert calls == ["source"]
    assert final_state["budget"]["source_calls"] == 1
    assert final_state["market_step_index"] == 1


def test_market_graph_resume_after_synthesis_does_not_call_answer_model_twice(tmp_path):
    db = tmp_path / "market-answer-resume.sqlite3"
    calls = []
    source = SourceResult(
        "source-answer-resume-1", "tencent", "quote", "market", "success",
        as_of="2026-10-28", payload=({"symbol": "600519", "price": 123.4},),
        request_context={"symbol": "600519"},
    )
    services = {
        "available_market_kinds": {"market_quote"},
        "market_step_executor": lambda _step, _state: calls.append("source") or {
            "status": "success", "source_calls": 1,
            "sources": [source_result_to_state(source)],
        },
        "market_synthesizer": lambda _state: calls.append("synthesis") or {
            "answer": "Synthetic quote retrieved.", "market_claims": [],
            "market_draft_error": "", "model": "synthetic",
        },
        "market_verifier": lambda _state: calls.append("verify") or {
            "answer_status": "completed",
            "verification_report": {"status": "passed", "issues": [], "supported_fact_ids": []},
        },
    }
    store = GraphCheckpointStore.open(db)
    graph = build_market_graph(checkpointer=store.checkpointer, services=services)
    config = {"configurable": {"thread_id": "market-answer-resume-thread-1"}}
    stream = graph.stream(_state(), config=config, stream_mode="updates", durability="sync")
    for update in stream:
        if "synthesize_market" in update:
            break
    stream.close()
    assert calls == ["source", "synthesis"]
    store.close()

    restarted = GraphCheckpointStore.open(db)
    resumed_graph = build_market_graph(checkpointer=restarted.checkpointer, services=services)
    resumed = resumed_graph.stream(None, config=config, stream_mode="updates", durability="sync")
    list(resumed)
    resumed.close()
    final_state = resumed_graph.get_state(config).values
    restarted.close()

    assert calls == ["source", "synthesis", "verify"]
    assert final_state["market_draft"]["answer"] == "Synthetic quote retrieved."
    assert final_state["answer_status"] == "completed"
    assert final_state["budget"]["model_calls"] == 1


def test_market_graph_does_not_exceed_physical_source_budget(tmp_path):
    calls = []

    def over_budget(step, state):
        calls.append(step["id"])
        return {"status": "success", "payload": {"synthetic": True}, "source_calls": 2}

    with SqliteSaver.from_conn_string(str(tmp_path / "market-budget.sqlite3")) as saver:
        graph = build_market_graph(
            checkpointer=saver,
            services={"market_step_executor": over_budget, "available_market_kinds": {"market_quote"}},
        )
        result = graph.invoke(
            _state(budget=1), config={"configurable": {"thread_id": "market-budget-thread-1"}},
        )

    assert calls == ["market_quote"]
    assert result["budget"]["source_calls"] == 0
    assert result["market_step_results"][0]["status"] == "failed"
    assert result["market_step_results"][0]["result"] == {}


def test_market_graph_rejects_unfrozen_or_unauthorized_market_route_before_source_call(tmp_path):
    calls = []
    state = _state(mode="general_web")
    with SqliteSaver.from_conn_string(str(tmp_path / "market-blocked.sqlite3")) as saver:
        graph = build_market_graph(
            checkpointer=saver,
            services={
                "market_step_executor": lambda step, current: calls.append(step["id"]),
                "available_market_kinds": {"market_quote"},
            },
        )
        result = graph.invoke(
            state, config={"configurable": {"thread_id": "market-blocked-thread-1"}},
        )

    assert result["route"] == "blocked"
    assert result["market_step_results"] == []
    assert calls == []


def test_market_graph_rejects_plan_that_escapes_authorized_market_kinds(tmp_path):
    calls = []
    state = _state()
    state["market_plan"]["steps"].insert(1, {
        "id": "web", "kind": "web_search", "required": False, "depends_on": ["quote"],
    })
    with SqliteSaver.from_conn_string(str(tmp_path / "market-plan-blocked.sqlite3")) as saver:
        graph = build_market_graph(
            checkpointer=saver,
            services={
                "market_step_executor": lambda step, current: calls.append(step["id"]),
                "available_market_kinds": {"market_quote"},
            },
        )
        result = graph.invoke(
            state, config={"configurable": {"thread_id": "market-plan-blocked-thread-1"}},
        )

    assert result["route"] == "blocked"
    assert result["market_error_code"] == "market_route_blocked"
    assert calls == []
