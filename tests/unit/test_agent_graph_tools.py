from dataclasses import replace

from langgraph.checkpoint.sqlite import SqliteSaver
from langchain_core.messages import AIMessage, ToolMessage

from webapp.agent_graph.builder import build_general_chat_graph, build_tool_agent_graph
from webapp.agent_graph.runtime import AgentGraphRuntime
from webapp.agent_graph.tools import ControlledToolRegistry, ToolSpec
from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from financial_report_fetcher.rag.qa import RagQA
from webapp.source_runtime import CallBudget, SourceCall, SourceResult, SourceRuntime


def _spec(name="web_search", category="web", execute=None):
    return ToolSpec(
        name=name,
        description="Synthetic external search",
        provider="synthetic",
        operation=name,
        category=category,
        parameters={
            "type": "object",
            "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 80}},
            "required": ["query"],
            "additionalProperties": False,
        },
        execute=execute or (lambda args: SourceResult(
            "untrusted", "x", name, category, "success", content="SYNTHETIC: " + args["query"],
        )),
    )


def _runtime(*, calls=1, authorize=None):
    return SourceRuntime(
        scope=Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True)),
        budget=CallBudget(total=calls, market=0, web=calls),
        authorize=authorize or (lambda _call: True),
    )


def _policy(tools=("web_search",)):
    return ToolPolicy(
        intent="event_attribution", allowed_tools=tuple(tools), max_calls=3, max_rounds=2,
        source_policy=SourcePolicy(local_pdf=False, web=True),
    )


def test_model_schemas_are_intersection_of_policy_and_available_tools():
    registry = ControlledToolRegistry(
        policy=_policy(("web_search", "market_quote")),
        available_specs=[_spec(), _spec("market_quote", "market")],
        source_runtime=_runtime(),
    )

    assert [item["function"]["name"] for item in registry.model_tools] == ["web_search"]


def test_tool_call_validates_schema_and_policy_before_source_runtime():
    invocations = []
    spec = _spec(execute=lambda args: invocations.append(args) or SourceResult(
        "untrusted", "x", "web_search", "web", "success", content="Synthetic result",
    ))
    runtime = _runtime()
    registry = ControlledToolRegistry(policy=_policy(), available_specs=[spec], source_runtime=runtime)

    invalid = registry.execute("web_search", {"query": "", "admin": True})
    unknown = registry.execute("market_quote", {"symbol": "600519"})

    assert invalid.error_code == "invalid_arguments"
    assert unknown.error_code == "not_authorized"
    assert invocations == []
    assert runtime.budget.snapshot()["web"] == 0


def test_tool_execution_uses_source_runtime_budget_and_idempotency():
    invocations = []
    spec = _spec(execute=lambda args: invocations.append(args) or SourceResult(
        "untrusted", "x", "web_search", "web", "success", content="SYNTHETIC: result",
    ))
    runtime = _runtime(calls=1)
    registry = ControlledToolRegistry(policy=_policy(), available_specs=[spec], source_runtime=runtime)

    first = registry.execute("web_search", {"query": "SYNTHETIC: earnings news"})
    second = registry.execute("web_search", {"query": "SYNTHETIC: earnings news"})

    assert first.source_result is not None
    assert second.source_result is first.source_result
    assert len(invocations) == 1
    assert runtime.budget.snapshot() == {"total": 1, "market": 0, "web": 1}


class FakeGraphModel:
    def __init__(self, responses):
        self.responses = list(responses)
        self.visible_tool_names = []
        self.calls = []

    def bind_tools(self, tools):
        self.visible_tool_names.append([item["function"]["name"] for item in tools])
        return self

    def invoke(self, messages):
        self.calls.append(messages)
        return self.responses.pop(0)


