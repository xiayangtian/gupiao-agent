"""Synthetic early-stream lifecycle tests; no providers or real sessions."""
import asyncio
import json
import threading

import pytest
from fastapi.responses import StreamingResponse

import webapp.server as server
from webapp.chat_runs import ChatRunRegistry
from webapp.chat_store import ChatStore


@pytest.mark.parametrize("explicit_stop", [False, True])
def test_published_run_is_admitted_and_early_disconnect_does_not_strand_worker(
    tmp_path, monkeypatch, explicit_stop,
):
    registry = ChatRunRegistry(max_workers=1)
    release = threading.Event()
    finished = threading.Event()
    controls = []
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "sessions.json")))
    monkeypatch.setattr(server, "chat_run_registry", registry)
    monkeypatch.setattr(server, "CHAT_RUN_EVENT_BUFFER", 1)

    async def synthetic_impl(body, request, **kwargs):
        control = kwargs["run_control"]
        controls.append(control)

        async def frames():
            await asyncio.to_thread(release.wait, 2)
            # More events than the queue can retain: early disconnect must detach it.
            for _ in range(4):
                yield server._sse("reasoning_stage", {"message": "synthetic progress"})
            yield server._sse("done", {"answer": "synthetic answer"})
            finished.set()

        return StreamingResponse(frames(), media_type="text/event-stream")

    monkeypatch.setattr(server, "_chat_stream_impl", synthetic_impl)

    def payload(frame):
        return json.loads(next(line[6:] for line in frame.splitlines() if line.startswith("data: ")))

    async def scenario():
        response = await server.chat_stream(server.StreamChatRequest(question="synthetic"), None)
        iterator = response.body_iterator
        try:
            session_id = payload(await anext(iterator))["session_id"]
            run_id = payload(await anext(iterator))["run_id"]
            assert registry.active_count == 1, "run_started must identify an admitted worker"
            if explicit_stop:
                result = server.cancel_chat_run(run_id, server.CancelChatRunRequest(session_id=session_id))
                assert result["cancelled"] is True
        finally:
            await iterator.aclose()
        release.set()
        assert await asyncio.to_thread(finished.wait, 1), "early disconnect must release backpressure"
        assert await asyncio.to_thread(registry.wait, run_id, 1)
        assert registry.active_count == 0
        assert len(controls) == 1
        assert controls[0].cancelled is explicit_stop

    try:
        asyncio.run(scenario())
    finally:
        release.set()
        registry.shutdown()
