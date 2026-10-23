"""Offline contracts for personal chat memory; no provider calls."""
from copy import deepcopy

import pytest

from webapp.chat_memory import validate_memory_decision


def decision():
    return {"relevant_ids": [], "upserts": [], "forget": [], "clear": None}


def candidate():
    return {"id": None, "category": "interaction_preference", "value": "简短回答",
            "support": "我希望以后简短回答", "observed_at": None}


def validate(payload, message="我希望以后简短回答", ids=()):
    return validate_memory_decision(payload, message=message, existing_ids=ids)


def test_noop_and_explicit_candidate_are_accepted_as_detached_decisions():
    assert validate(decision()) == decision()
    payload = decision()
    payload["upserts"] = [candidate()]
    result = validate(payload)
    assert result == payload
    result["upserts"].clear()
    assert payload["upserts"]  # detached from mutable model output


@pytest.mark.parametrize("change", [
    {"category": "research_fact"}, {"value": "x" * 501},
    {"support": "用户很保守"}, {"id": "missing"},
    {"source": "model"}, {"observed_at": "昨天"},
])
def test_invalid_candidate_is_rejected_atomically(change):
    payload = decision()
    item = candidate()
    item.update(change)
    payload["upserts"] = [candidate(), item]
    with pytest.raises(ValueError):
        validate(payload)


@pytest.mark.parametrize("payload", [
    {}, {**decision(), "extra": True},
    {**decision(), "relevant_ids": ["missing"]},
    {**decision(), "relevant_ids": "m1"},
    {**decision(), "upserts": [candidate()] * 101},
    {**decision(), "clear": True},
    {**decision(), "forget": [{"id": "missing", "support": "忘记这个"}]},
    {**decision(), "forget": [{"id": "m1", "support": "未说过的删除"}]},
])
def test_invalid_shape_and_operation_scope_are_rejected(payload):
    with pytest.raises(ValueError):
        validate(payload, ids=("m1",))


def test_supported_targeted_forget_and_clear_are_distinct():
    payload = decision()
    payload["forget"] = [{"id": "m1", "support": "忘记我的回答偏好"}]
    assert validate(payload, "忘记我的回答偏好", ("m1",)) == payload
    payload = decision()
    payload["clear"] = {"support": "清空全部个人记忆"}
    assert validate(payload, "清空全部个人记忆") == payload
    payload["upserts"] = [candidate()]
    with pytest.raises(ValueError):
        validate(payload, "清空全部个人记忆。我希望以后简短回答")


def test_existing_update_and_recall_require_known_unique_ids():
    payload = decision()
    payload["relevant_ids"] = ["m1"]
    item = candidate()
    item["id"] = "m1"
    payload["upserts"] = [item]
    assert validate(payload, ids=("m1",)) == payload
    duplicate = deepcopy(payload)
    duplicate["upserts"].append(item)
    with pytest.raises(ValueError):
        validate(duplicate, ids=("m1",))
    payload["forget"] = [{"id": "m1", "support": "忘记"}]
    with pytest.raises(ValueError):
        validate(payload, "忘记。我希望以后简短回答", ("m1",))
