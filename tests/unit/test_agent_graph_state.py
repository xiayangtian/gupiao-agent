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


def test_older_graph_answer_run_without_new_assessment_fields_is_accepted():
    raw = _valid_state()
    raw["answer_run"] = AnswerRun(content="synthetic answer", status="completed").to_dict()
    raw["answer_run"].pop("analysis_assessment")
    raw["answer_run"].pop("inherited_from_run_ids")
    restored = validate_graph_input(raw)["answer_run"]
    assert restored["analysis_assessment"] is None
    assert restored["inherited_from_run_ids"] == []


def test_graph_accepts_assessment_only_with_usable_run_source():
    from financial_report_fetcher.analysis_judgment import parse_assessment
    from webapp.chat_models import ToolArtifact

    assessment = parse_assessment({
        "version": 1, "main_judgment": "市场分化", "support_ids": ["e1"],
        "primary_explanation": "", "alternatives": [], "counterevidence": [], "watch_conditions": [],
        "limitations": [], "confidence": "low", "confidence_reason": "来源有限",
    }, allowed_support_ids=frozenset({"e1"}))
    source = ToolArtifact(provider="market", tool_name="index", as_of="2026-11-17", status="success", source_id="e1")
    raw = _valid_state()
    raw["answer_run"] = AnswerRun(content="市场分化", status="partial", tool_artifacts=(source,),
                                   analysis_assessment=assessment).to_dict()
    assert validate_graph_input(raw)["answer_run"]["analysis_assessment"]["support_ids"] == ["e1"]
    raw["answer_run"]["tool_artifacts"] = []
    with pytest.raises(ValueError, match="support"):
        validate_graph_input(raw)


def test_question_cannot_smuggle_credentials_into_checkpoint_state():
    raw = _valid_state()
    raw["question"] = "SYNTHETIC: Bearer synthetic-token-value"

    with pytest.raises(ValueError, match="sensitive"):
        validate_graph_input(raw)


def test_state_accepts_market_graph_route_for_frozen_market_contract():
    raw = _valid_state()
    raw.update({
        "route": "market_graph",
        "source_mode": "external_market",
        "intent_decision": {
            "intent": "realtime_market", "confidence": "high", "needs_local_pdf": False,
            "needs_market_data": True, "needs_web": False, "comparison_periods": [],
        },
        "tool_policy": ToolPolicy(
            intent="realtime_market", max_calls=1,
        ).to_dict(),
    })

    assert validate_graph_input(raw)["route"] == "market_graph"


def test_market_plan_budget_is_checkpointed_and_strictly_bounded():
    raw = _valid_state()
    raw["market_plan_budget"] = 16
    assert checkpoint_projection(validate_graph_input(raw))["market_plan_budget"] == 16

    raw["market_plan_budget"] = True
    with pytest.raises(ValueError, match="market_plan_budget"):
        validate_graph_input(raw)


def test_state_accepts_bounded_route_and_retrieval_projection():
    raw = _valid_state()
    raw.update({
        "route": "local_rag",
        "retrieval_hits": [{
            "evidence_id": "evidence-synthetic-1", "report_id": "report-synthetic-1",
            "source": "local_pdf", "section": "Synthetic section", "page": 2,
            "text": "SYNTHETIC: selected passage",
        }],
        "retrieval_report_ids": ["report-synthetic-1"],
        "retrieval_degraded": False,
        "retrieval_context_status": "ready",
        "retrieval_error_code": "",
    })

    state = validate_graph_input(raw)

    assert state["route"] == "local_rag"
    assert state["retrieval_hits"][0]["text"] == "SYNTHETIC: selected passage"
    assert checkpoint_projection(state)["retrieval_report_ids"] == ["report-synthetic-1"]


@pytest.mark.parametrize("mutation,match", [
    (lambda state: state.update(route="unrestricted_web"), "route"),
    (lambda state: state.update(retrieval_hits=[{"document_text": "full pdf"}]), "retrieval hit"),
    (lambda state: state.update(retrieval_degraded="false"), "retrieval_degraded"),
    (lambda state: state.update(retrieval_hits=[{
        "evidence_id": "e1", "report_id": "r1", "source": "pdf", "section": "s",
        "page": 1, "text": "x" * 301,
    }]), "retrieval hit text"),
])
def test_state_rejects_unbounded_or_unknown_retrieval_projection(mutation, match):
    raw = _valid_state()
    mutation(raw)

    with pytest.raises(ValueError, match=match):
        validate_graph_input(raw)


def test_state_round_trips_bounded_tool_dispatch_transcript():
    raw = _valid_state()
    raw.update({
        "pending_tool_calls": [{"id": "call-synthetic-1", "name": "web_search",
                                "arguments": {"query": "SYNTHETIC: market news"}}],
        "tool_transcript": [
            {"role": "assistant", "tool_calls": [{
                "id": "call-synthetic-1", "name": "web_search",
                "arguments": {"query": "SYNTHETIC: market news"},
            }]},
            {"role": "tool", "tool_call_id": "call-synthetic-1", "name": "web_search",
             "content": "[source data] SYNTHETIC: safe result"},
        ],
        "tool_calls_used": 1,
        "tool_round": 1,
    })

    projected = checkpoint_projection(validate_graph_input(raw))

    assert projected["pending_tool_calls"][0]["name"] == "web_search"
    assert projected["tool_transcript"][1]["content"].endswith("SYNTHETIC: safe result")
    assert projected["tool_calls_used"] == projected["tool_round"] == 1


@pytest.mark.parametrize("call,match", [
    ({"id": "c1", "name": "web_search", "arguments": {"authorization": "Bearer synthetic-token"}}, "sensitive"),
    ({"id": "c1", "name": "web_search", "arguments": {"query": "x" * 9_000}}, "tool arguments"),
    ({"id": "c1", "name": "web_search", "arguments": {}, "raw_result": "hidden"}, "unsupported"),
])
def test_state_rejects_unsafe_tool_calls(call, match):
    raw = _valid_state()
    raw["pending_tool_calls"] = [call]

    with pytest.raises(ValueError, match=match):
        validate_graph_input(raw)


def test_requested_analysis_tasks_are_bounded_and_checkpointed():
    raw = _valid_state()
    raw["requested_tasks"] = ["trend", "report_disclosure"]
    assert checkpoint_projection(raw)["requested_tasks"] == ["trend", "report_disclosure"]
    for bad in (["trend", "trend"], ["tool_policy"], "trend", ["trend", None]):
        raw["requested_tasks"] = bad
        with pytest.raises(ValueError):
            validate_graph_input(raw)
