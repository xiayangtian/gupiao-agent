import pytest
from langgraph.checkpoint.memory import InMemorySaver

from webapp.agent_graph.builder import build_agent_graph
from webapp.agent_graph.checkpoint_store import GraphCheckpointStore
from webapp.agent_graph.runtime import AgentGraphRuntime
from webapp.chat_models import IntentDecision, Scope, ToolPolicy


def _state(run_id="run-runtime-1"):
    decision = IntentDecision(intent="report_fact", confidence="high").to_dict()
    policy = ToolPolicy(intent="report_fact", allowed_tools=("local_rag",), max_calls=2).to_dict()
    return {
        "state_version": 1,
        "session_id": "session-runtime-1",
        "run_id": run_id,
        "question": "SYNTHETIC: graph runtime smoke test",
        "scope": Scope.company_only("600519", "Synthetic Company", ("report-synthetic-1",)).to_dict(),
        "intent_decision": decision,
        "tool_policy": policy,
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 4, "max_source_calls": 2},
        "stage": "created",
        "events": [],
        "answer_run": None,
    }


def test_runtime_streams_projected_events_and_uses_server_generated_thread_id(tmp_path):
    with GraphCheckpointStore.open(tmp_path / "runtime.sqlite3") as store:
        graph = build_agent_graph(checkpointer=store.checkpointer, model=None, services={})
        runtime = AgentGraphRuntime(graph)

        events = list(runtime.stream(_state(), run_id="run-runtime-1"))

        assert [event["event"] for event in events] == ["reasoning_stage", "done"]
        assert all(event["data"]["run_id"] == "run-runtime-1" for event in events)
        thread_id = runtime.thread_id_for_run("run-runtime-1")
        assert thread_id == runtime.thread_id_for_run("run-runtime-1")
        assert thread_id != "run-runtime-1"
        assert events[-1]["data"]["answer"] == "Synthetic LangGraph runtime completed."
        assert runtime.final_state("run-runtime-1")["stage"] == "terminal"


def test_runtime_rejects_run_id_mismatch_and_uncheckpointable_state(tmp_path):
    with GraphCheckpointStore.open(tmp_path / "runtime.sqlite3") as store:
        runtime = AgentGraphRuntime(build_agent_graph(checkpointer=store.checkpointer, model=None, services={}))

        with pytest.raises(ValueError, match="run_id"):
            list(runtime.stream(_state(), run_id="another-run"))
        raw = _state()
        raw["api_key"] = "must not reach the graph"
        with pytest.raises(ValueError, match="unsupported"):
            list(runtime.stream(raw, run_id="run-runtime-1"))


def test_builder_rejects_missing_or_in_memory_checkpointer():
    with pytest.raises(ValueError, match="checkpointer"):
        build_agent_graph(checkpointer=None, model=None, services={})
    with pytest.raises(ValueError, match="in-memory"):
        build_agent_graph(checkpointer=InMemorySaver(), model=None, services={})
