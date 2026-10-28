from dataclasses import replace

import pytest
from langgraph.checkpoint.sqlite import SqliteSaver
from langchain_core.language_models.fake_chat_models import FakeListChatModel

from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.agent_graph.builder import build_general_chat_graph, build_routing_graph
from webapp.agent_graph.routing import resolve_agent_route
from webapp.agent_graph.runtime import AgentGraphRuntime


def _scope(*, local_pdf=True, web=False):
    return replace(
        Scope.company_only("600519", "Synthetic Company", ("report-synthetic-1",)),
        source_policy=SourcePolicy(local_pdf=local_pdf, web=web),
    )


def _policy(intent, tools=()):
    return ToolPolicy(
        intent=intent, allowed_tools=tuple(tools), max_calls=2, max_rounds=2,
        source_policy=SourcePolicy(web="web_search" in tools),
    )


@pytest.mark.parametrize(("decision", "policy", "scope", "source_mode", "expected"), [
    (IntentDecision("report_fact", "low", False), _policy("report_fact"), _scope(),
     "general_knowledge", "direct_knowledge"),
    (IntentDecision("report_fact", "high", True), _policy("report_fact"), _scope(),
     "local_evidence", "local_rag"),
    (IntentDecision("event_attribution", "high", False, needs_web=True),
     _policy("event_attribution", ("web_search",)), _scope(local_pdf=False, web=True),
     "general_web", "general_web"),
    (IntentDecision("realtime_market", "high", False, needs_market_data=True),
     ToolPolicy(intent="realtime_market", max_calls=1,
                source_policy=SourcePolicy(local_pdf=False, market_data=True)),
     replace(_scope(local_pdf=False), source_policy=SourcePolicy(local_pdf=False, market_data=True)),
     "external_market", "market_graph"),
    (IntentDecision("research_task", "high", True, needs_web=True),
     _policy("research_task", ("web_search",)), _scope(web=True), "mixed", "legacy_research"),
])
def test_frozen_contract_routes_to_exact_single_path(decision, policy, scope, source_mode, expected):
    assert resolve_agent_route(
        intent_decision=decision.to_dict(),
        tool_policy=policy.to_dict(),
        scope=scope.to_dict(),
        source_mode=source_mode,
    ) == expected


def test_market_route_requires_frozen_market_authority_and_market_source_mode():
    decision = IntentDecision("realtime_market", "high", False, True)
    policy = ToolPolicy(
        intent="realtime_market", allowed_tools=(), max_calls=1,
        source_policy=SourcePolicy(local_pdf=False, market_data=True),
    )
    scope = replace(_scope(local_pdf=False), source_policy=SourcePolicy(local_pdf=False, market_data=True))

    assert resolve_agent_route(
        intent_decision=decision.to_dict(), tool_policy=policy.to_dict(),
        scope=scope.to_dict(), source_mode="external_market",
    ) == "market_graph"
    assert resolve_agent_route(
        intent_decision=decision.to_dict(), tool_policy=policy.to_dict(),
        scope=scope.to_dict(), source_mode="market_recap",
    ) == "market_graph"
    assert resolve_agent_route(
        intent_decision=decision.to_dict(), tool_policy=policy.to_dict(),
        scope=scope.to_dict(), source_mode="general_web",
    ) == "blocked"
    assert resolve_agent_route(
        intent_decision=decision.to_dict(), tool_policy=_policy("realtime_market"),
        scope=scope.to_dict(), source_mode="external_market",
    ) == "blocked"


def test_mixed_rag_and_web_authority_fails_closed_until_both_sources_are_in_graph():
    decision = IntentDecision("event_attribution", "high", True, False, True)
    policy = ToolPolicy(
        intent="event_attribution", allowed_tools=("web_search", "local_rag"), max_calls=2,
        source_policy=SourcePolicy(local_pdf=True, web=True),
    )
    scope = _scope(local_pdf=True, web=True)

    assert resolve_agent_route(
        intent_decision=decision.to_dict(), tool_policy=policy.to_dict(),
        scope=scope.to_dict(), source_mode="mixed",
    ) == "blocked"


def test_missing_scope_is_clarification_before_any_source_route():
    assert resolve_agent_route(
        intent_decision=IntentDecision("report_fact").to_dict(),
        tool_policy=_policy("report_fact").to_dict(),
        scope=None,
        source_mode="local_evidence",
    ) == "clarification"


@pytest.mark.parametrize(("decision", "policy", "scope", "source_mode"), [
    (IntentDecision("event_attribution", "high", False, needs_web=True),
     _policy("event_attribution"), _scope(local_pdf=False, web=True), "general_web"),
    (IntentDecision("report_fact", "high", True), _policy("report_fact"),
     _scope(local_pdf=False), "local_evidence"),
    (IntentDecision("report_fact", "low", False), _policy("report_fact"), _scope(), "mixed"),
])
def test_route_fails_closed_when_source_authority_or_mode_does_not_match(decision, policy, scope, source_mode):
    assert resolve_agent_route(
        intent_decision=decision.to_dict(),
        tool_policy=policy.to_dict(),
        scope=scope.to_dict(),
        source_mode=source_mode,
    ) == "blocked"


def test_invalid_or_unknown_route_inputs_fail_closed():
    assert resolve_agent_route(
        intent_decision={"intent": "web_admin"}, tool_policy={}, scope={}, source_mode="general_web",
    ) == "blocked"


