"""Thin, server-owned execution wrapper around the compiled LangGraph."""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from typing import Any

from langgraph.types import Command

from webapp.agent_graph.events import project_graph_event
from webapp.agent_graph.state import checkpoint_projection, validate_graph_input


class AgentGraphRuntime:
    def __init__(self, graph: Any):
        self._graph = graph

    @staticmethod
    def thread_id_for_run(run_id: str) -> str:
        """Derive an opaque stable thread ID; clients never choose checkpoint IDs."""
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128:
            raise ValueError("run_id must be a non-empty server-issued identifier")
        return uuid.uuid5(uuid.NAMESPACE_URL, f"gp-agent-run:{run_id}").hex

    def stream(
        self,
        state: Mapping[str, Any],
        *,
        run_id: str,
        resume: Any = None,
    ) -> Iterator[dict[str, Any]]:
        validated = validate_graph_input(state)
        if run_id != validated["run_id"]:
            raise ValueError("run_id does not match the validated graph state")
        config = {"configurable": {"thread_id": self.thread_id_for_run(run_id)}}
        graph_input: Any = checkpoint_projection(validated)
        if resume is not None:
            graph_input = Command(resume=resume)
        for mode, payload in self._graph.stream(
            graph_input,
            config=config,
            stream_mode=["custom", "messages"],
            durability="sync",
        ):
            projected = project_graph_event((mode, payload))
            if projected is None:
                continue
            data = dict(projected["data"])
            data["run_id"] = run_id
            yield {"event": projected["event"], "data": data}

    def final_state(self, run_id: str) -> dict[str, Any]:
        """Read the persisted terminal snapshot for server-side AnswerRun projection."""
        config = {"configurable": {"thread_id": self.thread_id_for_run(run_id)}}
        snapshot = self._graph.get_state(config)
        values = getattr(snapshot, "values", None)
        if not isinstance(values, Mapping):
            return {}
        return checkpoint_projection(values)
