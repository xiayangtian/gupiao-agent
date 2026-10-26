"""Synthetic lifecycle regressions; no provider or real session data."""
import asyncio
import threading

from fastapi.responses import StreamingResponse

import webapp.server as server
from webapp.chat_models import AnswerRun
from webapp.chat_runs import ChatRunRegistry
from webapp.chat_store import ChatStore


def test_disconnect_keeps_worker_alive_and_saves_answer_once(tmp_path, monkeypatch):
    store = ChatStore(str(tmp_path / "sessions.json"))
    registry = ChatRunRegistry(max_workers=1)
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    controls = []
    calls = []
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "chat_run_registry", registry)
    monkeypatch.setattr(server, "CHAT_RUN_EVENT_BUFFER", 1)

    async def synthetic_impl(body, request, **kwargs):
        control = kwargs["run_control"]
        controls.append(control)
        calls.append(body.question)

        async def frames():
            started.set()
            try:
                # Pause before publishing so disconnect occurs during active work.
                await asyncio.to_thread(release.wait, 2)
                control.check_active()
                for _ in range(4):
                    yield server._sse("reasoning_stage", {"message": "synthetic progress"})
                store.append_turn(body.session_id, question=body.question, run=AnswerRun(
                    content="synthetic verified answer", status="completed", id=control.run_id,
                ))
                yield server._sse("done", {"answer": "synthetic verified answer"})
            finally:
                finished.set()

        return StreamingResponse(frames(), media_type="text/event-stream")

    monkeypatch.setattr(server, "_chat_stream_impl", synthetic_impl)

    async def scenario():
        response = await server.chat_stream(server.StreamChatRequest(question="synthetic question"), None)
        iterator = response.body_iterator
        for _ in range(3):
            await anext(iterator)
        # Advance past admission without requiring an event from the worker.
        pending = asyncio.create_task(anext(iterator))
        assert await asyncio.to_thread(started.wait, 1)
        pending.cancel()
        try:
            await pending
        except asyncio.CancelledError:
            pass
        await iterator.aclose()
        assert not controls[0].cancelled, "transport disconnect must not cancel the run"
        assert registry.active_count == 1
        # A new page has only its session ID, not the old SSE run identity.
        recovered_active = server.get_chat_session(controls[0].session_id)
        assert recovered_active["active_runs"] == [{"run_id": controls[0].run_id}]
        other = store.get_or_create(None)
        assert server.get_chat_session(other["id"])["active_runs"] == []
        assert calls == ["synthetic question"]
        release.set()
        assert await asyncio.to_thread(finished.wait, 1)
        assert await asyncio.to_thread(registry.wait, controls[0].run_id, 1)
        assert registry.active_count == 0
        assert server.get_chat_session(controls[0].session_id)["active_runs"] == []
        # Reopening the synthetic session recovers the completed answer, without replay.
        recovered = ChatStore(store.path).get_session(controls[0].session_id)
        assert recovered["messages"][-1]["content"] == "synthetic verified answer"
        assert calls == ["synthetic question"]

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        registry.shutdown()
