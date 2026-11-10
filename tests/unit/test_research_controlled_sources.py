import sqlite3
import threading

from financial_report_fetcher.rag.qa import RagQA
from webapp.agent_graph.tools import ToolSpec
from webapp.chat_models import Scope, SourcePolicy, ToolPolicy
from tests.unit.research_legacy_sources import ResearchControlledSources
from webapp.source_adapters import SourceAccess
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import CallBudget, SourceResult, SourceRuntime


def setup_sources(path, calls, *, allowed=True):
    connection = sqlite3.connect(path, isolation_level=None)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    scope = Scope.company_only('600519', '测试公司')
    sources = SourcePolicy(local_pdf=False, market_data=True, web=True)
    from dataclasses import replace
    scope = replace(scope, source_policy=sources)
    policy = ToolPolicy(intent='research_task', allowed_tools=('web_search',), max_calls=1, source_policy=sources)
    access = SourceAccess(mcp_enabled=False, listed_tools=frozenset(), whitelist=frozenset(),
                          mcp_allow=lambda: False, web_enabled=allowed, tencent_enabled=False)
    runtime = SourceRuntime(scope, CallBudget(1, 1, 1), access.permits, ledger=ledger, run_id='research-run')
    spec = ToolSpec('web_search', 'search', 'web', 'web_search', 'web', {
        'type': 'object', 'properties': {'query': {'type': 'string', 'minLength': 1, 'maxLength': 500}},
        'required': ['query'], 'additionalProperties': False,
    }, lambda args: calls.append(args) or SourceResult('x', 'web', 'web_search', 'web', 'success', content='safe result'))
    qa = object.__new__(RagQA)
    return connection, ResearchControlledSources(policy=policy, runtime=runtime, specs=[spec], scope_guard=qa, access=access, resolver=None)


def test_research_source_completed_restart_and_budget(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    calls = []
    conn, sources = setup_sources(path, calls)
    first = sources.execute('web_search', {'query': '业绩'})
    conn.close()
    conn, sources = setup_sources(path, calls)
    second = sources.execute('web_search', {'query': '业绩'})
    denied = sources.execute('web_search', {'query': '新消息'})
    assert first.source_result.call_id == second.source_result.call_id
    assert second.content == 'safe result'
    assert denied.error_code == 'budget_exhausted'
    assert len(calls) == 1 and '600519' in calls[0]['query']
    assert '业绩' not in str(conn.execute('select * from agent_source_call_ledger').fetchall())
    conn.close()


def test_research_source_unknown_after_process_interruption(tmp_path):
    path = tmp_path / 'ledger.sqlite'
    calls = []
    conn, sources = setup_sources(path, calls)
    def crash(_args):
        raise KeyboardInterrupt()
    sources._registry._specs['web_search'] = __import__('dataclasses').replace(sources._registry._specs['web_search'], execute=crash)
    import pytest
    with pytest.raises(KeyboardInterrupt):
        sources.execute('web_search', {'query': '业绩'})
    conn.close()
    conn, sources = setup_sources(path, calls)
    result = sources.execute('web_search', {'query': '业绩'})
    assert result.error_code == 'interrupted_unknown_outcome'
    assert calls == []
    assert sources._registry.source_runtime.budget.snapshot()['total'] == 1
    conn.close()


def test_research_source_scope_policy_and_access_fail_closed(tmp_path):
    calls = []
    conn, sources = setup_sources(tmp_path / 'ledger.sqlite', calls, allowed=False)
    assert sources.execute('web_search', {'query': '000001 业绩'}).error_code == 'out_of_scope'
    assert sources.execute('other', {}).error_code == 'not_authorized'
    assert sources.execute('web_search', {'query': '业绩', 'extra': 1}).error_code == 'invalid_arguments'
    assert sources.execute('web_search', {'query': '业绩'}).error_code == 'not_authorized'
    assert calls == []
    assert conn.execute('select count(*) from agent_source_call_ledger').fetchone()[0] == 0
    conn.close()


def test_research_source_process_death_leaves_unknown_reservation(tmp_path):
    import os
    import subprocess
    import sys
    path = tmp_path / 'process.sqlite'
    script = '''
import os, sys
from tests.unit.test_research_controlled_sources import setup_sources
conn, sources = setup_sources(sys.argv[1], [])
from dataclasses import replace
spec = sources._registry._specs['web_search']
sources._registry._specs['web_search'] = replace(spec, execute=lambda args: os._exit(17))
sources.execute('web_search', {'query': '业绩'})
'''
    proc = subprocess.run([sys.executable, '-c', script, str(path)], env=os.environ.copy(), check=False)
    assert proc.returncode == 17
    calls = []
    conn, sources = setup_sources(path, calls)
    assert sources.execute('web_search', {'query': '业绩'}).error_code == 'interrupted_unknown_outcome'
    assert calls == []
    conn.close()


def test_research_mcp_requires_list_whitelist_breaker_and_scope(tmp_path):
    from dataclasses import replace
    conn, base = setup_sources(tmp_path / 'mcp.sqlite', [])
    runtime = base._registry.source_runtime
    runtime.authorize = lambda call: True
    policy = replace(base._registry.policy, allowed_tools=('stock_quote',))
    calls = []
    spec = ToolSpec('stock_quote', 'quote', 'mcp', 'stock_quote', 'market', {
        'type': 'object', 'properties': {'symbol': {'type': 'string'}},
        'required': ['symbol'], 'additionalProperties': False,
    }, lambda args: calls.append(args) or SourceResult('x', 'mcp', 'stock_quote', 'market', 'success'))
    access = SourceAccess(True, frozenset({'stock_quote'}), frozenset({'other'}), lambda: True, True, False)
    def build(access):
        return ResearchControlledSources(policy=policy, runtime=runtime, specs=[spec],
                                         scope_guard=base._guard, access=access, resolver=None)
    assert build(access).execute('stock_quote', {'symbol': '600519'}).error_code == 'not_authorized'
    access = replace(access, whitelist=frozenset({'stock_quote'}), mcp_allow=lambda: False)
    assert build(access).execute('stock_quote', {'symbol': '600519'}).error_code == 'not_authorized'
    access = replace(access, mcp_allow=lambda: True)
    assert build(access).execute('stock_quote', {'symbol': '000001'}).error_code == 'out_of_scope'
    assert build(access).execute('stock_quote', {'symbol': '600519'}).status == 'success'
    assert calls == [{'symbol': '600519'}]
    conn.close()


def test_research_source_rejects_bypass_and_excess_budget(tmp_path):
    from dataclasses import replace
    import pytest
    conn, base = setup_sources(tmp_path / 'invalid.sqlite', [])
    runtime = base._registry.source_runtime
    spec = base._registry._specs['web_search']
    kwargs = dict(runtime=runtime, scope_guard=base._guard, access=base._access, resolver=None)
    with pytest.raises(ValueError):
        ResearchControlledSources(policy=base._registry.policy, specs=[replace(spec, runtime_managed=True)], **kwargs)
    with pytest.raises(ValueError):
        ResearchControlledSources(policy=replace(base._registry.policy, max_calls=0), specs=[spec], **kwargs)
    runtime.ledger = None
    with pytest.raises(ValueError):
        ResearchControlledSources(policy=base._registry.policy, specs=[spec], **kwargs)
    conn.close()
