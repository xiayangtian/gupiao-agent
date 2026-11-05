from dataclasses import replace
from types import SimpleNamespace

import pytest

from webapp.chat_execution import build_source_runtime
from webapp.chat_models import Scope, SourcePolicy, ToolPolicy
from webapp.source_adapters import SourceAccess
from webapp.source_runtime import SourceCall, SourceResult


@pytest.mark.parametrize('category,provider,operation,field', [
    ('market', 'tencent', 'kline', 'market_data'),
    ('web', 'web', 'web_search', 'web'),
    ('local', 'local', 'retrieve', 'local_pdf'),
])
@pytest.mark.parametrize('denied_by', ['scope', 'policy', 'access'])
def test_runtime_authorization_intersects_frozen_contract_and_access(category, provider, operation, field, denied_by):
    allowed = SourcePolicy(local_pdf=True, market_data=True, web=True)
    denied = replace(allowed, **{field: False})
    scope = replace(Scope.whole_corpus(), source_policy=denied if denied_by == 'scope' else allowed)
    policy = ToolPolicy(intent='realtime_market', max_calls=4, source_policy=denied if denied_by == 'policy' else allowed)
    access = SourceAccess(mcp_enabled=False, listed_tools=frozenset(), whitelist=frozenset(),
                          mcp_allow=lambda: True, web_enabled=denied_by != 'access',
                          tencent_enabled=denied_by != 'access')
    if denied_by == 'access' and category == 'local':
        access = SimpleNamespace(permits=lambda _call: False)
    runtime = build_source_runtime(scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=4),
                                   use_mcp=False, source_mode='market_recap', access=access)
    call = SourceCall(provider, operation, category)
    invoked = []
    def invoke():
        invoked.append(True)
        return SourceResult('synthetic', provider, operation, category, 'success')
    result = runtime.call(call, invoke)
    assert invoked == []
    assert result.error_code == 'not_authorized'
    assert runtime.budget.snapshot()['total'] == 0


def test_runtime_budget_stops_before_next_invoke():
    sources = SourcePolicy(local_pdf=True, market_data=True, web=False)
    scope = replace(Scope.whole_corpus(), source_policy=sources)
    policy = ToolPolicy(intent='realtime_market', max_calls=1, source_policy=sources)
    access = SourceAccess(False, frozenset(), frozenset(), lambda: True, False, True)
    runtime = build_source_runtime(scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=1),
                                   use_mcp=False, source_mode='market_recap', access=access)
    invoked = []
    def invoke():
        invoked.append(True)
        return SourceResult('synthetic', 'tencent', 'kline', 'market', 'success')
    runtime.call(SourceCall('tencent', 'kline', 'market', {'symbol': 'a'}), invoke)
    result = runtime.call(SourceCall('tencent', 'kline', 'market', {'symbol': 'b'}), invoke)
    assert invoked == [True]
    assert result.error_code == 'budget_exhausted'


def test_mcp_tool_must_be_allowed_by_frozen_policy():
    sources = SourcePolicy(local_pdf=True, market_data=True, web=False)
    policy = ToolPolicy(intent='realtime_market', max_calls=1, source_policy=sources)
    scope = replace(Scope.whole_corpus(), source_policy=sources)
    access = SourceAccess(True, frozenset({'quote'}), frozenset(), lambda: True, False, False)
    runtime = build_source_runtime(scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=1),
                                   use_mcp=True, source_mode='market_recap', access=access)
    invoked = []
    result = runtime.call(SourceCall('mcp', 'quote', 'market'), lambda: invoked.append(True))
    assert result.error_code == 'not_authorized'
    assert not invoked


def test_denied_source_does_not_claim_ledger():
    sources = SourcePolicy(local_pdf=True, market_data=False, web=False)
    scope = replace(Scope.whole_corpus(), source_policy=sources)
    policy = ToolPolicy(intent='realtime_market', max_calls=1, source_policy=sources)
    claims = []
    ledger = SimpleNamespace(claim=lambda **kwargs: claims.append(kwargs),
                             complete=lambda **kwargs: None, usage=lambda run_id: {})
    access = SourceAccess(False, frozenset(), frozenset(), lambda: True, False, True)
    runtime = build_source_runtime(scope=scope, policy=policy, cfg=SimpleNamespace(mcp_max_tool_calls=1),
                                   use_mcp=False, source_mode='market_recap', access=access,
                                   ledger=ledger, run_id='synthetic')
    invoked = []
    result = runtime.call(SourceCall('tencent', 'kline', 'market'), lambda: invoked.append(True))
    assert result.error_code == 'not_authorized'
    assert claims == [] and invoked == []
