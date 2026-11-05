import json
import sqlite3
from datetime import date
from unittest.mock import MagicMock

from fastapi.testclient import TestClient
import pytest
import webapp.server as server
from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_policy import QuestionRoute
from webapp.chat_request_resolution import ResolvedRequest
from webapp.chat_time import MarketWindow
from webapp.chat_store import ChatStore


@pytest.mark.parametrize('period', ['daily', 'weekly'])
@pytest.mark.parametrize('condition', ['allowed', 'only_daily', 'undiscovered', 'not_whitelisted', 'window', 'breaker', 'disabled', 'local'])
def test_market_overview_contract_and_execution(tmp_path, monkeypatch, condition, period):
    names = ['stock_zt_pool', 'stock_sector_fund_flow_rank']
    calls = []
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', False)
    store = ChatStore(str(tmp_path / 'sessions.json'))
    monkeypatch.setattr(server, 'chat_store', store)
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    monkeypatch.setattr(server, 'ai_client', MagicMock(api_key='synthetic'))
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, '_analyze_chat_intent', lambda *_: ChatIntentAnalysis(
        'market_analysis', 'none', 'broad_market', '', 'recap', '', False, ''))
    window = MarketWindow('近5个交易日', 'rolling_trading_days', date(2026, 10, 26), date(2026, 10, 30), 10 if condition == 'window' else 5)
    if period == 'daily' and condition != 'window':
        window = MarketWindow('今日', 'explicit', date(2026, 10, 30), date(2026, 10, 30), 1)
    question = '仅基于本地，不要联网，分析大盘复盘' if condition == 'local' else '分析近五交易日大盘复盘'
    monkeypatch.setattr(server, 'resolve_chat_request', lambda *_args, **_kwargs: ResolvedRequest(
        QuestionRoute('market_recap', False, True), question, window, None, 'explicit', frozenset({'market_recap'})))
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    class QA:
        def answer_from_context(self, *_args, **_kwargs):
            yield {'type': 'done', 'answer': '市场数据有限。', 'market_claims': [], 'market_draft_error': '', 'model': 'synthetic'}
    monkeypatch.setattr(server, 'rag_qa', QA())
    cfg = server.RagConfig(web_search=False, mcp_tools=True, mcp_max_tool_calls=9,
                           mcp_tool_whitelist=(names[:1] if condition == 'not_whitelisted' else names[1:] if condition == 'only_daily' else names))
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: cfg))
    monkeypatch.setattr(server, '_mcp_tool_defs_ready', False)
    monkeypatch.setattr(server, '_mcp_tool_defs_cache', None)
    monkeypatch.setattr(server, '_mcp_tool_input_schemas', {})
    monkeypatch.setattr(server.mcp_breaker, 'allow', lambda: condition != 'breaker')
    registry = [{'name': n, 'description': 'synthetic', 'input_schema': {'type': 'object', 'properties': {}}}
                for n in (names[:1] if condition == 'undiscovered' else names[1:] if condition == 'only_daily' else names)]
    monkeypatch.setattr(server.market_data_mcp, 'list_tools', lambda **_: registry)
    def call_tool(name, arguments, **_kwargs):
        calls.append((name, arguments))
        return json.dumps({'data': [{'date': '2026-10-30', 'name': 'synthetic', 'value': 1}]})
    monkeypatch.setattr(server.market_data_mcp, 'call_tool', call_tool)
    monkeypatch.setattr(server.tencent_quote, 'kline', lambda *_args, **_kwargs: [
        {'date': '2026-10-26', 'open': 100, 'close': 101, 'high': 102, 'low': 99, 'volume': 1000},
        {'date': '2026-10-30', 'open': 101, 'close': 102, 'high': 103, 'low': 100, 'volume': 1000}])
    monkeypatch.setattr(server, 'get_market_snapshot', lambda *_: {'data': []})
    session = store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': condition != 'disabled'})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next(event['run'] for event in events if isinstance(event, dict) and event.get('run'))
    allowed = set(run['tool_policy']['allowed_tools'])
    with sqlite3.connect(tmp_path / 'graph.sqlite3') as db:
        rows = db.execute("SELECT provider, operation, status, content FROM agent_source_call_ledger WHERE run_id = ? AND provider = 'mcp'", (run['id'],)).fetchall()
    assert any(message.get('run') == run for message in ChatStore(str(tmp_path / 'sessions.json')).get_session(session['id'])['messages'])
    if condition == 'allowed' or (condition == 'only_daily' and period == 'daily'):
        expected = [names[1]] if period == 'daily' else [names[0], names[0], names[1]]
        assert allowed == set(expected)
        assert [name for name, _ in calls] == expected
        assert sorted(row[1] for row in rows) == sorted(name for name, _ in calls)
        assert all(row[2] == 'success' and 'synthetic' in row[3] for row in rows)
    else:
        assert not (set(names) & allowed)
        assert calls == [] and rows == []
        if condition == 'local':
            assert not run['scope']['source_policy']['market_data']
            assert not run['tool_policy']['source_policy']['market_data']
