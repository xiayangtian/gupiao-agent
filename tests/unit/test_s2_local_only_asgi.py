import json
import sqlite3
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
import webapp.server as server
from webapp.chat_store import ChatStore


@pytest.mark.parametrize('question', ['不要联网，分析大盘行情', '仅本地，分析大盘行情', '只使用本地资料，分析大盘行情', '不仅本地，还请仅本地资料，分析大盘行情', '不仅仅本地企业受影响，海外企业也受影响，但仅本地资料，请分析大盘行情'])
def test_local_only_real_entry_makes_no_external_calls(tmp_path, monkeypatch, question):
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    payload = dict(category='market_analysis', subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='', needs_clarification=False, clarification_question='')
    monkeypatch.setattr(server, 'ai_client', MagicMock(api_key='synthetic', chat=MagicMock(return_value={'content': json.dumps(payload)})))
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=True, mcp_tools=True)))
    calls = []
    monkeypatch.setattr(server.tencent_quote, 'kline', lambda *a, **kw: calls.append(('tencent', a)))
    monkeypatch.setattr(server.market_data_mcp, 'list_tools', lambda **kw: calls.append(('discovery', kw)))
    monkeypatch.setattr(server.market_data_mcp, 'call_tool', lambda *a, **kw: calls.append(('mcp', a)))
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': True})
    assert response.status_code == 200
    assert calls == []
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next(event['run'] for event in events if isinstance(event, dict) and event.get('run'))
    assert not run['scope']['source_policy']['market_data']
    assert not run['tool_policy']['source_policy']['market_data']
    assert any(message.get('run') == run for message in ChatStore(str(tmp_path / 'sessions.json')).get_session(session['id'])['messages'])
    with sqlite3.connect(tmp_path / 'graph.sqlite3') as db:
        rows = db.execute("SELECT count(*) FROM agent_source_call_ledger WHERE category IN ('market', 'web')").fetchone()[0]
    assert rows == 0

@pytest.mark.parametrize('question,expected', [
    ('仅本地，分析大盘', True), ('仅基于本地分析', True), ('不要联网', True),
    ('不仅本地企业受影响，海外企业也受影响，请分析大盘行情', False),
    ('不仅仅本地企业受影响，海外企业也受影响，请分析大盘行情', False),
    ('不仅仅本地企业受影响，但仅本地资料', True),
    ('分析本地PDF报告', False),
    ('不只使用本地资料，还参考海外资料', False),
    ('不只使用本地资料，还请仅本地资料', True),
    ('只使用本地资料', True), ('不要搜索大盘', False), ('本地企业行情', False), ('分析大盘', False),
])
def test_local_only_detection_is_explicit(question, expected):
    from webapp.chat_answer_depth import external_sources_are_explicitly_disabled
    assert external_sources_are_explicitly_disabled(question) is expected

@pytest.mark.parametrize('question,expected', [
    ('并非只使用本地资料，还要参考海外资料', False),
    ('不是只使用本地资料', False),
    ('并非只使用本地资料，但仅本地', True),
    ('不是只使用本地资料，但仅本地', True),
    ('并非仅本地', False), ('不是仅本地', False),
    ('不要只使用海外资料，只使用本地资料', True),
])
def test_direct_negation_does_not_hide_later_restriction(question, expected):
    from webapp.chat_answer_depth import external_sources_are_explicitly_disabled
    assert external_sources_are_explicitly_disabled(question) is expected


@pytest.mark.parametrize('question', ['并非只使用本地资料，还要参考海外资料，分析大盘行情', '不是只使用本地资料，分析大盘行情', '不仅仅本地企业受影响，海外企业也受影响，请分析大盘行情'])
def test_negated_local_only_real_entry_keeps_external_sources(tmp_path, monkeypatch, question):
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    payload = dict(category='market_analysis', subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='', needs_clarification=False, clarification_question='')
    monkeypatch.setattr(server, 'ai_client', MagicMock(api_key='synthetic', chat=MagicMock(return_value={'content': json.dumps(payload)})))
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=True)))
    calls = []
    monkeypatch.setattr(server, '_mcp_tool_defs_ready', False)
    monkeypatch.setattr(server, '_mcp_tool_defs_cache', None)
    monkeypatch.setattr(server.market_data_mcp, 'list_tools', lambda **kw: calls.append('discovery') or [])
    monkeypatch.setattr(server.market_data_mcp, 'call_tool', lambda *a, **kw: {})
    monkeypatch.setattr(server.tencent_quote, 'kline', lambda *a, **kw: [])
    monkeypatch.setattr(server.tencent_quote, 'realtime', lambda *a, **kw: [])
    monkeypatch.setattr(server.tencent_quote, 'index', lambda *a, **kw: [])
    monkeypatch.setattr(server, 'load_a_share_index_kline', lambda *a, **kw: [])
    monkeypatch.setattr(server, 'load_baostock_index_kline', lambda *a, **kw: [])
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': True})
    assert response.status_code == 200
    assert 'discovery' in calls
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next(event['run'] for event in events if isinstance(event, dict) and event.get('run'))
    assert run['scope']['source_policy']['market_data']