def _graph_state(policy):
    return {
        "state_version": 1, "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
        "question": "SYNTHETIC: find public news about the company",
        "scope": Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True)).to_dict(),
        "intent_decision": IntentDecision("event_attribution", "high", False, needs_web=True).to_dict(),
        "tool_policy": policy.to_dict(), "source_mode": "general_web", "route": "general_web",
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 4, "max_source_calls": 1},
        "stage": "running", "events": [],
    }


def test_general_chat_graph_runs_authorized_web_tool_and_persists_normalized_evidence(tmp_path):
    published = [{"url": "https://example.test/news", "title": "Synthetic notice",
                  "content": "A synthetic public notice was released.", "published_at": "2026-10-27"}]
    spec = _spec(execute=lambda _args: SourceResult(
        "untrusted", "web", "web_search", "web", "success",
        content='{"source":"synthetic"}', as_of="2026-10-27T10:00:00+08:00",
        fetched_at="2026-10-27T10:00:01+08:00", payload=tuple(published),
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True))
    policy = _policy()
    runtime = SourceRuntime(scope, CallBudget(total=1, market=0, web=1), lambda _call: True)
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=runtime)
    model = FakeGraphModel([
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {"query": "SYNTHETIC: notice"},
                                             "id": "web-call-1", "type": "tool_call"}]),
        AIMessage(content="Synthetic public notice information is available from the listed source.", tool_calls=[]),
    ])
    state = _graph_state(policy)
    with SqliteSaver.from_conn_string(str(tmp_path / "general-web.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={"tool_registry": registry})
        result = graph.invoke(state, config={"configurable": {"thread_id": "general-web-synthetic-1"}})

    run = result["answer_run"]
    assert result["route"] == "general_web"
    assert run["status"] == "completed"
    assert run["tool_artifacts"][0]["tool_name"] == "web_search"
    assert run["artifacts"][0]["url"] == "https://example.test/news"
    assert result["tool_calls_used"] == 1


def test_tool_agent_graph_executes_authorized_call_then_returns_to_agent(tmp_path, monkeypatch):
    monkeypatch.setattr(RagQA, "answer_stream", lambda *_args, **_kwargs: (_ for _ in ()).throw(
        AssertionError("LangGraph tool path must not call RagQA.answer_stream"),
    ))
    invocations = []
    spec = _spec(execute=lambda args: invocations.append(args) or SourceResult(
        "untrusted", "x", "web_search", "web", "success", content="SYNTHETIC: source result",
    ))
    runtime = _runtime(calls=1)
    policy = replace(_policy(), max_rounds=1)
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=runtime)
    model = FakeGraphModel([
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {"query": "SYNTHETIC: report news"},
                                             "id": "call-synthetic-1", "type": "tool_call"}]),
        AIMessage(content="Answer based on the synthetic source.", tool_calls=[]),
    ])
    with SqliteSaver.from_conn_string(str(tmp_path / "tool-agent.sqlite3")) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        result = graph.invoke(_graph_state(policy), config={"configurable": {"thread_id": "tool-agent-synthetic-1"}})

    assert result["candidate_answer"] == "Answer based on the synthetic source."
    assert result["tool_calls_used"] == 1
    assert result["tool_round"] == 1
    assert len(invocations) == 1
    assert model.visible_tool_names == [["web_search"]]
    assert len(model.calls) == 2
    assert isinstance(model.calls[-1][-1], ToolMessage)
    assert "SYNTHETIC: source result" in model.calls[-1][-1].content
    assert runtime.budget.snapshot()["web"] == 1
    assert result["budget"]["source_calls"] == 1


