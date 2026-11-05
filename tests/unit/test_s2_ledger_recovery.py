"""S2 source authorization preserves durable failure and budget semantics."""
import sqlite3
import threading
from types import SimpleNamespace
from dataclasses import replace

from webapp.chat_execution import build_source_runtime
from webapp.chat_models import Scope, SourcePolicy, ToolPolicy
from webapp.source_adapters import SourceAccess
from webapp.source_call_ledger import SQLiteSourceCallLedger
from webapp.source_runtime import SourceCall, SourceResult


def test_failed_market_call_is_charged_once_and_not_replayed_after_restart(tmp_path):
    path = tmp_path / 'ledger.sqlite3'
    sources = SourcePolicy(market_data=True)
    scope = replace(Scope.whole_corpus(), source_policy=sources)
    policy = ToolPolicy('realtime_market', max_calls=1, source_policy=sources)
    access = SourceAccess(False, frozenset(), frozenset(), lambda: True, False, True)
    call = SourceCall('tencent', 'kline', 'market', {'symbol': 'synthetic'})
    calls = []

    def open_runtime():
        connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        ledger = SQLiteSourceCallLedger(connection, threading.RLock())
        ledger.setup()
        runtime = build_source_runtime(scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=1),
                                       use_mcp=False, source_mode='market_recap', access=access,
                                       ledger=ledger, run_id='synthetic-run')
        return connection, runtime

    connection, runtime = open_runtime()
    first = runtime.call(call, lambda: calls.append('first') or SourceResult(
        'synthetic', 'tencent', 'kline', 'market', 'failed', error_code='synthetic_failure'))
    connection.close()
    connection, restarted = open_runtime()
    second = restarted.call(call, lambda: calls.append('duplicate'))
    other = restarted.call(SourceCall('tencent', 'kline', 'market', {'symbol': 'other'}),
                           lambda: calls.append('over_budget'))
    rows = connection.execute('SELECT status FROM agent_source_call_ledger').fetchall()
    connection.close()
    assert first.status == second.status == 'failed'
    assert second.error_code == 'synthetic_failure'
    assert other.error_code == 'budget_exhausted'
    assert calls == ['first']
    assert rows == [('failed',)]
    assert restarted.budget.snapshot() == {'total': 1, 'market': 1, 'web': 0}


def test_unknown_market_call_is_charged_and_not_replayed_with_s2_runtime(tmp_path):
    path = tmp_path / 'unknown.sqlite3'
    sources = SourcePolicy(market_data=True)
    scope = replace(Scope.whole_corpus(), source_policy=sources)
    policy = ToolPolicy('realtime_market', max_calls=1, source_policy=sources)
    call = SourceCall('tencent', 'kline', 'market', {'symbol': 'synthetic'})
    connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    ledger.setup()
    assert ledger.claim(run_id='unknown-run', scope=scope.to_dict(), call=call,
                        limits={'total': 1, 'market': 1, 'web': 0}).disposition == 'reserved'
    connection.close()
    connection = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
    ledger = SQLiteSourceCallLedger(connection, threading.RLock())
    runtime = build_source_runtime(
        scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=1), use_mcp=False,
        source_mode='market_recap', access=SourceAccess(False, frozenset(), frozenset(), lambda: True, False, True),
        ledger=ledger, run_id='unknown-run')
    calls = []
    result = runtime.call(call, lambda: calls.append('duplicate'))
    assert result.error_code == 'interrupted_unknown_outcome'
    assert calls == []
    assert runtime.budget.snapshot() == {'total': 1, 'market': 1, 'web': 0}
    connection.close()
