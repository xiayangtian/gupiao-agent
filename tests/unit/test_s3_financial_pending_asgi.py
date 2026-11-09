"""Offline request probes for the stage-one source-routing regression."""
import json
import os
import socket
import subprocess
import sys
from unittest.mock import MagicMock

# Disable tracing before application imports, without changing neighboring tests' environment.
_tracing_env = {
    'LANGSMITH_TRACING': 'false', 'LANGCHAIN_TRACING_V2': 'false',
    'LANGSMITH_API_KEY': '', 'LANGCHAIN_API_KEY': '',
    'LANGSMITH_ENDPOINT': '', 'LANGCHAIN_ENDPOINT': '',
}
_original_env = {name: os.environ.get(name) for name in _tracing_env}
try:
    os.environ.update(_tracing_env)
    import pytest
    from fastapi.testclient import TestClient
    from langchain_core.language_models.fake_chat_models import FakeListChatModel

    import webapp.server as server
    from webapp.chat_intent import ChatIntentAnalysis
    from webapp.chat_store import ChatStore
    from webapp.execution_plan import ExecutionPlan
    from webapp.execution_planner import PlanningResult
finally:
    for _name, _value in _original_env.items():
        if _value is None:
            os.environ.pop(_name, None)
        else:
            os.environ[_name] = _value


_real_build_langgraph_request = server._build_langgraph_request
_real_run_market_plan_graph = server._run_market_plan_graph


@pytest.fixture(autouse=True)
def offline_entry_boundaries(monkeypatch):
    attempts = []
    def no_network(*args, **kwargs):
        attempts.append(1)
        raise AssertionError('offline test forbids network connections')
    def fake_provider_boundary(*args, **kwargs):
        raise RuntimeError('synthetic provider boundary: no source execution')
    monkeypatch.setattr(socket.socket, 'connect', no_network)
    monkeypatch.setattr(socket.socket, 'connect_ex', no_network)
    monkeypatch.setattr(socket.socket, 'sendto', no_network)
    monkeypatch.setattr(socket, 'getaddrinfo', no_network)
    monkeypatch.setattr(server, '_run_market_plan_graph', fake_provider_boundary)
    monkeypatch.setattr(server, '_build_langgraph_request', fake_provider_boundary)
    yield
    assert len(attempts) == 0, f'socket connection attempts: {len(attempts)}'


