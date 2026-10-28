"""Graph-node adapters for bounded retrieval services."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from webapp.chat_models import Scope


def retrieve_rag_context(
    rag_qa: Any,
    *,
    question: str,
    scope: Scope | Mapping[str, Any] | None,
    priority_report_id: str | None = None,
    filters: Mapping[str, Any] | None = None,
    history: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Call the retrieval-only API once and return only bounded evidence fields."""
    if scope is None:
        raise ValueError("RAG retrieval requires a frozen scope")
    frozen_scope = Scope.from_dict(scope) if isinstance(scope, Mapping) else scope
    context = rag_qa.retrieve_context(
        question,
        scope=frozen_scope,
        priority_report_id=priority_report_id,
        filters=dict(filters) if filters is not None else None,
        history=history,
    ).to_dict()
    return {
        "retrieval_hits": context["retrieval_hits"],
        "retrieval_report_ids": context["report_ids"],
        "retrieval_degraded": context["retrieval_degraded"],
        "retrieval_context_status": context["status"],
        "retrieval_error_code": context["error_code"],
    }
