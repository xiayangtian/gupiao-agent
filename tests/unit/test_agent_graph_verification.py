from webapp.agent_graph.nodes.verification import verify_answer_candidate
from webapp.chat_models import (
    EvidenceArtifact, Fact, IntentDecision, Scope, SourcePolicy, ToolPolicy,
)
from webapp.chat_verifier import BLOCKED_ANSWER_NOTICE, UNSUPPORTED_NUMERIC_NOTICE
from webapp.evidence_identity import artifact_evidence_ids


REPORT_ID = "600519:2026-06-30:semi_annual"


def _state(answer, *, scope=None, source_mode="local_evidence", degraded=False, facts=(), artifacts=(), conflicts=()):
    scope = scope or Scope.company_only("600519", "Synthetic Company", (REPORT_ID,))
    return {
        "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
        "question": "SYNTHETIC: summarize the report",
        "scope": scope.to_dict(),
        "intent_decision": IntentDecision("report_fact", "high", source_mode != "general_knowledge").to_dict(),
        "tool_policy": ToolPolicy("report_fact", allowed_tools=("local_rag",), max_calls=1).to_dict(),
        "source_mode": source_mode, "route": "local_rag" if source_mode != "general_knowledge" else "direct_knowledge",
        "candidate_answer": answer, "answer_error_code": "",
        "retrieval_hits": [],
        "retrieval_report_ids": [REPORT_ID] if not degraded and source_mode == "local_evidence" else [],
        "retrieval_degraded": degraded,
        "retrieval_context_status": "degraded" if degraded else "ready",
        "facts": [fact.to_dict() for fact in facts],
        "evidence_artifacts": [artifact.to_dict() for artifact in artifacts],
        "tool_artifacts": [], "conflicts": [item.to_dict() for item in conflicts],
    }


def _verified_fact(*, code="600519", value=100):
    artifact = EvidenceArtifact.pdf(REPORT_ID, "synthetic.pdf", 2, "Synthetic revenue excerpt")
    fact = Fact(
        metric="revenue", value=value, unit="亿元", period="2026-06-30",
        period_kind="semi_annual_cumulative", entity_scope="consolidated", company_code=code,
        source_type="pdf", evidence_ids=artifact_evidence_ids(artifact), verification="verified",
        source_category="local_pdf",
    )
    return fact, artifact


def test_verified_candidate_becomes_completed_only_with_scoped_evidence():
    fact, artifact = _verified_fact()
    state = _state("Synthetic Company 营业收入为100亿元[1]。", facts=(fact,), artifacts=(artifact,))

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "completed"
    assert result["verification_report"]["status"] == "passed"
    assert result["facts"][0]["company_code"] == "600519"


def test_unsupported_numeric_claim_is_partial_and_disclosed_not_marked_verified():
    state = _state("Synthetic Company 营业收入为999亿元[1]。", facts=(), artifacts=())

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "partial"
    assert result["verification_report"]["status"] == "blocked"
    assert any(issue["code"] == "unsupported_numeric_claim" for issue in result["verification_report"]["issues"])
    assert UNSUPPORTED_NUMERIC_NOTICE in result["candidate_answer"]


def test_out_of_scope_fact_hard_blocks_candidate():
    fact, artifact = _verified_fact(code="300001")
    state = _state("Synthetic Company 营业收入为100亿元[1]。", facts=(fact,), artifacts=(artifact,))

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "partial"
    assert result["candidate_answer"] == BLOCKED_ANSWER_NOTICE
    assert any(issue["code"] == "scope_violation" for issue in result["verification_report"]["issues"])


def test_conflicting_scoped_facts_are_disclosed_and_persisted_as_partial():
    first, artifact = _verified_fact(value=100)
    second, _ = _verified_fact(value=120)
    state = _state(
        "Synthetic Company营业收入为100亿元。", facts=(first, second), artifacts=(artifact,),
    )

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "partial"
    assert result["conflicts"]
    assert result["verification_report"]["status"] == "partial"
    assert "存在口径/时间差异" in result["candidate_answer"]


def test_degraded_retrieval_never_counts_report_ids_as_authorized_evidence():
    state = _state("当前公司营业收入为100亿元。", degraded=True)
    state["retrieval_report_ids"] = [REPORT_ID]

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "partial"
    assert result["verification_report"]["status"] == "blocked"


def test_general_web_without_a_normalized_source_fails_closed():
    state = _state(
        "这项事件可能改变市场走势。",
        scope=Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True)),
        source_mode="general_web",
    )
    state["route"] = "general_web"
    state["tool_policy"] = ToolPolicy(
        "event_attribution", allowed_tools=("web_search",), max_calls=1,
        source_policy=SourcePolicy(local_pdf=False, web=True),
    ).to_dict()

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "partial"
    assert result["candidate_answer"] == "本轮未能取得可核验的公开来源，暂不对该事件作出结论。"
    assert any(issue["code"] == "web_source_unavailable"
               for issue in result["verification_report"]["issues"])


def test_rag_retrieval_without_answer_citation_is_partial():
    state = _state("Synthetic Company营业收入保持稳定。")
    state["retrieval_hits"] = [{"report_id": REPORT_ID, "page": 2, "text": "营业收入信息"}]

    class QA:
        def build_graph_citations(self, *_args):
            return []

    class Normalizer:
        def normalize_rag_citations(self, *_args, **_kwargs):
            return ()

    result = verify_answer_candidate(state, services={"rag_qa": QA(), "evidence_normalizer": Normalizer()})

    assert result["answer_status"] == "partial"
    assert any(issue["code"] == "citation_missing"
               for issue in result["verification_report"]["issues"])


def test_direct_knowledge_uses_general_knowledge_verification_without_citations():
    state = _state(
        "分散投资有助于降低单一资产风险，但不能消除系统性风险。",
        scope=Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False)),
        source_mode="general_knowledge",
    )
    state["intent_decision"] = IntentDecision("report_fact", "low", False).to_dict()
    state["tool_policy"] = ToolPolicy("report_fact", max_calls=0, source_policy=SourcePolicy(local_pdf=False)).to_dict()

    result = verify_answer_candidate(state, services={})

    assert result["answer_status"] == "completed"
    assert result["verification_report"]["status"] == "passed"
    assert result["evidence_artifacts"] == []
    assert result["facts"] == []


def test_blocked_market_cause_followup_withdraws_dependent_explanation():
    state = _state("营业收入增长到999亿元，因此推动了大涨。", source_mode="general_knowledge")
    state["question"] = "为什么涨这么多，是什么原因"
    result = verify_answer_candidate(state, services={})
    assert result["verification_report"]["status"] == "blocked"
    assert "999" not in result["candidate_answer"]