@pytest.mark.parametrize(('reply', 'category'), [('25年', 'unclear'), ('25年', 'non_financial'), ('25年', 'non_financial_expired'), ('25年', 'non_financial_unverified'), ('天气怎么样', 'non_financial'), ('2025年', 'unclear'), ('2025年报', 'unclear'), ('2025年半年度', 'unclear'), ('2025-01-01至2025-06-30', 'unclear'), ('25年', 'code'), ('25年', 'cold_local'), ('25年', 'expired_cold'), ('25年', 'market_cold'), ('2025年和2025年', 'unclear'), ('2024年至2025年', 'unclear'), ('2024年和2025年', 'unclear'), ('2024年和2025年', 'financial_report'), ('2024年第一季度和第二季度', 'unclear'), ('2024年第一季度和第二季度', 'financial_report'), ('2025年至2024年', 'unclear'), ('2024年至2025年及2023年', 'financial_report')])
def test_financial_pending_short_year_reaches_pdf_graph(tmp_path, monkeypatch, reply, category):
    from financial_report_fetcher.rag.qa import RagQA
    import webapp.chat_evidence as chat_evidence
    report_id = '600900:2025:annual'
    (tmp_path / 'synthetic.pdf').write_bytes(b'%PDF-1.4 synthetic')
    monkeypatch.setattr(chat_evidence, '_history_pdf_filenames', lambda *_: {'600900:2025': 'synthetic.pdf'})
    monkeypatch.setattr(server, 'ANALYSIS_DIR', str(tmp_path))
    calls = []
    class SyntheticRetrievalStore:
        def query(self, question, *, top_k, where):
            calls.append((question, where))
            return [{'id': report_id + '#p3', 'report_id': report_id, 'source': 'pdf',
                     'section': '经营情况', 'page': 3, 'text': '长江电力营业收入增长。'}]
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    monkeypatch.setattr(server, 'ai_client', MagicMock(api_key='synthetic'))
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    model_category = 'non_financial' if category.startswith('non_financial') else 'unclear' if category in {'code', 'cold_local', 'expired_cold', 'market_cold'} else category
    payloads = [dict(category='financial_report', subject_kind='equity', subject_name='长江电力', stock_code='', task_kind='report_trend', time_expression='', needs_clarification=False, clarification_question=''),
                dict(category=model_category, subject_kind='equity' if category == 'financial_report' else 'none', subject_name='', stock_code='', task_kind='report_trend' if category == 'financial_report' else 'none', time_expression='', needs_clarification=model_category == 'unclear', clarification_question='请明确问题' if model_category == 'unclear' else '')]
    server.ai_client.chat.side_effect = [{'content': json.dumps(payload)} for payload in payloads]
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: [report_id]))
    monkeypatch.setattr(server, 'rag_qa', RagQA(store=SyntheticRetrievalStore(), ai_client=None, top_k=3, context_window_strategy='legacy'))
    from webapp.autocomplete import StockIndex
    index = StockIndex(None)
    index._entries = [('600900', '长江电力'), ('600519', '贵州茅台')]
    index._ready.set()
    monkeypatch.setattr(server, 'stock_index', index)
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda _cfg: [])
    plan = ExecutionPlan.from_dict({'objective': 'Synthetic report', 'source_mode': 'local_evidence',
        'steps': [{'id': 's0', 'kind': 'retrieve', 'required': True, 'depends_on': []},
                  {'id': 'answer', 'kind': 'answer', 'required': True, 'depends_on': ['s0']}],
        'acceptance': ['synthetic report']})
    monkeypatch.setattr(server.ExecutionPlanner, 'plan', lambda *_a, **_k: PlanningResult('validated', plan))
    monkeypatch.setattr(server, '_build_langgraph_request', _real_build_langgraph_request)
    monkeypatch.setattr(server, 'create_chat_model', lambda **_kwargs: FakeListChatModel(responses=['长江电力营业收入增长[1]。']))
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        first = client.post('/api/chat/stream', json={'question': '600900增长怎么样' if category == 'code' else '长江电力增长怎么样，仅本地' if category == 'cold_local' else '长江电力增长怎么样', 'session_id': session['id'], 'use_mcp': False})
        pending = server.chat_store.get_session(session['id'])['pending_clarification']
        assert pending and pending['missing_field'] == 'window' and pending['company_code'] == '600900', (first.text, pending)
        if category in {'cold_local', 'expired_cold', 'market_cold'}:
            from webapp.autocomplete import StockIndex
            cold = StockIndex(None)
            cold.start = MagicMock()
            monkeypatch.setattr(server, 'stock_index', cold)
            if category == 'expired_cold':
                pending['created_at'] = '2000-01-01T00:00:00+00:00'
                server.chat_store.save_pending(session['id'], pending)
            if category == 'market_cold':
                pending['intent'] = 'market_trend'
                server.chat_store.save_pending(session['id'], pending)
        if category == 'non_financial_expired':
            pending['created_at'] = '2000-01-01T00:00:00+00:00'
            server.chat_store.save_pending(session['id'], pending)
        elif category == 'non_financial_unverified':
            monkeypatch.setattr(server.stock_index, 'match_company_names', lambda _: [])
        response = client.post('/api/chat/stream', json={'question': reply, 'session_id': session['id'], 'use_mcp': False})
    if category in {'cold_local', 'expired_cold', 'market_cold'}:
        cold.start.assert_not_called()
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    if reply not in ('25年', '2025年', '2025年报', '2025年半年度', '2025-01-01至2025-06-30', '2025年和2025年', '2024年至2025年') or category in {'non_financial_expired', 'non_financial_unverified', 'cold_local', 'expired_cold', 'market_cold'}:
        assert not calls, (response.text, calls)
        assert any(event.get('clarification') is True for event in events if isinstance(event, dict))
        return
    assert len(calls) == 1, (response.text, calls)
    assert calls[0][1] == {'report_id': {'$in': [report_id]}}
    assert run['scope']['companies'][0]['code'] == '600900'
    assert run['retrieval_report_ids'] == [report_id]
    assert run['artifacts'][0]['report_id'] == report_id
    saved = ChatStore(str(tmp_path / 'sessions.json')).get_session(session['id'])
    assert not saved.get('pending_clarification')
    assert any(message.get('run') == run for message in saved['messages'])


