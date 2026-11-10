import json
import pytest
from webapp.chat_store import ChatStore, ChatStoreReadOnlyError


def test_graph_context_is_bounded_immutable_and_durable(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    payload = {'deadline_at': 123, 'resume': {'question': '合成'}}
    assert store.save_graph_run_context(sid, 'graph', payload, research_run_id='research')
    assert store.save_graph_run_context(sid, 'graph', payload, research_run_id='research')
    assert not store.save_graph_run_context(sid, 'graph', {'different': True}, research_run_id='research')
    assert not store.save_graph_run_context(sid, 'other', {'api_key': 'secret'}, research_run_id='research')
    assert ChatStore(store.path).fresh_authority_data()['graph_run_contexts']['graph']['context'] == payload


def test_graph_context_rejects_changed_disk_without_overwrite(tmp_path):
    path = tmp_path / 'chat.json'
    store = ChatStore(str(path))
    sid = store.create_session()['id']
    data = json.loads(path.read_text())
    data['sessions'] = []
    path.write_text(json.dumps(data))
    before = path.read_bytes()
    with pytest.raises(ValueError):
        store.save_graph_run_context(sid, 'graph', {}, research_run_id='research')
    assert path.read_bytes() == before


def test_graph_context_write_is_rejected_on_read_only_store(tmp_path):
    path = tmp_path / 'chat.json'
    path.write_text('{broken')
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.save_graph_run_context('s', 'g', {}, research_run_id='r')
    assert path.read_text() == '{broken'
