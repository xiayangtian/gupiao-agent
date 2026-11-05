"""Offline ASGI acceptance of the new-request web permission boundary."""
import json
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import FakeListChatModel

import webapp.server as server
from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_store import ChatStore


@pytest.mark.parametrize('web_config,available,company', [
    (False, True, False), (True, False, False), (True, True, True),
])
def test_web_permission_through_real_chat_entry(tmp_path, monkeypatch, web_config, available, company):
    calls = []
    discovery = []
    definitions = []
    registries = []
    class FakeWeb:
        def __init__(self, **_kwargs):
            self.available = available
        def search(self, *args, **kwargs):
            calls.append((args, kwargs))
            raise AssertionError('web provider must not be called')
    monkeypatch.setattr(server, 'TavilyWebSearch', FakeWeb)
    monkeypatch.setattr(server, 'DeepSeekWebSearch', FakeWeb)
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: discovery.append(True) or [])
    real_defs = server._build_chat_tool_defs
    def observe_defs(cfg):
        result = real_defs(cfg)
        definitions.append(result or [])
        return result
    monkeypatch.setattr(server, '_build_chat_tool_defs', observe_defs)
    real_registry = server._build_langgraph_web_registry
    def observe_registry(**kwargs):
        registries.append(True)
        return real_registry(**kwargs)
    monkeypatch.setattr(server, '_build_langgraph_web_registry', observe_registry)
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: ['600519:2024:annual'] if company else []))
    monkeypatch.setattr(server, 'stock_index', MagicMock(company_name=lambda _: 'Synthetic Company', is_valid_code=lambda _: True))
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(
        web_search=web_config, mcp_tools=False, mcp_max_tool_calls=4, top_k=4)))
    analysis = ChatIntentAnalysis('market_analysis', 'other', '黄金', '', 'attribution', '今日', False, '')
    monkeypatch.setattr(server, '_analyze_chat_intent', lambda *_: analysis)
    plan = {'objective': 'Synthetic web', 'source_mode': 'general_web',
            'steps': [{'id': 'web', 'kind': 'web_search', 'required': True, 'depends_on': []},
                      {'id': 'answer', 'kind': 'answer', 'required': True, 'depends_on': ['web']}],
            'acceptance': ['synthetic'], 'search_query': 'synthetic news'}
    ai = MagicMock(api_key='synthetic')
    ai.chat.return_value = {'content': json.dumps(plan)}
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, 'create_chat_model', lambda **_: FakeListChatModel(responses=['Synthetic answer.']))
    routes = []
    real_route = server.resolve_agent_route
    def observe_route(**kwargs):
        route = real_route(**kwargs)
        routes.append((kwargs, route))
        return route
    monkeypatch.setattr(server, 'resolve_agent_route', observe_route)
    session = server.chat_store.create_session()
    body = {'question': '黄金为什么大跌', 'session_id': session['id'], 'use_mcp': False}
    if company:
        body.update(scope_mode='company_only', focus_report={'code': '600519', 'period': '2024'})
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json=body)
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    assert response.status_code == 200 and run and routes, events
    assert calls == [] and discovery == [] and registries == []
    assert definitions
    names = [item.get('function', {}).get('name') for item in definitions[0]]
    assert ('web_search' in names) is company
    assert not run['scope']['source_policy']['web']
    assert not run['tool_policy']['source_policy']['web']
    assert 'web_search' not in run['tool_policy']['allowed_tools']
    assert run['scope'] == routes[-1][0]['scope']
    assert run['tool_policy'] == routes[-1][0]['tool_policy']
    if company:
        assert ai.chat.call_count >= 1  # real planner consumed the synthetic web plan
        assert routes[-1][0]['source_mode'] == 'general_web'
        assert routes[-1][1] == 'blocked'
        assert run['scope']['mode'] == 'company_only'
        assert [item['code'] for item in run['scope']['companies']] == ['600519']
        assert run['scope']['report_ids'] == ['600519:2024:annual']
        assert run['status'] == 'failed'
        assert any(event.get('code') == 'agent_route_blocked' for event in events)
    else:
        assert routes[-1][1] == 'direct_knowledge'
        assert run['status'] in ('completed', 'partial')
    reopened = ChatStore(str(tmp_path / 'sessions.json'))
    assert any(message.get('run') == run for message in reopened.get_session(session['id'])['messages'])