@pytest.mark.parametrize('by_name', [False, True, 'multiple', 'unknown'])
def test_pending_company_explicit_switch_does_not_inherit_old_report(tmp_path, monkeypatch, by_name):
    """Exercise two requests and the real session pending slot, not a fabricated resolver input."""
    from financial_report_fetcher.rag.qa import RagQA
    report_id = '600519:2024:annual'
    calls = []
    class SyntheticStore:
        def query(self, question, *, top_k, where):
            calls.append((question, where))
            return []
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'REPORTS_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    ai = MagicMock(api_key='synthetic')
    analyses = [
        dict(category='financial_report', subject_kind='equity', subject_name='长江电力', stock_code='', task_kind='report_trend', time_expression='', needs_clarification=False, clarification_question=''),
        dict(category='financial_report', subject_kind='equity', subject_name='', stock_code='' if by_name else '600519', task_kind='report_trend', time_expression='2024年', needs_clarification=False, clarification_question=''),
    ]
    ai.chat.side_effect = [{'content': json.dumps(value, ensure_ascii=False)} for value in analyses]
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: [report_id, '600900:2025:annual']))
    monkeypatch.setattr(server, 'rag_qa', RagQA(store=SyntheticStore(), ai_client=None, top_k=3, context_window_strategy='legacy'))
    from webapp.autocomplete import StockIndex
    index = StockIndex(None)
    index._entries = [('600900', '长江电力'), ('600519', '贵州茅台')]
    index._ready.set()
    monkeypatch.setattr(server, 'stock_index', index)
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda _cfg: [])
    plan = ExecutionPlan.from_dict({'objective': 'Synthetic report', 'source_mode': 'local_evidence', 'steps': [{'id': 's0', 'kind': 'retrieve', 'required': True, 'depends_on': []}, {'id': 'answer', 'kind': 'answer', 'required': True, 'depends_on': ['s0']}], 'acceptance': ['synthetic report']})
    monkeypatch.setattr(server.ExecutionPlanner, 'plan', lambda *_a, **_k: PlanningResult('validated', plan))
    monkeypatch.setattr(server, '_build_langgraph_request', _real_build_langgraph_request)
    monkeypatch.setattr(server, 'create_chat_model', lambda **_kwargs: FakeListChatModel(responses=['合成回答。']))
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        first = client.post('/api/chat/stream', json={'question': '长江电力增长怎么样', 'session_id': session['id'], 'use_mcp': False})
        pending = server.chat_store.get_session(session['id'])['pending_clarification']
        assert pending and pending['company_code'] == '600900' and pending['missing_field'] == 'window', first.text
        response = client.post('/api/chat/stream', json={'question': ({'multiple': '改问长江电力和贵州茅台2024年财报增长如何', 'unknown': '改问未知别名2024年财报增长如何'}.get(by_name, '改问贵州茅台2024年财报增长如何') if by_name else '改问600519的2024年财报增长如何'), 'session_id': session['id'], 'use_mcp': False})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    if by_name in ('multiple', 'unknown'):
        assert not calls, (response.text, calls)
        assert any(event.get('clarification') is True for event in events if isinstance(event, dict))
        return
    assert calls, (response.text, run)
    assert all('600900' not in json.dumps(call, ensure_ascii=False) and '长江电力' not in call[0] for call in calls), calls
    assert calls[0][1] == {'report_id': {'$in': [report_id]}}
    assert run['scope']['companies'][0]['code'] == '600519'
    assert any(message.get('run') == run for message in server.chat_store.get_session(session['id'])['messages'])

