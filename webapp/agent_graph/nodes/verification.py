"""Evidence verification and fail-closed answer status for graph candidates."""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from webapp.chat_intent_analyzer import is_move_cause_followup
from webapp.chat_policy import QuestionRouter
from webapp.chat_evidence import EvidenceNormalizer
from webapp.chat_facts import FactNormalizer, detect_conflicts
from webapp.chat_models import (
    EvidenceArtifact, Fact, FactConflict, Scope, ToolArtifact, VerificationIssue,
    VerificationReport,
)
from webapp.chat_verifier import (
    BLOCKED_ANSWER_NOTICE,
    UNSUPPORTED_NUMERIC_NOTICE,
    ClaimVerifier,
    has_authorized_retrieval_evidence,
    should_enforce_answer_verification,
)

_CITATION_MARKER = re.compile(r"\[(\d+)\]")


def _service(services: Any, name: str, default: Any = None) -> Any:
    if isinstance(services, Mapping):
        return services.get(name, default)
    return getattr(services, name, default)


def verify_answer_candidate(state: Mapping[str, Any], *, services: Any) -> dict[str, Any]:
    """Verify a model candidate using only normalized, server-controlled evidence."""
    answer = state.get("candidate_answer", "")
    if not isinstance(answer, str) or not answer.strip() or state.get("answer_error_code"):
        return {"answer_status": "failed", "candidate_answer": "", "verification_report": None}

    scope = Scope.from_dict(state["scope"])
    facts = [Fact.from_dict(item) for item in state.get("facts", ())]
    artifacts = [EvidenceArtifact.from_dict(item) for item in state.get("evidence_artifacts", ())]
    tool_artifacts = [ToolArtifact.from_dict(item) for item in state.get("tool_artifacts", ())]
    conflicts = [FactConflict.from_dict(item) for item in state.get("conflicts", ())]

    citation_issue = False
    citation_missing = False
    rag_qa = _service(services, "rag_qa")
    hits = state.get("retrieval_hits") or []
    if state.get("route") == "local_rag" and rag_qa and hits:
        citations = rag_qa.build_graph_citations(hits, answer, state["question"])
        evidence_normalizer = _service(services, "evidence_normalizer") or EvidenceNormalizer()
        jump_version = _service(services, "jump_version", 0)
        normalized = evidence_normalizer.normalize_rag_citations(
            citations,
            analysis_dir=str(_service(services, "analysis_dir", "") or ""),
            reports_dir=str(_service(services, "reports_dir", "") or ""),
            jump_version=jump_version if type(jump_version) is int else 0,
        )
        artifacts.extend(normalized)
        valid_locations = {(item.report_id, item.page) for item in normalized if item.source == "pdf"}
        citation_missing = not valid_locations
        kept_markers: set[int] = set()
        for match in _CITATION_MARKER.finditer(answer):
            index = int(match.group(1))
            if not 1 <= index <= len(hits):
                citation_issue = True
                continue
            cited = rag_qa.build_graph_citations(hits, f"[{index}]", state["question"])
            if cited and (cited[0].get("report_id"), cited[0].get("page")) in valid_locations:
                kept_markers.add(index)
            else:
                citation_issue = True
        if citation_issue:
            answer = _CITATION_MARKER.sub(
                lambda match: match.group(0) if int(match.group(1)) in kept_markers else "", answer,
            ).strip()

    # A PDF citation can also yield deterministic literal metric facts. The artifact itself
    # is the authority; no free-form model output is promoted to a fact here.
    fact_normalizer = _service(services, "fact_normalizer") or FactNormalizer()
    known_ids = {fact.id for fact in facts}
    for artifact in artifacts:
        if artifact.source != "pdf":
            continue
        for fact in fact_normalizer.facts_from_pdf_evidence(artifact, scope):
            if fact.id not in known_ids:
                facts.append(fact)
                known_ids.add(fact.id)
    if not conflicts:
        conflicts = list(detect_conflicts(facts))

    answer_intent = (
        "financial_knowledge"
        if state.get("source_mode") == "general_knowledge"
        else str((state.get("intent_decision") or {}).get("intent") or "general")
    )
    report = (_service(services, "claim_verifier") or ClaimVerifier()).verify(
        answer,
        scope,
        facts,
        artifacts,
        conflicts,
        requested_period=None,
        window=None,
        answer_intent=answer_intent,
    )
    web_source_missing = (
        state.get("route") == "general_web"
        and not any(artifact.source == "web" for artifact in artifacts)
    )
    if citation_issue or citation_missing or web_source_missing:
        extra_issues = []
        if citation_issue:
            extra_issues.append(VerificationIssue(
                "invalid_citation", "partial", "无可用本地 PDF 页证据的引用标记已移除。",
            ))
        if citation_missing:
            extra_issues.append(VerificationIssue(
                "citation_missing", "partial", "检索到本地 PDF 证据，但最终回答未提供可用页码引用。",
            ))
        if web_source_missing:
            extra_issues.append(VerificationIssue(
                "web_source_unavailable", "partial", "本轮未取得可核验的公开来源。",
            ))
        report = VerificationReport(
            "partial" if report.status == "passed" else report.status,
            report.issues + tuple(extra_issues), report.supported_fact_ids,
        )
    retrieval_degraded = bool(state.get("retrieval_degraded"))
    has_evidence = bool(facts or artifacts or tool_artifacts) or has_authorized_retrieval_evidence(
        state.get("retrieval_report_ids", ()), scope, retrieval_degraded=retrieval_degraded,
    )
    enforce = should_enforce_answer_verification(report, has_authorized_evidence=has_evidence)

    if web_source_missing:
        answer = "本轮未能取得可核验的公开来源，暂不对该事件作出结论。"
        status = "partial"
    elif (report.status == "blocked" and
          (QuestionRouter.is_market_attribution(str(state.get("question", "")))
           or is_move_cause_followup(str(state.get("question", ""))))):
        answer = "本轮数字缺少与标的和日期匹配的证据，暂时无法据此判断涨跌原因。"
        status = "partial"
    elif enforce:
        answer = BLOCKED_ANSWER_NOTICE
        status = "partial"
    elif report.status == "blocked":
        answer = answer.rstrip() + "\n\n" + UNSUPPORTED_NUMERIC_NOTICE
        status = "partial"
    elif report.status == "partial":
        note = ("引用来源不可用，已移除对应引用标记。" if citation_issue
                else "检索到的财报证据未形成可用页码引用，请结合来源核对。" if citation_missing
                else "存在口径/时间差异或外部参考，请结合来源核对。")
        answer = answer.rstrip() + "\n\n" + note
        status = "partial"
    else:
        status = "completed"

    if (retrieval_degraded or state.get("source_degraded")
            or state.get("retrieval_context_status") in {"degraded", "empty", "budget_exceeded"}):
        status = "partial"
    return {
        "candidate_answer": answer,
        "answer_status": status,
        "facts": [fact.to_dict() for fact in facts],
        "evidence_artifacts": [artifact.to_dict() for artifact in artifacts],
        "tool_artifacts": [artifact.to_dict() for artifact in tool_artifacts],
        "conflicts": [conflict.to_dict() for conflict in conflicts],
        "verification_report": report.to_dict(),
    }
