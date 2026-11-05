import json
import sqlite3
from unittest.mock import MagicMock
import pytest
from fastapi.testclient import TestClient
import webapp.server as server
from webapp.chat_store import ChatStore
_real_run_market_plan_graph = server._run_market_plan_graph
@pytest.mark.parametrize(('question', 'category'), [('不要搜索，分析大盘行情', 'market_analysis'), ('今日行情如何', 'invalid_json'), ('今日行情如何', 'failure'), ('股市怎样', 'failure'), ('大盘指数', 'failure'), *[(q, c) for q in ('今日大盘行情如何', '今天股市怎么样', '今日指数如何', '行情', '股市怎样', '大盘指数', '看看今天股市行情', '请问股市如何') for c in ('non_financial', 'financial_knowledge')]])
def test_broad_market_intent_failure_reaches_real_graph_and_persists(tmp_path, monkeypatch, question, category):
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
    elif category == 'invalid_json':
        ai.chat.return_value = {'content': 'not json'}
    else:
        ai.chat.return_value = {'content': json.dumps(dict(category=category, subject_kind='broad_market' if category == 'market_analysis' else 'none', subject_name='', stock_code='', task_kind='recap' if category == 'market_analysis' else 'none' if category == 'non_financial' else 'explain', time_expression='', needs_clarification=False, clarification_question=''))}
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server, 'rag_qa', SyntheticQA())
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda _cfg: [])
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
    assert ai.chat.call_count == 1
    assert len(calls) == 4, f'unexpected synthetic market provider calls: {calls}; events={events}'
    assert runtimes[0].budget.snapshot()['market'] == len(calls)
    assert run['scope']['source_policy']['market_data']
    assert run['tool_policy']['source_policy']['market_data']
    with sqlite3.connect(tmp_path / 'graph.sqlite3') as db:
        rows = db.execute("SELECT provider, category, status FROM agent_source_call_ledger WHERE run_id = ?", (run['id'],)).fetchall()
    assert len(rows) == 4
    assert all(row[1:] == ('market', 'success') for row in rows)
    assert run['execution_plan']['market_window']['start_date'] == today
    assert sum(step['kind'] == 'market_indices' for step in run['execution_steps']) == 1
    assert run['tool_artifacts']
    assert run['status'] in {'completed', 'partial'}
    assert run['verification_report']['status'] == 'passed'
    assert any(message.get('run') == run for message in ChatStore(str(tmp_path / 'sessions.json')).get_session(session['id'])['messages'])


def test_math_index_context_preserves_non_financial_asgi(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from langchain_core.language_models.fake_chat_models import FakeListChatModel
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    monkeypatch.setattr(server, 'build_previous_turn_context', lambda _: SimpleNamespace(to_prompt_text=lambda: '接下来解释数学术语，我会逐个发送词语'))
    payload = dict(category='non_financial', subject_kind='none', subject_name='', stock_code='', task_kind='none', time_expression='', needs_clarification=False, clarification_question='')
    ai = MagicMock(api_key='synthetic', chat=MagicMock(return_value={'content': json.dumps(payload)}))
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: []))
    monkeypatch.setattr(server, 'rag_qa', None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False)))
    monkeypatch.setattr(server, 'create_chat_model', lambda **_: FakeListChatModel(responses=['指数是数学术语。']))
    market = MagicMock(side_effect=AssertionError('must not route mathematics to market'))
    monkeypatch.setattr(server, '_run_market_plan_graph', market)
    real_analyze = server._analyze_chat_intent
    classifications = []
    def capture_analysis(question, context):
        result = real_analyze(question, context)
        classifications.append(result.category)
        return result
    monkeypatch.setattr(server, '_analyze_chat_intent', capture_analysis)
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': '指数', 'session_id': session['id'], 'use_mcp': False})
    assert response.status_code == 200
    market.assert_not_called()
    assert classifications == ['non_financial']
    assert '接下来解释数学术语' in str(ai.chat.call_args)