def test_tool_agent_graph_rejects_schema_invalid_arguments_without_source_call(tmp_path):
    invocations = []
    spec = _spec(execute=lambda args: invocations.append(args) or SourceResult(
        "x", "x", "web_search", "web", "success", content="should not execute",
    ))
    runtime = _runtime(calls=1)
    policy = _policy()
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=runtime)
    model = FakeGraphModel([
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {"query": "", "admin": True},
                                             "id": "call-invalid-1", "type": "tool_call"}]),
        AIMessage(content="The source request was rejected.", tool_calls=[]),
    ])
    with SqliteSaver.from_conn_string(str(tmp_path / "invalid-tool.sqlite3")) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        result = graph.invoke(_graph_state(policy), config={"configurable": {"thread_id": "invalid-tool-synthetic-1"}})

    assert result["candidate_answer"] == "The source request was rejected."
    assert invocations == []
    assert runtime.budget.snapshot()["web"] == 0
    assert result["budget"]["source_calls"] == 0


def test_tool_agent_runtime_projects_tool_names_without_raw_arguments_or_results(tmp_path):
    spec = _spec()
    policy = replace(_policy(), max_rounds=1)
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=_runtime(calls=1))
    model = FakeGraphModel([
        AIMessage(content="", tool_calls=[{"name": "web_search", "args": {"query": "SYNTHETIC: private query"},
                                             "id": "call-projection-1", "type": "tool_call"}]),
        AIMessage(content="Synthetic final.", tool_calls=[]),
    ])
    with SqliteSaver.from_conn_string(str(tmp_path / "tool-events.sqlite3")) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        events = list(AgentGraphRuntime(graph).stream(
            _graph_state(policy), run_id="run-synthetic-1",
        ))

    names = [event["event"] for event in events]
    assert "tool_call" in names and "tool_result" in names
    assert "private query" not in str(events)
    assert "SYNTHETIC: source result" not in str(events)
    assert events[names.index("tool_call")]["data"] == {"tool": "web_search", "run_id": "run-synthetic-1"}


def test_tool_agent_graph_reuses_source_runtime_result_for_repeated_calls(tmp_path):
    invocations = []
    spec = _spec(execute=lambda args: invocations.append(args) or SourceResult(
        "x", "x", "web_search", "web", "success", content="SYNTHETIC: stable result",
    ))
    runtime = _runtime(calls=1)
    policy = _policy()
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=runtime)
    response = lambda call_id: AIMessage(content="", tool_calls=[{
        "name": "web_search", "args": {"query": "SYNTHETIC: repeated query"},
        "id": call_id, "type": "tool_call",
    }])
    model = FakeGraphModel([response("call-repeat-1"), response("call-repeat-2"),
                            AIMessage(content="Final synthetic answer.", tool_calls=[])])
    with SqliteSaver.from_conn_string(str(tmp_path / "repeat-tool.sqlite3")) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        result = graph.invoke(_graph_state(policy), config={"configurable": {"thread_id": "repeat-tool-synthetic-1"}})

    assert result["tool_calls_used"] == 2
    assert result["tool_round"] == 2
    assert len(invocations) == 1
    assert runtime.budget.snapshot()["web"] == 1
    assert result["budget"]["source_calls"] == 1


def test_runtime_managed_tool_preserves_provider_source_runtime_accounting():
    runtime = _runtime(calls=2)
    calls = []
    def execute(args):
        source_call = SourceCall("deepseek_search", "web_search", "web", args)
        return runtime.call(source_call, lambda: calls.append(args) or SourceResult(
            "raw", "deepseek_search", "web_search", "web", "partial",
            content="SYNTHETIC: provider fallback result", fetched_at="2026-10-27T10:00:00+08:00",
        ))
    spec = ToolSpec(
        name="web_search", description="Synthetic managed search", provider="web",
        operation="web_search", category="web", parameters={
            "type": "object", "properties": {"query": {"type": "string", "minLength": 1}},
            "required": ["query"], "additionalProperties": False,
        }, execute=execute, runtime_managed=True,
    )
    registry = ControlledToolRegistry(policy=_policy(), available_specs=[spec], source_runtime=runtime)

    result = registry.execute("web_search", {"query": "SYNTHETIC: managed"})

    assert result.source_result is not None
    assert result.source_result.provider == "deepseek_search"
    assert result.source_result.call_id
    assert len(calls) == 1
    assert runtime.budget.snapshot() == {"total": 1, "market": 0, "web": 1}


