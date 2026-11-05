import json
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient
import webapp.server as server
from webapp.chat_store import ChatStore
_real_run_market_plan_graph = server._run_market_plan_graph
def test_local_only_market_has_no_external_calls(tmp_path, monkeypatch):
    question = '仅基于本地，不要联网，分析今日大盘行情'
    category = 'market_analysis'
    import datetime
    calls = []
    today = datetime.datetime.now(server.ZoneInfo('Asia/Shanghai')).date().isoformat()
    class SyntheticQA:
        def answer_from_context(self, _question, **_kwargs):
            yield {'type': 'done', 'answer': '已查询大盘行情。', 'market_claims': [],
                   'market_draft_error': '', 'model': 'synthetic'}
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    ai = MagicMock(api_key='synthetic')
    if category == 'failure':
        ai.chat.side_effect = ValueError('synthetic invalid model response')
    else:
        ai.chat.return_value = {'content': json.dumps(dict(category=category, subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='', needs_clarification=False, clarification_question=''))}
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server, 'rag_qa', SyntheticQA())
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    discoveries = []
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda cfg: (discoveries.append('discovery') if cfg.mcp_tools else None) or [])
    runtimes = []
    def run_market_graph(**kwargs):
        runtimes.append(kwargs['budget_runtime'])
        return _real_run_market_plan_graph(**kwargs)
    monkeypatch.setattr(server, '_run_market_plan_graph', run_market_graph)
    def kline(symbol, **kwargs):
        calls.append((symbol, kwargs))
        return [{'date': today, 'open': 100, 'close': 101, 'high': 102, 'low': 99, 'volume': 1000}]
    monkeypatch.setattr(server.tencent_quote, 'kline', kline)
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': False})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    assert calls == [], f'external Tencent calls: {calls}; events={events}'
    assert discoveries == []


@pytest.mark.parametrize('question', ['分析今日大盘行情', '不要搜索，分析今日大盘行情', '不仅本地企业受影响，海外企业也受影响，请分析大盘行情', '不仅仅本地企业受影响，海外企业也受影响，请分析大盘行情'])
def test_mcp_disabled_keeps_tencent_and_freezes_market_contract(tmp_path, monkeypatch, question):
    discovery_enabled = question.startswith('不仅本地')
    category = 'market_analysis'
    import datetime
    calls = []
    today = datetime.datetime.now(server.ZoneInfo('Asia/Shanghai')).date().isoformat()
    class SyntheticQA:
        def answer_from_context(self, _question, **_kwargs):
            yield {'type': 'done', 'answer': '已查询大盘行情。', 'market_claims': [],
                   'market_draft_error': '', 'model': 'synthetic'}
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    ai = MagicMock(api_key='synthetic')
    if category == 'failure':
        ai.chat.side_effect = ValueError('synthetic invalid model response')
    else:
        ai.chat.return_value = {'content': json.dumps(dict(category=category, subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='', needs_clarification=False, clarification_question=''))}
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server, 'rag_qa', SyntheticQA())
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=discovery_enabled, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    discoveries = []
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda cfg: (discoveries.append('discovery') if cfg.mcp_tools else None) or [])
    runtimes = []
    def run_market_graph(**kwargs):
        runtimes.append(kwargs['budget_runtime'])
        return _real_run_market_plan_graph(**kwargs)
    monkeypatch.setattr(server, '_run_market_plan_graph', run_market_graph)
    def kline(symbol, **kwargs):
        calls.append((symbol, kwargs))
        return [{'date': (datetime.date.fromisoformat(today) - datetime.timedelta(days=1)).isoformat(), 'open': 100, 'close': 100, 'high': 102, 'low': 99, 'volume': 1000}, {'date': today, 'open': 100, 'close': 101, 'high': 102, 'low': 99, 'volume': 1000}]
    monkeypatch.setattr(server.tencent_quote, 'kline', kline)
    monkeypatch.setattr(server, 'load_a_share_index_kline', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('unexpected provider')))
    monkeypatch.setattr(server, 'load_baostock_index_kline', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('unexpected provider')))
    monkeypatch.setattr(server.market_data_mcp, 'call_tool', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('unexpected provider')))
    monkeypatch.setattr(server, 'get_market_snapshot', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('unexpected provider')))
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': discovery_enabled})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    assert len(calls) == 4
    assert discoveries == (['discovery'] if discovery_enabled else [])
    assert runtimes[0].budget.snapshot()['market'] == 4
    assert run['scope']['source_policy']['market_data'] is True
    assert run['tool_policy']['source_policy']['market_data'] is True
    assert any(message.get('run') == run for message in server.chat_store.get_session(session['id'])['messages'])
    import sqlite3
    with sqlite3.connect(tmp_path / 'graph.sqlite3') as db:
        rows = db.execute("SELECT provider, category FROM agent_source_call_ledger WHERE run_id = ?", (run['id'],)).fetchall()
    assert rows == [('tencent', 'market')] * 4
    reopened = ChatStore(str(tmp_path / 'sessions.json'))
    assert any(message.get('run') == run for message in reopened.get_session(session['id'])['messages'])


def test_local_only_scope_resolution_does_not_start_index_or_query_industry(monkeypatch, tmp_path):
    index = MagicMock()
    index.is_valid_code.return_value = True
    index.company_name.return_value = 'Synthetic'
    monkeypatch.setattr(server, 'stock_index', index)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    industry = MagicMock(side_effect=AssertionError('external industry call'))
    monkeypatch.setattr(server, '_resolve_company_industry', industry)
    resolver = server._build_scope_resolver(local_only=True)
    assert resolver._company_code_resolver('仅本地 600519') == '600519'
    assert resolver._industry('600519') is None
    index.start.assert_not_called()
    industry.assert_not_called()
