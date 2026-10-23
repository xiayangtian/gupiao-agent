"""Offline prompt contract and decision replay; not a model accuracy evaluation."""
import json

import pytest

from webapp.chat_memory_service import ChatMemoryService, MEMORY_SYSTEM_PROMPT
from webapp.chat_memory_store import ChatMemoryStore


def test_recall_prompt_distinguishes_global_style_from_topic_background():
    # Guard the instructions responsible for the observed PE-explanation miss.
    assert "interaction_preference" in MEMORY_SYSTEM_PROMPT
    assert "适用于所有答案生成问题" in MEMORY_SYSTEM_PROMPT
    assert "当前消息明确覆写" in MEMORY_SYSTEM_PROMPT
    assert "仅执行记忆管理" in MEMORY_SYSTEM_PROMPT
    assert "其他个人背景" in MEMORY_SYSTEM_PROMPT
    assert "仍必须按当前问题相关性选择" in MEMORY_SYSTEM_PROMPT
    assert "请解释市盈率的含义" in MEMORY_SYSTEM_PROMPT


@pytest.mark.parametrize("message,select_style", [
    ("请解释市盈率的含义", True),
    ("请解释债券久期", True),
    ("这次请详细解释市盈率的含义，不要简短回答", False),
    ("只忘记我的持仓", False),
])
def test_replay_global_preference_without_unrelated_holdings(tmp_path, message, select_style):
    store = ChatMemoryStore(tmp_path)
    empty = {"relevant_ids": [], "upserts": [], "forget": [], "clear": None}
    for category, value in [
        ("interaction_preference", "偏好简洁回答"),
        ("holdings_allocation", "2020年持有某股票"),
        ("investment_background", "投资期限十年"),
    ]:
        store.apply({**empty, "upserts": [{"id": None, "category": category,
                    "value": value, "support": value, "observed_at": None}]}, message=value)
    before = store.snapshot()
    style = next(item for item in before if item["category"] == "interaction_preference")
    holding = next(item for item in before if item["category"] == "holdings_allocation")
    calls = []

    def model(system, user):
        # Fixed semantic decisions supplied by this fixture, not inferred by a stub.
        calls.append(json.loads(user))
        decision = {**empty, "relevant_ids": [style["id"]] if select_style else []}
        if message == "只忘记我的持仓":
            decision["forget"] = [{"id": holding["id"], "support": message}]
        return json.dumps(decision)

    background = ChatMemoryService(store, model).prepare(message, "financial_knowledge")
    assert len(calls) == 1
    assert calls[0]["existing_memories"] == before
    if select_style:
        recalled = json.loads(background.split("\n", 1)[1])["user_statement_background"]
        assert recalled == [style]
        assert "非金融证据" in background
    else:
        assert background == ""
    expected = [item for item in before if item["id"] != holding["id"]] if message == "只忘记我的持仓" else before
    assert store.snapshot() == expected