@pytest.mark.parametrize('mode', ['model', 'exception', 'invalid_json', 'ambiguous_exception', 'non_financial', 'knowledge', 'comparison', 'comparison_no_pending', 'short_exception', 'short_non_financial', 'short_knowledge', 'market_pending'])
@pytest.mark.parametrize('short_question', ['行情', '股市怎样'])
def test_financial_pending_new_broad_market_real_graph(tmp_path, monkeypatch, mode, short_question):
    import datetime
    resolutions = []
    real_resolve = server.resolve_chat_request
    def capture_resolution(*args, **kwargs):
        result = real_resolve(*args, **kwargs)
        resolutions.append((kwargs['analysis'], result))
        return result
    monkeypatch.setattr(server, 'resolve_chat_request', capture_resolution)
    today = datetime.datetime.now(server.ZoneInfo('Asia/Shanghai')).date().isoformat()
    calls, runtimes = [], []
    class SyntheticQA:
        def answer_from_context(self, _question, **_kwargs):
            yield {'type': 'done', 'answer': '已查询大盘行情。', 'market_claims': [], 'market_draft_error': '', 'model': 'synthetic'}
    monkeypatch.setenv('CHAT_AGENT_CHECKPOINT_DB_PATH', str(tmp_path / 'graph.sqlite3'))
    monkeypatch.setattr(server, 'DATA_DIR', tmp_path)
    monkeypatch.setattr(server, 'BASE_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'LANGGRAPH_GENERAL_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'LANGGRAPH_MARKET_CHAT_ENABLED', True)
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    first = dict(category='financial_report', subject_kind='equity', subject_name='长江电力', stock_code='', task_kind='report_trend', time_expression='', needs_clarification=False, clarification_question='')
    second = dict(category='market_analysis', subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='今日', needs_clarification=False, clarification_question='')
    ai = MagicMock(api_key='synthetic')
    if mode == 'market_pending':
        first.update(category='market_analysis', task_kind='trend')
        second.update(subject_kind='none', task_kind='trend', time_expression='近五交易日')
    if mode in {'non_financial', 'short_non_financial'}:
        second.update(category='non_financial', subject_kind='none', task_kind='none')
    elif mode in {'knowledge', 'short_knowledge'}:
        second.update(category='financial_knowledge', subject_kind='none', task_kind='explain')
    if mode.startswith('short_'):
        second['time_expression'] = ''
    ai.chat.side_effect = [{'content': json.dumps(first, ensure_ascii=False)}, {'content': json.dumps(second, ensure_ascii=False)} if mode in {'model', 'non_financial', 'knowledge', 'comparison', 'comparison_no_pending', 'short_non_financial', 'short_knowledge', 'market_pending'} else (ValueError('synthetic') if mode in {'exception', 'ambiguous_exception', 'short_exception'} else {'content': '{invalid'})]
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    monkeypatch.setattr(server, 'rag_store', MagicMock(list_report_ids=lambda: ['600900:2025:annual']))
    monkeypatch.setattr(server, 'rag_qa', SyntheticQA())
    from webapp.autocomplete import StockIndex
    index = StockIndex(None)
    index._entries = [('600900', '长江电力'), ('600519', '贵州茅台')]
    index._ready.set()
    monkeypatch.setattr(server, 'stock_index', index)
    monkeypatch.setattr(server, '_mcp_tool_defs', lambda: None)
    monkeypatch.setattr(server.RagConfig, 'load', staticmethod(lambda: server.RagConfig(web_search=False, mcp_tools=False, mcp_max_tool_calls=16, market_recap_max_tool_calls=16, top_k=4)))
    monkeypatch.setattr(server, '_build_chat_tool_defs', lambda _cfg: [])
    def graph(**kwargs):
        runtimes.append(kwargs['budget_runtime'])
        return _real_run_market_plan_graph(**kwargs)
    monkeypatch.setattr(server, '_run_market_plan_graph', graph)
    def kline(symbol, **kwargs):
        calls.append((symbol, kwargs))
        return [{'date': today, 'open': 100, 'close': 101, 'high': 102, 'low': 99, 'volume': 1000}]
    monkeypatch.setattr(server.tencent_quote, 'kline', kline)
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        first_question = '长江电力股价走势近801交易日' if mode == 'market_pending' else '长江电力增长怎么样'
        first_response = client.post('/api/chat/stream', json={'question': first_question, 'session_id': session['id'], 'use_mcp': False})
        pending = server.chat_store.get_session(session['id'])['pending_clarification']
        assert pending and pending['missing_field'] == 'window' and pending['company_code'] == '600900', first_response.text
        if mode == 'comparison_no_pending':
            server.chat_store.clear_pending(session['id'])
        question = ('比较2024年和2025年A股行情' if mode.startswith('comparison') else
                    '今天怎么样' if mode == 'ambiguous_exception' else '近五交易日' if mode == 'market_pending' else short_question if mode.startswith('short_') else '今日行情如何')
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': False})
    prompt = json.loads(ai.chat.call_args.kwargs['messages'][0]['content'])
    assert prompt['current_question'] == question
    assert '长江电力' in prompt['previous_context_data'] and len(prompt['previous_context_data']) <= 8000
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    run = next((event['run'] for event in events if isinstance(event, dict) and event.get('run')), {})
    if mode == 'market_pending':
        assert resolutions[-1][1].consumed_pending_version == pending['version']
        assert resolutions[-1][1].market_window.trading_days == 5
        assert run['scope']['companies'][0]['code'] == '600900'
        assert calls and runtimes
        assert any(message.get('run') == run for message in server.chat_store.get_session(session['id'])['messages'])
        return
    if mode.startswith('comparison'):
        assert resolutions[-1][0].category == 'market_analysis'
        assert getattr(resolutions[-1][1], 'intent', '') not in {'financial_trend', 'report_fact'}
        assert '请只指定一个财报期间' not in response.text
        assert '600900' not in json.dumps(run.get('scope', {}), ensure_ascii=False)
        if run:
            assert run['scope']['source_policy']['local_pdf'] is False
            assert run['status'] in {'completed', 'partial', 'failed'}
        return
    if mode == 'ambiguous_exception':
        assert not calls and not runtimes
        assert any(event.get('clarification') is True for event in events if isinstance(event, dict))
        return
    assert len(calls) == 4, (calls, events)
    assert runtimes[0].budget.snapshot() == {'total': 4, 'market': 4, 'web': 0}
    assert sum(step['kind'] == 'market_indices' for step in run['execution_steps']) == 1
    assert run['scope']['source_policy']['market_data']
    assert '600900' not in json.dumps(run['scope'], ensure_ascii=False)
    assert not run['scope']['companies'] and not run['scope']['report_ids']
    assert run['execution_plan']['market_window']['start_date'] == today
    assert run['tool_artifacts'] and run['status'] in {'completed', 'partial'}
    saved = server.chat_store.get_session(session['id'])
    assert not saved.get('pending_clarification')
    assert any(message.get('run') == run for message in saved['messages'])


