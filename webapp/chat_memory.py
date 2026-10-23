"""Personal-chat memory model-output boundary, independent of financial evidence.

This validates structure and source spans, not the truth of model judgments.
A caller must still instruct the model to select only explicit durable self-reports
and explicit deletion requests. Support spans are transient: never persist them
or full messages in the memory store. No application path is connected here yet.
"""
from copy import deepcopy
from datetime import date


CATEGORIES = frozenset({"investment_background", "holdings_allocation", "interaction_preference"})
MAX_ITEMS = 100
MAX_VALUE_LENGTH = 500


def _object(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError("invalid memory object fields")


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ValueError("invalid memory text")


def _items(value):
    if type(value) is not list or len(value) > MAX_ITEMS:
        raise ValueError("invalid memory item count")
    return value


def validate_memory_decision(payload, *, message, existing_ids):
    """Return a detached validated decision or reject the entire operation.

    IDs are server-owned; null upsert IDs request creation. observed_at is an
    optional user-provided ISO date, not a model-generated storage timestamp.
    Error messages intentionally omit potentially sensitive model/message data.
    """
    _object(payload, ("relevant_ids", "upserts", "forget", "clear"))
    if not isinstance(message, str):
        raise ValueError("invalid current message")
    known = set(existing_ids)

    def known_id(value):
        _text(value, 128)
        if value not in known:
            raise ValueError("unknown memory id")

    def support(value):
        _text(value, 1000)
        if value not in message:
            raise ValueError("memory operation lacks current-message support")

    relevant = _items(payload["relevant_ids"])
    for item in relevant:
        known_id(item)
    if len(set(relevant)) != len(relevant):
        raise ValueError("duplicate relevant id")

    updated = set()
    for item in _items(payload["upserts"]):
        _object(item, ("id", "category", "value", "support", "observed_at"))
        if not isinstance(item["category"], str) or item["category"] not in CATEGORIES:
            raise ValueError("invalid memory category")
        _text(item["value"], MAX_VALUE_LENGTH)
        support(item["support"])
        if item["id"] is not None:
            known_id(item["id"])
            if item["id"] in updated:
                raise ValueError("duplicate update id")
            updated.add(item["id"])
        observed = item["observed_at"]
        if observed is not None:
            _text(observed, 10)
            try:
                parsed = date.fromisoformat(observed)
            except ValueError:
                raise ValueError("invalid observation date") from None
            if parsed.isoformat() != observed:
                raise ValueError("invalid observation date")

    forgotten = set()
    for item in _items(payload["forget"]):
        _object(item, ("id", "support"))
        known_id(item["id"])
        support(item["support"])
        if item["id"] in forgotten or item["id"] in updated:
            raise ValueError("conflicting memory operations")
        forgotten.add(item["id"])

    if payload["clear"] is not None:
        _object(payload["clear"], ("support",))
        support(payload["clear"]["support"])
        if payload["upserts"] or payload["forget"] or relevant:
            raise ValueError("clear must be exclusive")
    return deepcopy(payload)
