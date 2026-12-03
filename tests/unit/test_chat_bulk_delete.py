"""大量会话删除的持久化次数、边界和失败保护。"""
import json
from unittest.mock import Mock

import pytest

from webapp.chat_store import ChatStore


def seeded_store(tmp_path, count=205):
    path = tmp_path / 'bulk-chat.json'
    ids = [f'session-{i}' for i in range(count)]
    sessions = [dict(id=sid, title=sid, messages=[], created_at='', updated_at='') for sid in ids]
    path.write_text(json.dumps(dict(schema_version=2, sessions=sessions, supplements={}, research_runs={})))
    return ChatStore(str(path)), ids


def test_batch_delete_writes_once_and_preserves_unselected_sessions(tmp_path, monkeypatch):
    store, ids = seeded_store(tmp_path)
    save = Mock(wraps=store._save)
    monkeypatch.setattr(store, '_save', save)
    observed = []
    store.add_session_delete_hook(observed.append)
    result = store.delete_sessions(ids[:100] + [ids[0], 'missing'])
    assert result == {'deleted_session_ids': ids[:100], 'missing_session_ids': ['missing']}
    assert save.call_count == 1
    assert observed == ids[:100]
    assert {s['id'] for s in ChatStore(store.path).list_sessions()} == set(ids[100:])
    assert store.delete_sessions(ids[:100])['missing_session_ids'] == ids[:100]
    assert save.call_count == 1


def test_batch_failure_keeps_original_memory_and_never_notifies_deletion(tmp_path, monkeypatch):
    store, ids = seeded_store(tmp_path, 3)
    observed = []
    store.add_session_delete_hook(observed.append)
    monkeypatch.setattr(store, '_save', Mock(side_effect=OSError('synthetic write failure')))
    with pytest.raises(OSError):
        store.delete_sessions(ids)
    assert {s['id'] for s in store.list_sessions()} == set(ids)
    assert {s['id'] for s in ChatStore(store.path).list_sessions()} == set(ids)
    assert observed == []
