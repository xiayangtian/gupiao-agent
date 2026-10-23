"""Chat-only wiring, with temporary memory and offline model stubs."""
import json

import pytest

import webapp.server as server
from financial_report_fetcher.rag.qa import RagQA
from tests.unit.test_server_api import _event, _read_sse, client, env  # noqa: F401
from webapp.chat_memory_service import BACKGROUND_NOTICE, MEMORY_SYSTEM_PROMPT
from webapp.chat_memory_store import ChatMemoryStore
from webapp.chat_store import ChatStore


@pytest.fixture(autouse=True)
def isolated_chat_store(monkeypatch, tmp_path):
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "chat_sessions.json")))


@pytest.mark.parametrize("mode", ["relevant", "empty", "provider_error", "invalid", "write_error"])
def test_chat_calls_memory_once_and_keeps_background_out_of_evidence(
    client, env, monkeypatch, tmp_path, mode,
):
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatMemoryStore(tmp_path)
    store.apply({"relevant_ids": [], "forget": [], "clear": None, "upserts": [{
        "id": None, "category": "interaction_preference", "value": "偏好简洁回答",
        "support": "偏好简洁回答", "observed_at": None,
    }]}, message="偏好简洁回答")
    memory_id = store.snapshot()[0]["id"]
    calls = []
    answer_prompts = []

    def memory_chat(**kwargs):
        assert kwargs["system"] == MEMORY_SYSTEM_PROMPT
        assert kwargs["thinking"] == {"type": "disabled"}
        assert kwargs["timeout"] == server.CHAT_MEMORY_PROVIDER_TIMEOUT_SECONDS
        assert kwargs["sensitive"] is True
        assert 0 < kwargs["timeout"] <= 30
        calls.append(json.loads(kwargs["messages"][0]["content"]))
        if mode == "provider_error":
            raise TimeoutError("private memory failure")
        if mode == "invalid":
            return {"content": "invalid JSON"}
        return {"content": json.dumps({
            "relevant_ids": [memory_id] if mode == "relevant" else [],
            "upserts": [], "forget": [], "clear": None,
        })}

    def answer_stream(**kwargs):
        answer_prompts.append(kwargs)
        yield {"type": "done", "answer": "市盈率用于估值比较。", "finish_reason": "stop"}

    env["fake_ai"].chat.side_effect = memory_chat
    env["fake_ai"].chat_stream.side_effect = answer_stream
    monkeypatch.setattr(server, "rag_qa", RagQA(object(), env["fake_ai"]))
    if mode == "write_error":
        def fail_apply(*args, **kwargs):
            raise OSError("private storage failure")
        monkeypatch.setattr(ChatMemoryStore, "apply", fail_apply)

    events = _read_sse(client.post("/api/chat/stream", json={
        "question": "什么是市盈率？", "use_mcp": False,
    }))
    done = _event(events, "done")
    assert done["answer"] == "市盈率用于估值比较。"
    assert len(calls) == 1
    assert calls[0]["current_message"] == "什么是市盈率？"
    assert calls[0]["current_intent"] == "financial_knowledge"
    assert len(answer_prompts) == 1
    messages = answer_prompts[0]["messages"]
    backgrounds = [m for m in messages if BACKGROUND_NOTICE in m["content"]]
    assert len(backgrounds) == (1 if mode == "relevant" else 0)
    if backgrounds:
        assert "偏好简洁回答" in backgrounds[0]["content"]
        assert "来源证据（" not in backgrounds[0]["content"]
    assert done["run"]["facts"] == []
    assert done["citations"] == []
    assert "偏好简洁回答" not in json.dumps(done, ensure_ascii=False)
    assert "private" not in json.dumps(events)


def test_each_chat_without_candidates_still_calls_model(client, env, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    env["fake_ai"].chat.return_value = {"content": json.dumps({
        "relevant_ids": [], "upserts": [], "forget": [], "clear": None,
    })}
    class Answerer:
        def answer_from_context(self, question, **kwargs):
            assert kwargs["personal_background"] == ""
            yield {"type": "done", "answer": "市盈率用于估值比较。"}
    monkeypatch.setattr(server, "rag_qa", Answerer())
    for _ in range(2):
        events = _read_sse(client.post("/api/chat/stream", json={"question": "什么是市盈率？"}))
        assert _event(events, "done")["answer"] == "市盈率用于估值比较。"
    assert env["fake_ai"].chat.call_count == 2
    for call in env["fake_ai"].chat.call_args_list:
        assert json.loads(call.kwargs["messages"][0]["content"])["existing_memories"] == []


def test_deleting_chat_history_does_not_delete_personal_memory(client, tmp_path, monkeypatch):
    memory_store = ChatMemoryStore(tmp_path / "data")
    memory_store.apply({"relevant_ids": [], "forget": [], "clear": None, "upserts": [{
        "id": None, "category": "interaction_preference", "value": "偏好简洁回答",
        "support": "我希望以后简洁回答", "observed_at": None,
    }]}, message="我希望以后简洁回答")
    session = server.chat_store.create_session()
    server.chat_store.append_messages(session["id"], [
        {"role": "user", "content": "如何分析估值？"},
        {"role": "assistant", "content": "可以比较估值指标。"},
    ])

    response = client.delete(f"/api/chat/sessions/{session['id']}")

    assert response.status_code == 200
    assert server.chat_store.get_session(session["id"]) is None
    assert [item["value"] for item in memory_store.snapshot()] == ["偏好简洁回答"]
