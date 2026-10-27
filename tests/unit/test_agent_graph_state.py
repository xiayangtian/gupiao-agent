import copy

import pytest

from webapp.chat_models import AnswerRun, IntentDecision, Scope, ToolPolicy
from webapp.agent_graph.state import checkpoint_projection, validate_graph_input


def _valid_state():
    decision = IntentDecision(intent="report_fact", confidence="high").to_dict()
    policy = ToolPolicy(intent="report_fact", allowed_tools=("local_rag",), max_calls=2).to_dict()
    return {
        "state_version": 1,
        "session_id": "session-synthetic-1",
        "run_id": "run-synthetic-1",
        "question": "SYNTHETIC: summarize the latest filing",
        "scope": Scope.company_only("600519", "Synthetic Company", ("report-synthetic-1",)).to_dict(),
        "intent_decision": decision,
        "tool_policy": policy,
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 4, "max_source_calls": 2},
        "stage": "created",
        "events": [],
        "answer_run": None,
    }


def test_valid_state_round_trips_frozen_scope_and_policy():
    state = validate_graph_input(_valid_state())

    assert state["scope"]["companies"] == [{"code": "600519", "name": "Synthetic Company"}]
    assert state["tool_policy"]["allowed_tools"] == ["local_rag"]
    assert state["intent_decision"]["intent"] == "report_fact"
    assert checkpoint_projection(state) == state


@pytest.mark.parametrize("mutation,match", [
    (lambda state: state.pop("run_id"), "run_id"),
    (lambda state: state.update(state_version=2), "state_version"),
    (lambda state: state.update(untrusted_extra="value"), "unsupported"),
    (lambda state: state["scope"].update(unknown="value"), "scope"),
    (lambda state: state.update(budget={"source_calls": -1}), "budget"),
    (lambda state: state["tool_policy"].update(intent="company_trend"), "tool policy"),
    (lambda state: state["intent_decision"].update(confidence="certain"), "intent decision"),
    (lambda state: state.update(api_key="secret"), "unsupported"),
    (lambda state: state["events"].append({"type": "tool_result", "data": {"document_text": "x" * 60_000}}), "document"),
    (lambda state: state["events"].append({"type": "debug", "data": {"authorization": "Bearer synthetic-token"}}), "sensitive"),
])
def test_state_rejects_invalid_or_unbounded_checkpoint_data(mutation, match):
    raw = _valid_state()
    mutation(raw)

    with pytest.raises(ValueError, match=match):
        validate_graph_input(raw)


def test_checkpoint_projection_returns_detached_json_data():
    state = validate_graph_input(_valid_state())
    projected = checkpoint_projection(state)
    projected["budget"]["source_calls"] = 1

    assert state["budget"]["source_calls"] == 0
    assert projected == copy.deepcopy(projected)


def test_state_rejects_unknown_domain_intent_instead_of_defaulting():
    raw = _valid_state()
    raw["intent_decision"]["intent"] = "unknown_intent"

    with pytest.raises(ValueError, match="intent"):
        validate_graph_input(raw)


def test_answer_run_must_be_canonical_and_unknown_fields_are_rejected():
    raw = _valid_state()
    raw["answer_run"] = AnswerRun(content="synthetic answer", status="completed").to_dict()
    assert validate_graph_input(raw)["answer_run"]["content"] == "synthetic answer"

    raw["answer_run"]["prompt"] = "must not be checkpointed"
    with pytest.raises(ValueError, match="answer_run"):
        validate_graph_input(raw)


def test_question_cannot_smuggle_credentials_into_checkpoint_state():
    raw = _valid_state()
    raw["question"] = "SYNTHETIC: Bearer synthetic-token-value"

    with pytest.raises(ValueError, match="sensitive"):
        validate_graph_input(raw)