@pytest.mark.parametrize('question', ['贵州茅台2024年和2025年财报增长如何', '贵州茅台2024年第一季度和第二季度财报增长如何', '贵州茅台2024、2025年财报增长如何', '贵州茅台近三年和近五年财报增长如何', '贵州茅台2024年报和2024年第一季度财报增长如何', '贵州茅台2023、2024、2025年财报增长如何'])
def test_standalone_multiple_financial_periods_clarify_before_sources(tmp_path, monkeypatch, question):
    monkeypatch.setattr(server, 'chat_store', ChatStore(str(tmp_path / 'sessions.json')))
    monkeypatch.setattr(server, 'task_manager', type('NoopTasks', (), {'shutdown': lambda self: None})())
    ai = MagicMock(api_key='synthetic')
    ai.chat.return_value = {'content': json.dumps(dict(category='financial_report', subject_kind='equity', subject_name='贵州茅台', stock_code='', task_kind='report_trend', time_expression='', needs_clarification=False, clarification_question=''))}
    monkeypatch.setattr(server, 'ai_client', ai)
    monkeypatch.setattr(server, '_prepare_chat_memory', lambda *_: '')
    store = MagicMock(list_report_ids=lambda: ['600519:2024:annual'])
    monkeypatch.setattr(server, 'rag_store', store)
    from webapp.autocomplete import StockIndex
    index = StockIndex(None)
    index._entries = [('600900', '长江电力'), ('600519', '贵州茅台')]
    index._ready.set()
    monkeypatch.setattr(server, 'stock_index', index)
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post('/api/chat/stream', json={'question': question, 'session_id': session['id'], 'use_mcp': False})
    events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert any(event.get('clarification') is True for event in events), response.text
    assert '请只指定一个财报期间' in response.text
    store.query.assert_not_called()



def test_pending_short_financial_year_uses_shanghai_arrived_years():
    from datetime import datetime, timezone
    from webapp.chat_request_resolution import _pending_short_financial_year

    pending = {'missing_field': 'window', 'intent': 'financial_trend', '_unique_company_verified': True}
    now = datetime(2025, 12, 31, 16, 0, tzinfo=timezone.utc)
    assert _pending_short_financial_year('26年', pending, now) == '2026年'
    assert _pending_short_financial_year('07年', pending, now) == '2007年'
    assert _pending_short_financial_year('06年', pending, now) is None
    assert _pending_short_financial_year('27年', pending, now) is None
    assert _pending_short_financial_year('26年', {**pending, '_unique_company_verified': False}, now) is None
    assert _pending_short_financial_year('26年报', pending, now) is None
