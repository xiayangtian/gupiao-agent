from webapp.chat_models import Scope
from langgraph.checkpoint.sqlite import SqliteSaver

from webapp.agent_graph.builder import build_general_chat_graph, build_rag_retrieval_graph
from webapp.agent_graph.nodes.retrieval import retrieve_rag_context
from financial_report_fetcher.rag.qa import RagQA
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from webapp.chat_models import IntentDecision, ToolPolicy, EvidenceArtifact, AnswerRun
from webapp.chat_store import ChatStore


REPORT_ID = "600519:2026-06-30:semi_annual"


class SyntheticStore:
    def __init__(self, hits=None, error=None):
        self.hits = hits or []
        self.error = error
        self.calls = []

    def query(self, question, *, top_k, where):
        self.calls.append({"question": question, "top_k": top_k, "where": where})
        if self.error:
            raise self.error
        return self.hits[:top_k]


def _hit(text="Synthetic passage " + "x" * 2000):
    return {
        "id": REPORT_ID + "#p3",
        "report_id": REPORT_ID,
        "source": "pdf",
        "section": "经营情况",
        "page": 3,
        "text": text,
    }


def test_retrieval_node_returns_bounded_evidence_and_preserves_scope_filter():
    store = SyntheticStore([_hit()])
    qa = RagQA(store=store, ai_client=None, top_k=3, context_window_strategy="legacy")
    scope = Scope.company_only("600519", "Synthetic Company", (REPORT_ID,))

    result = retrieve_rag_context(
        qa,
        question="SYNTHETIC: summarize operating conditions",
        scope=scope,
        priority_report_id=REPORT_ID,
    )

    assert store.calls[0]["where"] == {"report_id": {"$in": [REPORT_ID]}}
    assert result["retrieval_report_ids"] == [REPORT_ID]
    assert result["retrieval_degraded"] is False
    assert result["retrieval_hits"][0]["report_id"] == REPORT_ID
    assert len(result["retrieval_hits"][0]["text"]) <= 300
    assert "x" * 400 not in result["retrieval_hits"][0]["text"]
    assert "raw_text" not in result["retrieval_hits"][0]


def test_retrieval_node_marks_failure_without_model_fallback_or_raw_exception():
    store = SyntheticStore(error=RuntimeError("synthetic query failure with private body"))
    qa = RagQA(store=store, ai_client=None, top_k=3)
    scope = Scope.company_only("600519", "Synthetic Company", (REPORT_ID,))

    result = retrieve_rag_context(qa, question="SYNTHETIC: query", scope=scope)

    assert result["retrieval_degraded"] is True
    assert result["retrieval_hits"] == []
    assert result["retrieval_report_ids"] == []
    assert result["retrieval_error_code"] == "rag_retrieval_failed"
    assert "private body" not in str(result)


def test_retrieval_node_distinguishes_empty_results_from_retrieval_failure():
    qa = RagQA(store=SyntheticStore([]), ai_client=None, top_k=3)
    scope = Scope.company_only("600519", "Synthetic Company", (REPORT_ID,))

    result = retrieve_rag_context(qa, question="SYNTHETIC: missing fact", scope=scope)

    assert result["retrieval_degraded"] is False
    assert result["retrieval_hits"] == []
    assert result["retrieval_error_code"] == ""
    assert result["retrieval_context_status"] == "empty"


class SyntheticEvidenceNormalizer:
    def normalize_rag_citations(self, citations, **kwargs):
        return tuple(
            EvidenceArtifact.pdf(
                citation["report_id"], "synthetic.pdf", citation["page"], citation["snippet"],
            )
            for citation in citations
        )


def _rag_chat_input():
    scope = Scope.company_only("600519", "Synthetic Company", (REPORT_ID,))
    return {
        "state_version": 1, "session_id": "session-rag-synthetic-1", "run_id": "run-rag-synthetic-1",
        "question": "SYNTHETIC: what was revenue?",
        "scope": scope.to_dict(),
        "intent_decision": IntentDecision("report_fact", "high", True).to_dict(),
        "tool_policy": ToolPolicy("report_fact", allowed_tools=("local_rag",), max_calls=1).to_dict(),
        "source_mode": "local_evidence",
        "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 2, "max_source_calls": 1},
        "stage": "planning", "events": [],
    }


