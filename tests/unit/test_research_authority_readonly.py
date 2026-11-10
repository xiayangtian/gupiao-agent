"""Fresh research authority must not bypass the existing read-only safety gate."""
import json
import pytest
from webapp.chat_store import ChatStore, ChatStoreReadOnlyError


def test_fresh_authority_observes_disk_not_cached_state(tmp_path):
    path = tmp_path / 'sessions.json'
    store = ChatStore(str(path))
    store.create_session()
    fresh = json.loads(path.read_text())
    fresh['research_runs']['sentinel'] = {'session_id': 'fixture', 'run': {}}
    path.write_text(json.dumps(fresh))
    with store.lifecycle_lock():
        result = store.fresh_authority_data()
    assert 'sentinel' in result['research_runs']
    assert 'sentinel' not in store._data['research_runs']


def test_fresh_authority_rejects_bad_json_without_overwrite(tmp_path):
    path = tmp_path / 'sessions.json'
    path.write_bytes(b'{"sessions": [')
    store = ChatStore(str(path))
    before = path.read_bytes()
    with pytest.raises(ChatStoreReadOnlyError):
        with store.lifecycle_lock():
            store.fresh_authority_data()
    assert path.read_bytes() == before


def test_fresh_authority_fails_closed_if_disk_becomes_invalid(tmp_path):
    path = tmp_path / 'sessions.json'
    store = ChatStore(str(path))
    store.create_session()
    path.write_bytes(b'{"sessions": [], "research_runs": {}, "research_runs": {}}')
    before = path.read_bytes()
    with pytest.raises((ValueError, ChatStoreReadOnlyError)):
        with store.lifecycle_lock():
            store.fresh_authority_data()
    assert path.read_bytes() == before
