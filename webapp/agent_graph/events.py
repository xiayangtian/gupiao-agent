"""Project LangGraph stream chunks onto a small, existing SSE event contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


_EVENT_FIELDS: dict[str, dict[str, int]] = {
    "delta": {"content": 50_000},
    "reasoning_stage": {"stage": 64, "message": 500},
    "done": {"answer": 20_000},
    "error": {"code": 80},
    "stopped": {"message": 500},
    "tool_call": {"tool": 100},
    "tool_result": {"tool": 100},
}


def _event_payload(event_name: Any, data: Any) -> dict[str, Any] | None:
    if not isinstance(event_name, str) or event_name not in _EVENT_FIELDS or not isinstance(data, Mapping):
        return None
    allowed = _EVENT_FIELDS[event_name]
    projected: dict[str, str] = {}
    for key, max_chars in allowed.items():
        if key not in data:
            continue
        value = data[key]
        if not isinstance(value, str) or len(value) > max_chars:
            return None
        projected[key] = value
    if event_name == "delta" and not projected.get("content"):
        return None
    if event_name == "reasoning_stage" and not {"stage", "message"}.issubset(projected):
        return None
    if event_name == "tool_call" and not projected.get("tool"):
        return None
    if event_name == "tool_result" and not projected.get("tool"):
        return None
    return {"event": event_name, "data": projected}


def project_graph_event(chunk: Any) -> dict[str, Any] | None:
    """Convert only allowlisted model/custom events; discard internal graph data.

    LangGraph ``updates``, ``values``, ``tasks``, ``checkpoints`` and interrupt
    chunks are intentionally not serialized to the user-facing stream.
    """
    if not isinstance(chunk, tuple) or len(chunk) != 2:
        return None
    mode, payload = chunk
    if mode == "messages":
        if not isinstance(payload, tuple) or not payload:
            return None
        message = payload[0]
        content = getattr(message, "content", None)
        return _event_payload("delta", {"content": content})
    if mode != "custom" or not isinstance(payload, Mapping):
        return None
    return _event_payload(payload.get("event"), payload.get("data"))
