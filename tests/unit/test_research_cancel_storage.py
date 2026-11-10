import json
from threading import Event
from unittest.mock import patch
import pytest
from webapp.chat_store import ChatStore, ChatStoreReadOnlyError


def fixture_store(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    assert store.save_graph_run_context(sid, 'graph', {}, research_run_id='research')
    return store, sid


def test_cancel_persists_before_signalling_and_survives_reload(tmp_path):
    store, sid = fixture_store(tmp_path)
    signal = Event()
    store.cancel_research_graph(sid, 'research', 'graph', signal)
    assert signal.is_set()
    data = ChatStore(store.path).fresh_authority_data()
    assert data['research_cancellations']['graph'] == {'session_id': sid, 'research_run_id': 'research'}
    again = Event()
    store.cancel_research_graph(sid, 'research', 'graph', again)
    assert again.is_set()


def test_failed_cancel_does_not_signal_and_disables_further_writes(tmp_path):
    store, sid = fixture_store(tmp_path)
    signal = Event()
    with patch.object(store, '_save', side_effect=OSError('synthetic error')):
        with pytest.raises(OSError):
            store.cancel_research_graph(sid, 'research', 'graph', signal)
    assert not signal.is_set()
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()


def test_cancel_refuses_stale_disk_without_signalling(tmp_path):
    store, sid = fixture_store(tmp_path)
    with open(store.path, encoding='utf-8') as f:
        data = json.load(f)
    data['sessions'] = []
    with open(store.path, 'w', encoding='utf-8') as f:
        json.dump(data, f)
    before = open(store.path, 'rb').read()
    signal = Event()
    with pytest.raises(ValueError):
        store.cancel_research_graph(sid, 'research', 'graph', signal)
    assert not signal.is_set()
    assert open(store.path, 'rb').read() == before


def test_cancel_wrong_owner_fails_without_writing(tmp_path):
    store, sid = fixture_store(tmp_path)
    before = open(store.path, 'rb').read()
    signal = Event()
    with pytest.raises(ValueError):
        store.cancel_research_graph(sid, 'other', 'graph', signal)
    assert not signal.is_set()
    assert open(store.path, 'rb').read() == before
