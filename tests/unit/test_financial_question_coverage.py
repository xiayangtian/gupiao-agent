"""金融范围、取证需求与多主体边界的回归。"""
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from webapp.chat_intent import ChatIntentAnalysis, parse_chat_intent_analysis
from webapp.chat_models import Scope, CompanyRef, IntentDecision
from webapp.chat_policy import ToolAvailability
from webapp.chat_scope import ScopeRequest
from webapp.chat_request_resolution import resolve_chat_request
from webapp.agent_graph.request_contract import build_source_contract


def test_current_finance_routes_to_evidence_without_changing_category():
    raw = dict(category='financial_knowledge', subject_kind='broad_market', subject_name='A股',
               stock_code='', task_kind='explain', time_expression='目前', needs_clarification=False,
               clarification_question='', requires_external_data=True)
    intent = parse_chat_intent_analysis(raw)
    result = resolve_chat_request('目前A股估值贵不贵？', ScopeRequest.auto(), None,
                                  datetime.now(timezone.utc), analysis=intent)
    assert result.route.intent == 'general_web'
    assert result.allowed_source_kinds == frozenset({'web_search'})
    assert intent.category == 'financial_knowledge'
    for invalid in ('true', 1, None):
        with pytest.raises(ValueError):
            parse_chat_intent_analysis({**raw, 'requires_external_data': invalid})


def test_theoretical_finance_does_not_require_external_sources():
    intent = ChatIntentAnalysis('financial_knowledge', 'other', '资产配置', '', 'explain',
                                '五年', False, '')
    result = resolve_chat_request('投资期限五年怎样配置资产？', ScopeRequest.auto(), None,
                                  datetime.now(timezone.utc), analysis=intent)
    assert result.route.intent == 'general_knowledge'
    assert not result.allowed_source_kinds


def test_comparison_scope_is_roundtrippable_and_never_authorizes_outside_reports():
    companies = (CompanyRef('600690', '海尔智家'), CompanyRef('000333', '美的集团'))
    scope = Scope('company_comparison', companies, ())
    assert Scope.from_dict(scope.to_dict()) == scope
    for invalid in (companies[:1], companies + companies[:1]):
        with pytest.raises(ValueError):
            Scope('company_comparison', invalid, ())
    with pytest.raises(ValueError):
        Scope('company_comparison', companies, ('601288:2025:annual',))
    intent = IntentDecision('event_attribution', 'high', False, False, True)
    _, blocked = build_source_contract(scope, intent, ToolAvailability.available('web_search'),
        web_enabled=True, mcp_enabled=False, market_enabled=False)
    assert not blocked.source_policy.web
    frozen, allowed = build_source_contract(scope, intent, ToolAvailability.available('web_search'),
        web_enabled=True, mcp_enabled=False, market_enabled=False, bound_company_web=True)
    assert frozen.companies == companies
    assert allowed.source_policy.web and not allowed.source_policy.local_pdf


def test_explicit_comparison_resolves_all_indexed_identities(monkeypatch):
    from webapp import server
    monkeypatch.setattr(server, 'stock_index', SimpleNamespace(
        start=lambda: None, wait_ready=lambda **_: None,
        match_company_names=lambda _: [dict(code='600690', name='海尔智家'), dict(code='000333', name='美的集团')],
        is_valid_code=lambda c: c in ('600690', '000333'),
        company_name=lambda c: {'600690': '海尔智家', '000333': '美的集团'}[c]))
    result = server._resolve_scope(server.StreamChatRequest(question='海尔智家和美的集团谁更好？'),
                                   requires_company=True)
    assert result.scope.mode == 'company_comparison'
    assert {c.code for c in result.scope.companies} == {'600690', '000333'}
