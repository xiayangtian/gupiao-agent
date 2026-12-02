"""Build source authority once at the new chat request boundary."""
from dataclasses import replace

from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.chat_policy import ToolAvailability, ToolPolicyResolver


def build_source_contract(
    scope: Scope, intent: IntentDecision, availability: ToolAvailability, *,
    web_enabled: bool, mcp_enabled: bool, market_enabled: bool,
    bound_company_web: bool = False,
) -> tuple[Scope, ToolPolicy]:
    # Company web access is opt-in and requires the server registry query binder.
    web = (web_enabled and availability.permits("web_search")
           and (scope.mode == "whole_corpus" or (bound_company_web
                and scope.mode in {"company_only", "company_comparison"} and bool(scope.companies))))
    names = [name for name in availability.names
             if (name == "web_search" and web) or (name not in {"web_search", "tencent_market", "local_pdf"} and mcp_enabled)]
    policy = ToolPolicyResolver().resolve(intent, scope, ToolAvailability.available(*names))
    market = market_enabled and intent.needs_market_data and (
        availability.permits("tencent_market") or policy.source_policy.market_data
    )
    local_pdf = intent.needs_local_pdf and availability.permits("local_pdf") and scope.source_policy.local_pdf
    sources = SourcePolicy(
        local_pdf=local_pdf,
        historical_analysis=local_pdf and scope.source_policy.historical_analysis,
        market_data=market,
        web=policy.source_policy.web,
    )
    if market and policy.max_calls == 0:
        policy = replace(policy, max_calls=1)
    return replace(scope, source_policy=sources), replace(policy, source_policy=sources)
