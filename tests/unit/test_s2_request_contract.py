"""New-request source contracts must agree without widening company identity."""
import pytest

from webapp.agent_graph import request_contract
from webapp.chat_models import IntentDecision, Scope
from webapp.chat_policy import ToolAvailability


@pytest.mark.parametrize('web_enabled,mcp_enabled,available,market,web', [
    (True, True, ('web_search', 'tencent_market', 'local_pdf'), True, True),
    (False, True, ('web_search', 'tencent_market', 'local_pdf'), True, False),
    (True, False, ('web_search', 'tencent_market', 'local_pdf'), True, True),
    (True, True, ('tencent_market',), True, False),
    (True, True, (), False, False),
])
def test_new_request_sources_match_availability(web_enabled, mcp_enabled, available, market, web):
    intent = IntentDecision('realtime_market', 'high', False, True, True)
    scope, policy = request_contract.build_source_contract(
        Scope.whole_corpus(), intent, ToolAvailability.available(*available),
        web_enabled=web_enabled, mcp_enabled=mcp_enabled, market_enabled=True,
    )
    assert scope.source_policy.market_data == policy.source_policy.market_data == market
    assert scope.source_policy.web == policy.source_policy.web == web
    assert scope.source_policy.local_pdf == policy.source_policy.local_pdf == False


def test_company_web_remains_blocked_and_identity_is_unchanged():
    original = Scope.company_only('600519', 'Synthetic', ('600519:2024:annual',))
    intent = IntentDecision('event_attribution', 'high', False, False, True)
    scope, policy = request_contract.build_source_contract(
        original, intent, ToolAvailability.available('web_search', 'local_pdf'),
        web_enabled=True, mcp_enabled=True, market_enabled=True,
    )
    assert (scope.mode, scope.companies, scope.report_ids) == (original.mode, original.companies, original.report_ids)
    assert not scope.source_policy.web and not policy.source_policy.web
    assert 'web_search' not in policy.allowed_tools


def test_company_disclosure_search_is_not_planned_when_source_contract_forbids_web():
    from webapp.chat_answer_depth import should_proactively_search
    from webapp.agent_graph.market_plan import build_market_plan

    original = Scope.company_only('600519', 'Synthetic')
    enabled = should_proactively_search('股价多少，财报什么时候披露？', depth='direct',
                                        category='market_analysis', available=True,
                                        requested_tasks=('quote', 'report_disclosure'), scope_mode=original.mode)
    plan = build_market_plan('market_quote', original, {'market_quote', 'web_search'}, 2,
                             proactive_web_search=enabled)
    assert plan is not None
    assert [step.kind for step in plan.steps] == ['market_quote', 'answer']
    scope, policy = request_contract.build_source_contract(
        original, IntentDecision('realtime_market', 'high', False, True, False),
        ToolAvailability.available('web_search', 'tencent_market'),
        web_enabled=True, mcp_enabled=False, market_enabled=True,
    )
    assert not scope.source_policy.web and not policy.source_policy.web


def test_no_pdf_does_not_gain_pdf_authority():
    intent = IntentDecision('company_trend', 'high', True)
    scope, policy = request_contract.build_source_contract(
        Scope.company_only('600519', 'Synthetic'), intent, ToolAvailability.available(),
        web_enabled=False, mcp_enabled=False, market_enabled=True,
    )
    assert not scope.source_policy.local_pdf and not policy.source_policy.local_pdf


def test_local_pdf_is_preserved_without_external_sources():
    original = Scope.company_only('600519', 'Synthetic', ('600519:2024:annual',))
    intent = IntentDecision('company_trend', 'high', True)
    scope, policy = request_contract.build_source_contract(
        original, intent, ToolAvailability.available('local_pdf', 'tencent_market', 'web_search'),
        web_enabled=False, mcp_enabled=False, market_enabled=False,
    )
    assert scope.report_ids == original.report_ids
    assert scope.source_policy.local_pdf and policy.source_policy.local_pdf
    assert not scope.source_policy.web and not scope.source_policy.market_data


def test_bound_single_company_web_requires_explicit_enablement():
    original = Scope.company_only("600690", "海尔智家")
    intent = IntentDecision("event_attribution", "high", False, False, True)
    scope, policy = request_contract.build_source_contract(
        original, intent, ToolAvailability.available("web_search"),
        web_enabled=True, mcp_enabled=False, market_enabled=False, bound_company_web=True,
    )
    assert scope.companies == original.companies
    assert scope.mode == "company_only"
    assert scope.source_policy.web and policy.source_policy.web
    assert policy.allowed_tools == ("web_search",)
    assert not scope.source_policy.market_data
