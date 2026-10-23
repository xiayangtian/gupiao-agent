import json

import pytest

from webapp.chat_memory_service import ChatMemoryService, MEMORY_SYSTEM_PROMPT
from webapp.chat_memory_store import ChatMemoryStore


def noop():
    return {"relevant_ids": [], "upserts": [], "forget": [], "clear": None}


def create(store, value="偏好简短回答", category="interaction_preference"):
    decision = noop()
    decision["upserts"] = [{"id": None, "category": category, "value": value,
                            "support": value, "observed_at": None}]
    return store.apply(decision, message=value)[0]


@pytest.mark.parametrize("message", ["你好", "600900怎么看？", "我今天想买股票", ""])
def test_every_message_invokes_model_even_without_candidates(tmp_path, message):
    store = ChatMemoryStore(tmp_path)
    calls = []

    def model(system, user):
        calls.append((system, json.loads(user)))
        return json.dumps(noop())

    assert ChatMemoryService(store, model).prepare(message, "financial_knowledge") == ""
    assert len(calls) == 1
    assert calls[0][0] == MEMORY_SYSTEM_PROMPT
    assert calls[0][1] == {"current_message": message,
                           "current_intent": "financial_knowledge", "existing_memories": []}
    assert store.snapshot() == []


def test_explicit_self_report_is_saved_without_message_or_support(tmp_path):
    store = ChatMemoryStore(tmp_path)
    decision = noop()
    decision["upserts"] = [{"id": None, "category": "investment_background",
                            "value": "低风险偏好", "support": "我的风险偏好低",
                            "observed_at": None}]
    service = ChatMemoryService(store, lambda *_: decision)
    assert service.prepare("我的风险偏好低，请解释债券", {"category": "financial_knowledge"}) == ""
    item = store.snapshot()[0]
    assert item["value"] == "低风险偏好"
    assert item["source"] == "user_statement"
    assert "support" not in item
    assert "我的风险偏好低" not in store.path.read_text()


def test_only_related_post_update_values_are_background(tmp_path):
    store = ChatMemoryStore(tmp_path)
    target = create(store)
    create(store, "2020年持有某股票", "holdings_allocation")
    decision = noop()
    decision["relevant_ids"] = [target["id"]]
    decision["upserts"] = [{"id": target["id"], "category": "interaction_preference",
                            "value": "偏好详细回答", "support": "请以后详细回答",
                            "observed_at": None}]
    calls = []

    def model(system, user):
        calls.append(json.loads(user))
        return decision

    background = ChatMemoryService(store, model).prepare("请以后详细回答", "explain")
    assert len(calls[0]["existing_memories"]) == 2
    assert "偏好详细回答" in background
    assert "偏好简短回答" not in background
    assert "2020年持有某股票" not in background
    assert "非金融证据" in background
    assert "不能断言当前仍持有" in background
    assert "不得通知或回显" in background
    assert "support" not in background


@pytest.mark.parametrize("clear", [False, True])
def test_deleted_items_never_recalled_and_no_notice(tmp_path, clear):
    store = ChatMemoryStore(tmp_path)
    target = create(store)
    decision = noop()
    if clear:
        message = "清空全部记忆"
        decision["clear"] = {"support": message}
    else:
        message = "忘记我的回答风格偏好"
        decision["relevant_ids"] = [target["id"]]
        decision["forget"] = [{"id": target["id"], "support": message}]
    assert ChatMemoryService(store, lambda *_: decision).prepare(message, "other") == ""
    assert store.snapshot() == []


@pytest.mark.parametrize("response", ["not JSON", {}, {**noop(), "extra": "secret"},
                                      {**noop(), "relevant_ids": ["unknown"]},
                                      {**noop(), "clear": {"support": "not in message"}}])
def test_invalid_outputs_never_write_or_leak(tmp_path, response):
    store = ChatMemoryStore(tmp_path)
    create(store)
    before = store.path.read_bytes()
    assert ChatMemoryService(store, lambda *_: response).prepare("hello", "other") == ""
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError, ValueError])
def test_provider_failures_are_silent_and_not_retried(tmp_path, error):
    store = ChatMemoryStore(tmp_path)
    calls = []

    def model(*_):
        calls.append(1)
        raise error("private provider data")

    assert ChatMemoryService(store, model).prepare("hello", "other") == ""
    assert calls == [1]
    assert store.snapshot() == []


@pytest.mark.parametrize("method", ["snapshot", "_write"])
def test_storage_failures_return_empty_background(tmp_path, monkeypatch, method):
    store = ChatMemoryStore(tmp_path)
    target = create(store)
    before = store.path.read_bytes()
    decision = noop()
    decision["relevant_ids"] = [target["id"]]
    decision["upserts"] = [{"id": target["id"], "category": "interaction_preference",
                            "value": "详细回答", "support": "详细回答", "observed_at": None}]

    def fail(*_):
        raise OSError("private path")

    monkeypatch.setattr(store, method, fail)
    assert ChatMemoryService(store, lambda *_: decision).prepare("详细回答", "other") == ""
    assert store.path.read_bytes() == before


def test_permission_repair_failure_is_silent(tmp_path, monkeypatch):
    store = ChatMemoryStore(tmp_path)
    create(store)
    before = store.path.read_bytes()
    calls = []
    import os
    real_fchmod = os.fchmod

    def fail_memory_file(fd, mode):
        if os.fstat(fd).st_size:
            raise PermissionError("private path")
        return real_fchmod(fd, mode)

    monkeypatch.setattr("webapp.chat_memory_store.os.fchmod", fail_memory_file)
    assert ChatMemoryService(store, lambda *_: calls.append(1)).prepare("你好", "other") == ""
    assert calls == []
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("operation", ["clear", "upsert"])
def test_duplicate_json_fields_reject_entire_decision(tmp_path, operation):
    store = ChatMemoryStore(tmp_path)
    create(store)
    before = store.path.read_bytes()
    message = "清空全部记忆，以后详细回答"
    if operation == "clear":
        response = ('{"relevant_ids":[],"upserts":[],"forget":[],"clear":null,'
                    '"clear":{"support":"清空全部记忆"}}')
    else:
        response = ('{"relevant_ids":[],"forget":[],"clear":null,"upserts":[{'
                    '"id":null,"category":"interaction_preference",'
                    '"value":"简短回答","value":"详细回答",'
                    '"support":"以后详细回答","observed_at":null}]}')
    calls = []

    def model(*_):
        calls.append(1)
        return response

    assert ChatMemoryService(store, model).prepare(message, "other") == ""
    assert calls == [1]
    assert store.path.read_bytes() == before


def test_concurrently_deleted_id_rejects_entire_decision(tmp_path):
    store = ChatMemoryStore(tmp_path)
    target = create(store)

    def model(*_):
        deletion = noop()
        deletion["clear"] = {"support": "清空全部记忆"}
        store.apply(deletion, message="清空全部记忆")
        return {**noop(), "relevant_ids": [target["id"]]}

    assert ChatMemoryService(store, model).prepare("如何投资", "other") == ""
    assert store.snapshot() == []
