"""Private temporary stores only; no model, network, or application startup."""
from concurrent.futures import ThreadPoolExecutor
import json
import stat

import pytest

from webapp.chat_memory import MAX_ITEMS
from webapp.chat_memory_store import ChatMemoryStore


def operation(value="简短回答", key=None):
    return {"relevant_ids": [], "forget": [], "clear": None,
            "upserts": [{"id": key, "category": "interaction_preference",
                         "value": value, "support": "我希望以后简短回答", "observed_at": None}]}


def apply(store, value="简短回答", key=None):
    return store.apply(operation(value, key), message="我希望以后简短回答")


def test_persistence_metadata_permissions_and_no_raw_message(tmp_path):
    store = ChatMemoryStore(tmp_path / "private")
    assert store.snapshot() == []
    first = apply(store)[0]
    assert first["source"] == "user_statement"
    assert first["created_at"] == first["updated_at"]
    assert first["id"]
    assert ChatMemoryStore(store.directory).snapshot() == [first]
    raw = store.path.read_text()
    assert "support" not in raw and "我希望以后" not in raw
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert stat.S_IMODE(store.directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((store.directory / "personal_chat_memory.lock").stat().st_mode) == 0o600
    updated = apply(store, "详细回答", first["id"])[0]
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["updated_at"] >= first["updated_at"]
    assert updated["value"] == "详细回答"


def test_independent_instances_do_not_lose_concurrent_updates(tmp_path):
    def add(index):
        return apply(ChatMemoryStore(tmp_path), str(index))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(add, range(24)))
    items = ChatMemoryStore(tmp_path).snapshot()
    assert {item["value"] for item in items} == {str(i) for i in range(24)}
    assert len({item["id"] for item in items}) == 24


def test_forget_clear_and_stale_update_cannot_resurrect(tmp_path):
    store = ChatMemoryStore(tmp_path)
    key = apply(store)[0]["id"]
    payload = {"relevant_ids": [], "upserts": [], "forget": [{"id": key, "support": "忘记偏好"}], "clear": None}
    assert store.apply(payload, message="忘记偏好") == []
    with pytest.raises(ValueError):
        apply(store, key=key)
    assert store.snapshot() == []
    apply(store)
    assert store.apply({"relevant_ids": [], "upserts": [], "forget": [],
                        "clear": {"support": "清空全部"}}, message="清空全部") == []
    assert ChatMemoryStore(tmp_path).snapshot() == []


def test_invalid_batch_and_capacity_leave_original_bytes(tmp_path):
    store = ChatMemoryStore(tmp_path)
    apply(store)
    before = store.path.read_bytes()
    payload = operation()
    payload["upserts"].append({**payload["upserts"][0], "category": "research_fact"})
    with pytest.raises(ValueError):
        store.apply(payload, message="我希望以后简短回答")
    assert store.path.read_bytes() == before
    payload = operation()
    payload["upserts"] *= MAX_ITEMS
    with pytest.raises(ValueError):
        store.apply(payload, message="我希望以后简短回答")
    assert store.path.read_bytes() == before


def test_atomic_replace_failure_preserves_store_and_removes_temp(tmp_path, monkeypatch):
    store = ChatMemoryStore(tmp_path)
    key = apply(store)[0]["id"]
    before = store.path.read_bytes()
    def fail(*args):
        raise OSError("simulated replacement failure")
    monkeypatch.setattr("webapp.chat_memory_store.os.replace", fail)
    with pytest.raises(OSError):
        apply(store, "详细回答", key)
    assert store.path.read_bytes() == before
    assert not list(tmp_path.glob(".personal-memory-*"))


@pytest.mark.parametrize("corruption", ["json", "shape", "category", "source", "date", "duplicate", "oversized"])
def test_corrupt_store_is_rejected_not_overwritten(tmp_path, corruption):
    store = ChatMemoryStore(tmp_path)
    apply(store)
    data = json.loads(store.path.read_text())
    if corruption == "shape":
        data["extra"] = True
    elif corruption in ("category", "source"):
        data["items"][0][corruption] = "research_fact"
    elif corruption == "date":
        data["items"][0]["observed_at"] = "yesterday"
    elif corruption == "duplicate":
        data["items"] *= 2
    raw = json.dumps(data) if corruption not in ("json", "oversized") else ("{" if corruption == "json" else "x" * 512_001)
    store.path.write_text(raw)
    with pytest.raises(ValueError):
        store.snapshot()
    with pytest.raises(ValueError):
        apply(store)
    assert store.path.read_text() == raw


@pytest.mark.parametrize("access", ["snapshot", "noop"])
def test_existing_store_permissions_are_restricted_on_access(tmp_path, access):
    store = ChatMemoryStore(tmp_path)
    original = apply(store)
    before = store.path.read_bytes()
    store.path.chmod(0o644)
    if access == "snapshot":
        assert store.snapshot() == original
    else:
        assert store.apply({"relevant_ids": [], "upserts": [], "forget": [],
                            "clear": None}, message="你好") == original
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("access", ["snapshot", "apply", "service"])
def test_fifo_store_fails_open_without_blocking(tmp_path, monkeypatch, access):
    import os
    from webapp.chat_memory_service import ChatMemoryService

    store = ChatMemoryStore(tmp_path)
    os.mkfifo(store.path, 0o600)
    real_open = os.open
    calls = []
    opened = []

    def guarded_open(path, flags, *args, **kwargs):
        if path == store.path:
            # Fail safely on regressions rather than hanging the test runner.
            assert flags & os.O_NONBLOCK, "memory read could block on FIFO"
            opened.append(path)
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr("webapp.chat_memory_store.os.open", guarded_open)
    if access == "service":
        assert ChatMemoryService(store, lambda *_: calls.append(1)).prepare("你好", "other") == ""
        assert calls == []
    else:
        with pytest.raises(ValueError, match="regular file"):
            store.snapshot() if access == "snapshot" else apply(store)
    assert opened == [store.path]
    assert stat.S_ISFIFO(store.path.stat().st_mode)
    assert not list(tmp_path.glob(".personal-memory-*"))


@pytest.mark.parametrize("duplicate", ["items", "version", "value"])
@pytest.mark.parametrize("access", ["snapshot", "apply", "service"])
def test_duplicate_store_fields_are_rejected_without_data_loss(tmp_path, duplicate, access):
    from webapp.chat_memory_service import ChatMemoryService

    store = ChatMemoryStore(tmp_path)
    apply(store)
    raw = store.path.read_text()
    if duplicate == "items":
        # Default json.loads would discard every existing item here.
        raw = raw[:-1] + ', "items": []}'
    elif duplicate == "version":
        raw = raw[:-1] + ', "version": 1}'
    else:
        raw = raw.replace('"value":', '"value": "hidden old value", "value":', 1)
    store.path.write_text(raw)
    before = store.path.read_bytes()
    calls = []
    if access == "service":
        assert ChatMemoryService(store, lambda *_: calls.append(1)).prepare("你好", "other") == ""
        assert calls == []
    else:
        with pytest.raises(ValueError, match="duplicate stored memory field"):
            store.snapshot() if access == "snapshot" else apply(store)
    assert store.path.read_bytes() == before
    assert not list(tmp_path.glob(".personal-memory-*"))


def test_store_symlink_is_not_followed(tmp_path):
    target = tmp_path / "target"
    target.write_text("untouched")
    store = ChatMemoryStore(tmp_path / "private")
    store.directory.mkdir()
    store.path.symlink_to(target)
    with pytest.raises(OSError):
        apply(store)
    assert target.read_text() == "untouched"
