from langchain_core.messages import AIMessageChunk

from webapp.agent_graph.events import project_graph_event


def test_message_stream_chunks_project_to_existing_delta_event():
    projected = project_graph_event(("messages", (AIMessageChunk(content="synthetic token"), {"langgraph_node": "answer"})))

    assert projected == {"event": "delta", "data": {"content": "synthetic token"}}


def test_custom_progress_event_projects_only_allowlisted_fields():
    projected = project_graph_event(("custom", {
        "event": "reasoning_stage",
        "data": {"stage": "planning", "message": "Synthetic progress", "debug_state": {"api_key": "hidden"}},
    }))

    assert projected == {
        "event": "reasoning_stage",
        "data": {"stage": "planning", "message": "Synthetic progress"},
    }


def test_clarification_event_projects_only_bounded_message_and_options():
    projected = project_graph_event(("custom", {
        "event": "clarification",
        "data": {"message": "Synthetic clarification", "options": ["Option A"], "debug": "private"},
    }))
    done = project_graph_event(("custom", {
        "event": "done", "data": {"answer": "Synthetic clarification", "clarification": True,
                               "clarification_options": ["Option A"], "state": {"private": True}},
    }))

    assert projected == {"event": "clarification", "data": {"message": "Synthetic clarification", "options": ["Option A"]}}
    assert done == {"event": "done", "data": {"answer": "Synthetic clarification", "clarification": True,
                                             "clarification_options": ["Option A"]}}
    assert project_graph_event(("custom", {"event": "clarification", "data": {
        "message": "Synthetic", "options": ["x" * 161],
    }})) is None


def test_tool_raw_arguments_results_and_unknown_events_are_not_projected():
    raw_call = ("custom", {"event": "tool_call", "data": {"tool": "web", "arguments": {"query": "private"}}})
    raw_result = ("custom", {"event": "tool_result", "data": {"tool": "web", "raw_result": "private page"}})
    internal = ("updates", {"node": {"state": "private"}})
    interrupt = ("custom", {"event": "interrupt", "data": {"approval": True}})

    assert project_graph_event(raw_call) == {"event": "tool_call", "data": {"tool": "web"}}
    assert project_graph_event(raw_result) == {"event": "tool_result", "data": {"tool": "web"}}
    assert project_graph_event(internal) is None
    assert project_graph_event(interrupt) is None


def test_malformed_or_oversized_event_is_dropped():
    assert project_graph_event(("messages", (AIMessageChunk(content=[{"type": "image", "url": "private"}]), {}))) is None
    assert project_graph_event(("custom", {"event": "reasoning_stage", "data": {"message": "x" * 50_001}})) is None
    assert project_graph_event(("custom", {"event": "unknown", "data": {"secret": "hidden"}})) is None