def test_general_chat_graph_generates_and_verifies_rag_candidate_with_normalized_citation(tmp_path):
    hit = _hit("Synthetic Company营业收入为100亿元。")
    qa = RagQA(store=SyntheticStore([hit]), ai_client=None, top_k=3, context_window_strategy="legacy")
    model = FakeListChatModel(responses=["Synthetic Company营业收入为100亿元[1]。"])
    services = {"rag_qa": qa, "evidence_normalizer": SyntheticEvidenceNormalizer(),
                "analysis_dir": str(tmp_path), "reports_dir": str(tmp_path), "jump_version": 3}
    with SqliteSaver.from_conn_string(str(tmp_path / "rag-answer.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services=services)
        result = graph.invoke(_rag_chat_input(), config={"configurable": {"thread_id": "rag-answer-synthetic-1"}})

    run = result["answer_run"]
    store = ChatStore(str(tmp_path / "chat-store.json"))
    session = store.create_session()
    assert store.append_turn(session["id"], question="SYNTHETIC: what was revenue?", run=AnswerRun.from_dict(run))
    persisted_run = store.get_session(session["id"])["messages"][-1]["run"]
    assert AnswerRun.from_dict(persisted_run).to_dict() == run
    assert result["route"] == "local_rag"
    assert run["artifacts"][0]["report_id"] == REPORT_ID
    assert run["retrieval_report_ids"] == [REPORT_ID]
    assert run["facts"]
    assert run["status"] in {"completed", "partial"}
    assert result["budget"]["model_calls"] == 1


def test_rag_graph_removes_citation_markers_without_retrievable_pdf_artifacts(tmp_path):
    qa = RagQA(store=SyntheticStore([_hit("Synthetic Company营业收入为100亿元。")]),
               ai_client=None, top_k=3, context_window_strategy="legacy")
    model = FakeListChatModel(responses=["Synthetic Company营业收入为100亿元[99]。"])
    services = {"rag_qa": qa, "evidence_normalizer": SyntheticEvidenceNormalizer(),
                "analysis_dir": str(tmp_path), "reports_dir": str(tmp_path), "jump_version": 3}
    with SqliteSaver.from_conn_string(str(tmp_path / "rag-invalid-citation.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services=services)
        result = graph.invoke(_rag_chat_input(), config={"configurable": {"thread_id": "rag-invalid-citation-1"}})

    run = result["answer_run"]
    assert "[99]" not in run["content"]
    assert run["status"] == "partial"
    assert any(issue["code"] == "invalid_citation" for issue in run["verification_report"]["issues"])


def test_rag_graph_discards_partial_provider_output_on_stream_failure(tmp_path):
    class BrokenModel:
        def stream(self, _messages):
            yield type("Chunk", (), {"content": "半截答案100亿元"})()
            raise RuntimeError("synthetic provider failure")

    qa = RagQA(store=SyntheticStore([_hit("Synthetic Company营业收入为100亿元。")]),
               ai_client=None, top_k=3, context_window_strategy="legacy")
    services = {"rag_qa": qa, "evidence_normalizer": SyntheticEvidenceNormalizer(),
                "analysis_dir": str(tmp_path), "reports_dir": str(tmp_path), "jump_version": 3}
    with SqliteSaver.from_conn_string(str(tmp_path / "rag-provider-failure.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=BrokenModel(), services=services)
        result = graph.invoke(_rag_chat_input(), config={"configurable": {"thread_id": "rag-provider-failure-1"}})

    assert result.get("answer_run") is None
    assert result["candidate_answer"] == ""
    assert result["answer_error_code"] == "answer_generation_failed"
    assert result["budget"]["model_calls"] == 1


def test_general_chat_graph_returns_partial_fallback_when_rag_retrieval_fails(tmp_path):
    qa = RagQA(store=SyntheticStore(error=RuntimeError("private synthetic failure")), ai_client=None, top_k=3)
    model = FakeListChatModel(responses=[])
    services = {"rag_qa": qa, "evidence_normalizer": SyntheticEvidenceNormalizer(),
                "analysis_dir": str(tmp_path), "reports_dir": str(tmp_path), "jump_version": 3}
    with SqliteSaver.from_conn_string(str(tmp_path / "rag-failed.sqlite3")) as saver:
        graph = build_general_chat_graph(checkpointer=saver, model=model, services=services)
        result = graph.invoke(_rag_chat_input(), config={"configurable": {"thread_id": "rag-failed-synthetic-1"}})

    assert result["answer_run"]["status"] == "partial"
    assert result["answer_run"]["artifacts"] == []
    assert result["retrieval_error_code"] == "rag_retrieval_failed"
    assert result["budget"]["model_calls"] == 0


def test_retrieval_graph_uses_persistent_state_and_priority_report(tmp_path):
    store = SyntheticStore([_hit()])
    qa = RagQA(store=store, ai_client=None, top_k=3, context_window_strategy="legacy")
    with SqliteSaver.from_conn_string(str(tmp_path / "checkpoints.sqlite3")) as saver:
        graph = build_rag_retrieval_graph(checkpointer=saver, rag_qa=qa)
        result = graph.invoke({
            "state_version": 1, "session_id": "session-synthetic-1", "run_id": "run-synthetic-1",
            "question": "SYNTHETIC: summarize operating conditions",
            "scope": Scope.company_only("600519", "Synthetic Company", (REPORT_ID,)).to_dict(),
            "priority_report_id": REPORT_ID,
            "budget": {"model_calls": 0, "source_calls": 0, "max_model_calls": 1, "max_source_calls": 1},
            "stage": "running", "events": [],
        }, config={"configurable": {"thread_id": "thread-synthetic-1"}})

    assert result["retrieval_report_ids"] == [REPORT_ID]
    assert result["retrieval_hits"][0]["text"] == "Synthetic passage " + "x" * 282
    assert store.calls[0]["where"] == {"report_id": {"$in": [REPORT_ID]}}
