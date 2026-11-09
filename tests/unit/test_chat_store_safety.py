import json
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from webapp.chat_store import ChatStore, ChatStoreReadOnlyError
from webapp.chat_models import AnswerRun


def valid_session():
    return {"id": "valid", "title": "安全历史", "messages": [{"role": "user", "content": "旧消息"}],
            "created_at": "2026-01-01", "updated_at": "2026-01-01"}


def pending():
    return {"version": "v1", "created_at": datetime.now(timezone.utc).isoformat(), "missing_field": "window",
            "intent": "market_trend", "company_code": "600660", "market_window": None,
            "financial_period": None, "question": "走势"}


@pytest.mark.parametrize("raw", [b'{broken', b'[]', b'{"sessions": "wrong"}'])
def test_invalid_existing_file_is_not_replaced(tmp_path, raw):
    path = tmp_path / 'sessions.json'
    path.write_bytes(raw)
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.read_bytes() == raw


def test_dangling_symlink_is_not_treated_as_new_file(tmp_path):
    path = tmp_path / 'sessions.json'
    path.symlink_to(tmp_path / 'unavailable.json')
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.is_symlink()


def test_existing_symlink_is_readable_but_never_replaced(tmp_path):
    target = tmp_path / 'target.json'
    target.write_text(json.dumps({'sessions': [valid_session()]}))
    path = tmp_path / 'sessions.json'
    path.symlink_to(target)
    before = target.read_bytes()
    store = ChatStore(str(path))
    assert store.get_session('valid') is not None
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.is_symlink() and target.read_bytes() == before


def test_missing_file_still_creates_session(tmp_path):
    path = tmp_path / 'sessions.json'
    store = ChatStore(str(path))
    assert store.create_session()['id']
    assert path.exists()


@pytest.mark.parametrize('bad', [None, {'id': 'bad', 'messages': 'wrong'}, {'id': 'bad', 'messages': [{'role': []}]}])
def test_bad_session_preserves_valid_and_blocks_all_writes(tmp_path, bad):
    path = tmp_path / 'sessions.json'
    data = {'sessions': [valid_session(), bad], 'supplements': {}, 'research_runs': {}}
    raw = json.dumps(data, ensure_ascii=False).encode()
    path.write_bytes(raw)
    store = ChatStore(str(path))
    assert store.get_session('valid')['messages'][0]['content'] == '旧消息'
    before = store.get_session('valid')
    hook = Mock()
    store.add_session_delete_hook(hook)
    actions = [
        lambda: store.create_session(), lambda: store.rename_session('valid', 'changed'),
        lambda: store.delete_session('valid'),
        lambda: store.append_messages('valid', [{'role': 'user', 'content': 'new'}]),
        lambda: store.append_turn('valid', question='q', run=AnswerRun(content='a', status='completed')),
        lambda: store.save_pending('valid', pending()),
        lambda: store.consume_pending('valid', now=datetime.now(timezone.utc), expected_version='v1'),
        lambda: store.clear_pending('valid'),
        lambda: store.save_research_run('valid', None),
        lambda: store.append_clarification('valid', 'q', 'a', pending()),
        lambda: store.save_supplement({'id': 's', 'session_id': 'valid'}),
    ]
    for action in actions:
        with pytest.raises(ChatStoreReadOnlyError):
            action()
        assert store.get_session('valid') == before
        assert path.read_bytes() == raw
    hook.assert_not_called()


@pytest.mark.parametrize('field,value', [('supplements', []), ('supplements', {'x': None}), ('research_runs', []), ('research_runs', {'x': None})])
def test_malformed_auxiliary_state_disables_writes(tmp_path, field, value):
    data = {'sessions': [valid_session()], field: value}
    path = tmp_path / 'sessions.json'
    path.write_text(json.dumps(data, ensure_ascii=False))
    before = path.read_bytes()
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.read_bytes() == before


def test_unexpected_session_parse_error_preserves_other_sessions(tmp_path, monkeypatch):
    path = tmp_path / 'sessions.json'
    path.write_text(json.dumps({'sessions': [valid_session(), {'id': 'bad', 'messages': []}]}))
    before = path.read_bytes()
    original = ChatStore._normalize_session
    def normalize(cls, session):
        if session['id'] == 'bad':
            raise RuntimeError('internal detail')
        return original(session)
    monkeypatch.setattr(ChatStore, '_normalize_session', classmethod(normalize))
    store = ChatStore(str(path))
    assert store.get_session('valid') is not None
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.read_bytes() == before


def test_unknown_message_data_makes_store_read_only(tmp_path):
    session = valid_session()
    session['messages'][0]['future_field'] = {'not': 'discarded'}
    path = tmp_path / 'sessions.json'
    path.write_text(json.dumps({'sessions': [session]}))
    before = path.read_bytes()
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.read_bytes() == before


def test_duplicate_json_keys_are_not_silently_overwritten(tmp_path):
    path = tmp_path / 'sessions.json'
    raw = b'{"sessions": [], "sessions": []}'
    path.write_bytes(raw)
    with pytest.raises(ChatStoreReadOnlyError):
        ChatStore(str(path)).create_session()
    assert path.read_bytes() == raw


def test_unreadable_file_is_not_treated_as_missing(tmp_path, monkeypatch):
    import builtins
    path = tmp_path / 'sessions.json'
    raw = b'{"sessions": []}'
    path.write_bytes(raw)
    real_open = builtins.open
    def fail_open(name, *args, **kwargs):
        if name == str(path):
            raise PermissionError('secret path')
        return real_open(name, *args, **kwargs)
    monkeypatch.setattr(builtins, 'open', fail_open)
    store = ChatStore(str(path))
    with pytest.raises(ChatStoreReadOnlyError):
        store.create_session()
    assert path.read_bytes() == raw


def test_unknown_top_level_fields_preserved_on_normal_write(tmp_path):
    path = tmp_path / 'sessions.json'
    path.write_text(json.dumps({'sessions': [valid_session()], 'future': {'nested': 1}}))
    store = ChatStore(str(path))
    store.create_session()
    assert json.loads(path.read_text())['future'] == {'nested': 1}


def test_read_only_http_stream_and_session_operations_are_safe(tmp_path, monkeypatch):
    import webapp.server as server
    path = tmp_path / 'sessions.json'
    raw = json.dumps({'sessions': [valid_session(), None]}, ensure_ascii=False).encode()
    path.write_bytes(raw)
    store = ChatStore(str(path))
    monkeypatch.setattr(server, 'chat_store', store)
    with TestClient(server.app) as client:
        assert client.get('/api/chat/sessions').status_code == 200
        for method, url, body in [('post', '/api/chat/sessions', None),
                                  ('delete', '/api/chat/sessions/valid', None),
                                  ('post', '/api/chat/stream', {'session_id': 'valid', 'question': '测试'})]:
            response = client.request(method, url, json=body)
            assert response.status_code == 503
            assert str(path) not in response.text and '旧消息' not in response.text
    assert path.read_bytes() == raw
