import pytest

from webapp.agent_graph.nodes.intake import prepare_agent_graph_state
from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy


def _contracts():
    scope = Scope.company_only("600519", "Synthetic Company", ("report-synthetic-1",))
    intent = IntentDecision("report_fact", "high", True)
    policy = ToolPolicy(intent="report_fact", allowed_tools=("local_rag",), max_calls=1)
    return scope, intent, policy


def test_intake_serializes_only_frozen_server_contracts():
    scope, intent, policy = _contracts()
    state = prepare_agent_graph_state(
        session_id="session-synthetic-1", run_id="run-synthetic-1",
        question="SYNTHETIC: summarize this report",
        scope=scope, intent_decision=intent, tool_policy=policy,
        source_mode="local_evidence",
        budget={"model_calls": 0, "source_calls": 0, "max_model_calls": 2, "max_source_calls": 1},
        priority_report_id="report-synthetic-1",
    )

    assert state["scope"] == scope.to_dict()
    assert state["intent_decision"] == intent.to_dict()
    assert state["tool_policy"] == policy.to_dict()
    assert state["priority_report_id"] == "report-synthetic-1"
    assert state["route"] is None
    assert state["stage"] == "created"


@pytest.mark.parametrize("override,match", [
    ({"tool_policy": ToolPolicy("event_attribution")}, "intent"),
    ({"priority_report_id": "report-out-of-scope"}, "scope"),
    ({"source_mode": "model_selected_admin_mode"}, "source_mode"),
    ({"intent_decision": {"intent": "unrecognized"}}, "intent"),
])
def test_intake_rejects_mismatched_or_untrusted_frozen_contracts(override, match):
    scope, intent, policy = _contracts()
    args = {
        "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
        "question": "SYNTHETIC: test frozen context",
        "scope": scope, "intent_decision": intent, "tool_policy": policy,
        "source_mode": "local_evidence",
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 2, "max_source_calls": 1},
    }
    args.update(override)

    with pytest.raises(ValueError, match=match):
        prepare_agent_graph_state(**args)


def test_intake_allows_precomputed_clarification_without_assigning_a_scope():
    state = prepare_agent_graph_state(
        session_id="session-synthetic-1", run_id="run-synthetic-1",
        question="SYNTHETIC: identify this company",
        scope=None,
        intent_decision=IntentDecision("report_fact", "high", True),
        tool_policy=ToolPolicy("report_fact", allowed_tools=("local_rag",), max_calls=1),
        source_mode="local_evidence",
        budget={"model_calls": 0, "source_calls": 0, "max_model_calls": 2, "max_source_calls": 1},
        clarification_message="请明确公司名称。", clarification_options=["Synthetic Co"],
    )

    assert state["scope"] is None
    assert state["clarification_message"] == "请明确公司名称。"