def test_routing_graph_reaches_clarification_without_scope_and_never_retrieves(tmp_path):
    decision = IntentDecision("report_fact", "high", True)
    policy = ToolPolicy(intent="report_fact", allowed_tools=("local_rag",), max_calls=1)
    with SqliteSaver.from_conn_string(str(tmp_path / "routing.sqlite3")) as saver:
        graph = build_routing_graph(checkpointer=saver)
        result = graph.invoke({
            "state_version": 1, "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
            "question": "SYNTHETIC: request without a resolved company",
            "scope": None, "intent_decision": decision.to_dict(), "tool_policy": policy.to_dict(),
            "source_mode": "local_evidence",
            "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 1, "max_source_calls": 1},
            "stage": "planning", "events": [],
        }, config={"configurable": {"thread_id": "routing-synthetic-1"}})

    assert result["route"] == "clarification"
    assert result["scope"] is None


def _graph_input(scope, decision, policy, source_mode, **fields):
    return {
        "state_version": 1, "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
        "question": "SYNTHETIC: explain diversification as a general concept",
        "scope": scope.to_dict() if scope is not None else None,
        "intent_decision": decision.to_dict(), "tool_policy": policy.to_dict(),
        "source_mode": source_mode,
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 2, "max_source_calls": 0},
        "stage": "planning", "events": [], **fields,
    }


def test_general_chat_graph_keeps_unimplemented_market_path_fail_closed(tmp_path):
    scope = replace(_scope(local_pdf=False), source_policy=SourcePolicy(local_pdf=False, market_data=True))
    decision = IntentDecision("realtime_market", "high", False, True)
    policy = ToolPolicy(
        intent="realtime_market", max_calls=1,
        source_policy=SourcePolicy(local_pdf=False, market_data=True),
    )
    state = _graph_input(scope, decision, policy, "external_market")
    model = FakeListChatModel(responses=[])
    with SqliteSaver.from_conn_string(str(tmp_path / "market-fail-closed.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={})
        result = graph.invoke(state, config={"configurable": {"thread_id": "market-fail-closed-1"}})

    assert result["route"] == "market_graph"
    assert result["answer_error_code"] == "route_not_migrated"
    assert result.get("answer_run") is None
    assert result["budget"]["model_calls"] == 0


def test_general_chat_graph_direct_knowledge_finalizes_without_retrieval(tmp_path):
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    decision = IntentDecision("report_fact", "low", False)
    policy = ToolPolicy(intent="report_fact", max_calls=0, max_rounds=0,
                        source_policy=SourcePolicy(local_pdf=False))
    model = FakeListChatModel(responses=["Diversification spreads exposure across assets; it cannot eliminate all risk."])
    with SqliteSaver.from_conn_string(str(tmp_path / "direct.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={})
        result = graph.invoke(
            _graph_input(scope, decision, policy, "general_knowledge"),
            config={"configurable": {"thread_id": "direct-synthetic-1"}},
        )

    run = result["answer_run"]
    assert result["route"] == "direct_knowledge"
    assert result["stage"] == "terminal"
    assert run["status"] == "completed"
    assert run["knowledge_basis"] == "model_knowledge_unretrieved"
    assert run["artifacts"] == [] and run["facts"] == []
    assert run["content"].startswith("Diversification")
    assert result["budget"]["model_calls"] == 1


def test_general_chat_runtime_projects_model_delta_and_terminal_answer(tmp_path):
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    decision = IntentDecision("report_fact", "low", False)
    policy = ToolPolicy(intent="report_fact", max_calls=0, max_rounds=0,
                        source_policy=SourcePolicy(local_pdf=False))
    model = FakeListChatModel(responses=["Synthetic streamed answer."])
    state = _graph_input(scope, decision, policy, "general_knowledge")
    with SqliteSaver.from_conn_string(str(tmp_path / "runtime.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={})
        events = list(AgentGraphRuntime(graph).stream(state, run_id="run-synthetic-1"))

    names = [event["event"] for event in events]
    assert "delta" in names
    assert names[-1] == "done"
    assert events[-1]["data"]["answer"] == "Synthetic streamed answer."
    assert all("answer_run" not in event["data"] for event in events)


def test_general_chat_graph_refuses_direct_answer_when_model_budget_is_exhausted(tmp_path):
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    decision = IntentDecision("report_fact", "low", False)
    policy = ToolPolicy(intent="report_fact", max_calls=0, max_rounds=0,
                        source_policy=SourcePolicy(local_pdf=False))
    model = FakeListChatModel(responses=[])
    state = _graph_input(scope, decision, policy, "general_knowledge")
    state["budget"]["max_model_calls"] = 0
    with SqliteSaver.from_conn_string(str(tmp_path / "budget.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={})
        result = graph.invoke(state, config={"configurable": {"thread_id": "budget-synthetic-1"}})

    assert result.get("answer_run") is None
    assert result["answer_error_code"] == "answer_generation_failed"
    assert result["budget"]["model_calls"] == 0


def test_general_chat_graph_clarification_emits_existing_contract_without_model_call(tmp_path):
    decision = IntentDecision("report_fact", "high", True)
    policy = ToolPolicy(intent="report_fact", allowed_tools=("local_rag",), max_calls=1)
    model = FakeListChatModel(responses=[])
    state = _graph_input(
        None, decision, policy, "local_evidence",
        clarification_message="请明确公司名称后再查询。", clarification_options=["Synthetic Co"],
    )
    with SqliteSaver.from_conn_string(str(tmp_path / "clarification.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={})
        chunks = list(graph.stream(
            state, config={"configurable": {"thread_id": "clarification-synthetic-1"}},
            stream_mode=["custom", "values"],
        ))

    final = [payload for mode, payload in chunks if mode == "values"][-1]
    events = [payload for mode, payload in chunks if mode == "custom"]
    assert final["route"] == "clarification"
    assert final["stage"] == "terminal"
    assert any(event["event"] == "clarification" for event in events)
    assert any(event["event"] == "done" for event in events)
