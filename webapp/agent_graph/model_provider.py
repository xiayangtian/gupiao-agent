"""Provider adapter factory for LangGraph nodes.

Configuration stays owned by the existing AIClient. This module does not log
credentials and disables provider retries so the graph's source/model budgets
remain the sole retry policy.
"""

from __future__ import annotations

from typing import Any

from langchain_openai import ChatOpenAI

from financial_report_fetcher.ai_client import AIClient


def create_chat_model(*, client: Any | None = None) -> ChatOpenAI:
    """Create an OpenAI-compatible chat model from the existing AI config.

    ``client`` is injectable for tests and app lifespan wiring. A placeholder
    key allows construction without credentials; actual invocation still fails
    closed at the provider boundary.
    """
    configured = client if client is not None else AIClient()
    api_key = getattr(configured, "api_key", "") or "not-configured"
    return ChatOpenAI(
        base_url=configured.base_url,
        api_key=api_key,
        model=configured.default_model,
        timeout=configured.timeout,
        max_retries=0,
    )
