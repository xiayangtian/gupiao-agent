from unittest.mock import patch
import pytest
from webapp.chat_store import ChatStore, ChatStoreReadOnlyError


def test_projection_delete_preserves_other_sessions_and_is_idempotent(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    other = store.create_session()['id']
    assert store.save_graph_run_context(sid, 'g', {}, research_run_id='r')
    store.delete_research_session_projection(sid)
    assert store.get_session(sid) is None
    assert store.get_session(other)
    assert 'g' not in ChatStore(store.path).fresh_authority_data()['graph_run_contexts']
    store.delete_research_session_projection(sid)


def test_projection_delete_failure_disables_later_writes(tmp_path):
    store = ChatStore(str(tmp_path / 'chat.json'))
    sid = store.create_session()['id']
    with patch.object(store, '_save', side_effect=OSError('synthetic')):
        with pytest.raises(OSError):
            store.delete_research_session_projection(sid)
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