def test_source_runtime_scope_and_budget_fail_closed_without_calling_tool():
    invocations = []
    runtime = _runtime(calls=0, authorize=lambda call: call.arguments.get("symbol") == "600519")
    spec = ToolSpec(
        name="market_quote", description="Synthetic quote", provider="synthetic", operation="quote",
        category="market", parameters={"type": "object", "properties": {
            "symbol": {"type": "string", "minLength": 6, "maxLength": 6}}, "required": ["symbol"],
            "additionalProperties": False},
        execute=lambda args: invocations.append(args) or SourceResult(
            "x", "x", "quote", "market", "success", content="SYNTHETIC: quote",
        ),
    )
    policy = ToolPolicy(
        intent="realtime_market", allowed_tools=("market_quote",), max_calls=1,
        source_policy=SourcePolicy(local_pdf=False, market_data=True),
    )
    registry = ControlledToolRegistry(policy=policy, available_specs=[spec], source_runtime=runtime)

    result = registry.execute("market_quote", {"symbol": "600519"})

    assert result.error_code == "budget_exhausted"
    assert invocations == []


def test_tool_protocol_text_is_regenerated_as_prose_without_running_hidden_calls(tmp_path):
    policy = _policy()
    registry = ControlledToolRegistry(policy=policy, available_specs=[_spec()], source_runtime=_runtime())
    model = FakeGraphModel([
        AIMessage(content='<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name="web_search">hidden</｜｜DSML｜｜ invoke>'),
        AIMessage(content='缺少已核实公司数据，仅能解释现金回款与利润差异的机制。'),
    ])
    with SqliteSaver.from_conn_string(str(tmp_path / 'protocol.sqlite3')) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        result = graph.invoke(_graph_state(policy), config={'configurable': {'thread_id': 'protocol-recovery'}})
    assert len(model.calls) == 2
    assert result['budget']['model_calls'] == 2
    assert not result.get('tool_calls_used')
    assert 'DSML' not in result['candidate_answer']
    assert '现金回款' in result['candidate_answer']


def test_repeated_tool_protocol_text_fails_without_exposing_it(tmp_path):
    policy = _policy()
    registry = ControlledToolRegistry(policy=policy, available_specs=[_spec()], source_runtime=_runtime())
    model = FakeGraphModel([AIMessage(content='<｜｜DSML｜｜ calls>') for _ in range(2)])
    with SqliteSaver.from_conn_string(str(tmp_path / 'protocol-repeat.sqlite3')) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services={'tool_registry': registry})
        result = graph.invoke(_graph_state(policy), config={'configurable': {'thread_id': 'protocol-repeat'}})
    assert len(model.calls) == 2
    assert 'DSML' not in (result.get('candidate_answer') or '')
    assert not result.get('answer_run')
    assert result['answer_error_code'] == 'answer_generation_failed'


def test_protocol_recovery_respects_exhausted_model_budget(tmp_path):
    policy = _policy()
    registry = ControlledToolRegistry(policy=policy, available_specs=[_spec()], source_runtime=_runtime())
    model = FakeGraphModel([AIMessage(content=[{'type': 'text', 'text': '<｜｜DSML｜｜ calls>'}])])
    state = _graph_state(policy)
    state['budget']['max_model_calls'] = 1
    with SqliteSaver.from_conn_string(str(tmp_path / 'protocol-budget.sqlite3')) as saver:
        graph = build_tool_agent_graph(checkpointer=saver, model=model, tool_registry=registry)
        result = graph.invoke(state, config={'configurable': {'thread_id': 'protocol-budget'}})
    assert len(model.calls) == result['budget']['model_calls'] == 1
    assert not result.get('candidate_answer')
    assert result['answer_error_code'] == 'answer_generation_failed'
