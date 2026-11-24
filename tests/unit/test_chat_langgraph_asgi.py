import json
import threading
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock
import pytest

from fastapi.testclient import TestClient
from starlette.requests import Request
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, AIMessageChunk

import webapp.server as server
from webapp.agent_graph.tools import ControlledToolRegistry, ToolSpec
from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_models import EvidenceArtifact, Scope, SourcePolicy, ToolPolicy
from webapp.chat_policy import ToolAvailability
from webapp.chat_store import ChatStore
from webapp.chat_runs import ChatRunRegistry
from webapp.execution_plan import ExecutionPlan, ExecutionStep
from webapp.execution_planner import PlanningResult
from webapp.chat_policy import QuestionRoute
from webapp.chat_request_resolution import ResolvedRequest
from webapp.chat_time import MarketWindow
from webapp.source_runtime import CallBudget, SourceResult, SourceRuntime
from financial_report_fetcher.rag.qa import RagQA


def _events(response):
    output = []
    for frame in response.text.split("\n\n"):
        name = None
        data = None
        for line in frame.splitlines():
            if line.startswith("event: "):
                name = line[7:]
            elif line.startswith("data: "):
                data = json.loads(line[6:])
        if name:
            output.append((name, data))
    return output


def test_asgi_ambiguous_request_uses_graph_clarification_without_model_or_source_call(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "clarify-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "clarify-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "unclear", "none", "", "", "none", "", True, "请说明具体分析对象。",
    ))
    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: (_ for _ in ()).throw(
        AssertionError("clarification must not call an answer model"),
    ))
    session = store.create_session()

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "帮我看看", "session_id": session["id"], "use_mcp": False,
        })

    events = _events(response)
    names = [name for name, _ in events]
    clarification = next(data for name, data in events if name == "clarification")
    done = next(data for name, data in events if name == "done")
    assert names.index("clarification") < names.index("delta") < names.index("done")
    assert clarification["message"] == "请说明具体分析对象。"
    assert done["clarification"] is True
    assert done["session_id"] == session["id"] and done["run"] is None
    assert [item["role"] for item in store.get_session(session["id"])["messages"]] == ["user", "assistant"]
    assert all(not ({"state_version", "budget", "tool_transcript"} & set(data)) for _, data in events)
    assert server.agent_graph_checkpoint_store is None


def test_asgi_general_knowledge_uses_graph_and_persists_one_compatible_run(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "sessions.json")))
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    monkeypatch.setattr(server, "rag_qa", None)
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_knowledge", "none", "", "", "explain", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: FakeListChatModel(
        responses=["分散投资可以降低单一资产风险，但不能消除系统性风险。"],
    ))
    session = server.chat_store.create_session()

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "解释分散投资的作用", "session_id": session["id"], "use_mcp": False,
        })
        refreshed_history = client.get(f"/api/chat/sessions/{session['id']}")

    events = _events(response)
    names = [name for name, _ in events]
    done = next(data for name, data in events if name == "done")
    saved = server.chat_store.get_session(session["id"])
    assistant_messages = [item for item in saved["messages"] if item["role"] == "assistant"]

    assert response.status_code == 200
    assert "scope_resolved" in names and "delta" in names and names[-1] == "done"
    assert done["run"]["status"] == "completed"
    assert done["run"]["knowledge_basis"] == "model_knowledge_unretrieved"
    assert len(assistant_messages) == 1
    assert assistant_messages[0]["run"]["id"] == done["run"]["id"]
    assert refreshed_history.status_code == 200
    assert any(item.get("run", {}).get("id") == done["run"]["id"]
               for item in refreshed_history.json()["messages"])
    assert all(not ({"state_version", "retrieval_hits", "tool_transcript", "pending_tool_calls"}
                    & set(data)) for _, data in events)
    assert (tmp_path / "graph.sqlite3").is_file()
    assert server.agent_graph_checkpoint_store is None


def test_asgi_task_suggestions_reach_generation_without_authorizing_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "task-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "task-sessions.json")))
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    monkeypatch.setattr(server, "rag_qa", None)
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_knowledge", "none", "", "", "explain", "", False, "",
        requested_tasks=("risk", "valuation"),
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    captured = []

    class CaptureModel:
        def stream(self, messages):
            captured.extend(messages)
            yield AIMessageChunk(content="仅说明分析方法，未核验具体数据。")

    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: CaptureModel())
    session = server.chat_store.create_session()
    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "解释风险和估值", "session_id": session["id"], "use_mcp": False,
        })
    assert any("风险" in message.content and "估值" in message.content and "不得因此增加未经授权的来源" in message.content
               for message in captured)
    done = next(data for name, data in _events(response) if name == "done")
    assert not done["run"]["facts"] and not done["run"]["tool_artifacts"]


def test_asgi_market_graph_failure_does_not_fall_back_to_legacy_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "market-fail-closed.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_MARKET_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", False)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "market-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "market_analysis", "none", "equity", "2026-10-28", "quote", "今日", False, "",
    ))
    window = MarketWindow("今日", "explicit", date(2026, 10, 28), date(2026, 10, 28), None)
    monkeypatch.setattr(server, "resolve_chat_request", lambda *_args, **_kwargs: ResolvedRequest(
        QuestionRoute("market_quote", True, True), "获取贵州茅台今日股价", window, None,
        "explicit", frozenset({"market_quote"}),
    ))
    scope = replace(Scope.company_only("600519", "Synthetic Company"),
                    source_policy=SourcePolicy(local_pdf=False, market_data=True))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    def forbidden_legacy_orchestrator(*_args, **_kwargs):
        raise AssertionError("enabled market graph must not invoke legacy planner/executor")

    monkeypatch.setattr(server, "ExecutionPlanner", forbidden_legacy_orchestrator)
    monkeypatch.setattr(server, "ExecutionExecutor", forbidden_legacy_orchestrator)
    monkeypatch.setattr(server.RagConfig, "load", staticmethod(lambda: SimpleNamespace(
        web_search_timeout=1, web_search=False, mcp_tools=False, mcp_tool_whitelist=[],
        mcp_max_tool_calls=2, market_recap_max_tool_calls=2,
    )))
    monkeypatch.setattr(server, "_run_market_plan_graph", lambda **_kwargs: (_ for _ in ()).throw(
        RuntimeError("synthetic graph failure"),
    ))
    qa_calls = []

    class LegacyQA:
        def answer_from_context(self, *_args, **_kwargs):
            qa_calls.append("legacy")
            raise AssertionError("market graph failure must not invoke legacy answer generation")

    monkeypatch.setattr(server, "_chat_qa_or_degraded", lambda: LegacyQA())
    session = store.create_session()

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "获取贵州茅台今日股价", "session_id": session["id"], "use_mcp": False,
        })

    events = _events(response)
    done = next(data for name, data in events if name == "done")
    assert response.status_code == 200
    assert "未取得" in done["answer"]
    assert "已取得行情来源数据" not in done["answer"]
    assert done["run"]["status"] == "failed"
    assert qa_calls == []


def test_asgi_migrated_route_fails_closed_instead_of_falling_back_if_graph_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "unavailable-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_knowledge", "none", "", "", "explain", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: (_ for _ in ()).throw(
        AssertionError("model must not run when graph infrastructure is unavailable"),
    ))
    session = store.create_session()

    with TestClient(server.app) as client:
        checkpoint = server.agent_graph_checkpoint_store
        server.agent_graph_checkpoint_store = None
        try:
            response = client.post("/api/chat/stream", json={
                "question": "解释复利的基本原理", "session_id": session["id"], "use_mcp": False,
            })
        finally:
            server.agent_graph_checkpoint_store = checkpoint

    events = _events(response)
    error = next(data for name, data in events if name == "error")
    saved = store.get_session(session["id"])
    assistant = [item for item in saved["messages"] if item["role"] == "assistant"]
    assert error["code"] == "agent_graph_unavailable"
    assert assistant[0]["run"]["status"] == "failed"
    assert assistant[0]["run"]["id"] == error["run_id"]


def test_asgi_context_only_followup_uses_bounded_prior_turn_history(tmp_path, monkeypatch):
    from webapp.chat_models import AnswerRun

    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "context-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "context-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "market_analysis", "none", "", "", "quote", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    seen_messages = []

    class ContextModel:
        def stream(self, messages):
            seen_messages.extend(messages)
            yield AIMessageChunk(content="上一轮回答的来源需要在生成该回答时检查。")

    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: ContextModel())
    session = store.create_session()
    previous = AnswerRun(
        content="分散投资能降低单一资产风险。", status="completed", scope=scope,
        intent_decision=server.IntentDecision("report_fact", "low", False),
        tool_policy=server.ToolPolicy("report_fact", max_calls=0,
                                      source_policy=SourcePolicy(local_pdf=False)),
        id="previous-context-run",
    )
    store.append_turn(session["id"], question="分散投资有什么作用？", run=previous)

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "这条来源是什么？", "session_id": session["id"], "use_mcp": False,
        })

    events = _events(response)
    done = next(data for name, data in events if name == "done")
    assert response.status_code == 200
    assert "分散投资能降低单一资产风险。" in " ".join(
        str(getattr(message, "content", "")) for message in seen_messages
    )
    assert done["run"]["status"] == "completed"
    assert done["run"]["knowledge_basis"] == "model_knowledge_unretrieved"
    assert server.agent_graph_checkpoint_store is None


@pytest.mark.parametrize("tasks", [(), ("financials", "risk")])
def test_asgi_rag_uses_scoped_retrieval_and_returns_normalized_evidence(tmp_path, monkeypatch, tasks):
    report_id = "600519:2026-06-30:semi_annual"
    monkeypatch.setattr(server, "_init_rag", lambda: None)

    class Store:
        def query(self, _question, *, top_k, where):
            assert where == {"report_id": {"$in": [report_id]}}
            return [{"id": report_id + "#p3", "report_id": report_id, "source": "pdf",
                     "section": "经营情况", "page": 3,
                     "text": "Synthetic Company营业收入为100亿元。"}][:top_k]

    class EvidenceStub:
        def normalize_rag_citations(self, citations, **_kwargs):
            return tuple(EvidenceArtifact.pdf(
                item["report_id"], "synthetic.pdf", item["page"], item["snippet"],
            ) for item in citations)

    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "rag-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "rag-sessions.json")))
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_report", "equity", "Synthetic Company", "600519", "report_fact", "", False, "",
        requested_tasks=tasks,
    ))
    scope = Scope.company_only("600519", "Synthetic Company", (report_id,))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    plan = ExecutionPlan.from_dict({
        "objective": "使用本地财报证据回答", "source_mode": "local_evidence",
        "steps": [
            {"id": "retrieve", "kind": "retrieve", "required": True, "depends_on": []},
            {"id": "answer", "kind": "answer", "required": True, "depends_on": ["retrieve"]},
        ], "acceptance": ["答案由本地证据支持"], "search_query": "",
    })
    monkeypatch.setattr(server.ExecutionPlanner, "plan", lambda *_args, **_kwargs: PlanningResult("validated", plan))
    monkeypatch.setattr(server, "rag_qa", RagQA(Store(), ai_client=fake_ai, top_k=2, context_window_strategy="legacy"))
    monkeypatch.setattr(server, "EvidenceNormalizer", EvidenceStub)
    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: FakeListChatModel(
        responses=["Synthetic Company营业收入为100亿元[1]。"],
    ))
    session = server.chat_store.create_session()

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "Synthetic Company 2026年半年报营业收入是多少", "session_id": session["id"],
            "use_mcp": False,
        })

    events = _events(response)
    done = next(data for name, data in events if name == "done")
    run = done["run"]
    assert response.status_code == 200
    assert run["status"] == ("partial" if tasks else "completed")
    if tasks:
        assert done["answer"] == run["content"]
        assert run["analysis_coverage"]["complete"] is False
        assert "财务状况" in done["answer"] and "风险" in done["answer"]
    assert run["retrieval_report_ids"] == [report_id]
    assert run["artifacts"][0]["report_id"] == report_id
    assert run["facts"] and run["facts"][0]["value"] == 100
    assert sum(name == "artifact" for name, _ in events) == 1
    assert sum(item["role"] == "assistant" for item in server.chat_store.get_session(session["id"])["messages"]) == 1
    assert server.agent_graph_checkpoint_store is None


def test_asgi_general_web_runs_graph_tool_loop_and_persists_safe_web_artifact(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "web-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    monkeypatch.setattr(server, "chat_store", ChatStore(str(tmp_path / "web-sessions.json")))
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "market_analysis", "other", "Synthetic event", "", "attribution", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False, web=True))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    monkeypatch.setattr(server, "_build_chat_tool_defs", lambda _cfg: [{
        "type": "function", "function": {"name": "web_search", "description": "Synthetic search",
            "parameters": {"type": "object", "properties": {"query": {"type": "string"}},
                           "required": ["query"], "additionalProperties": False}},
    }])
    plan = ExecutionPlan.from_dict({
        "objective": "搜索公开信息", "source_mode": "general_web",
        "steps": [
            {"id": "web", "kind": "web_search", "required": True, "depends_on": []},
            {"id": "answer", "kind": "answer", "required": True, "depends_on": ["web"]},
        ], "acceptance": ["基于搜索来源回答"], "search_query": "Synthetic event",
    })
    monkeypatch.setattr(server.ExecutionPlanner, "plan", lambda *_args, **_kwargs: PlanningResult("validated", plan))

    def registry_factory(*, scope, policy, **_kwargs):
        graph_policy = ToolPolicy(
            intent=policy.intent, allowed_tools=("web_search",), max_calls=1, max_rounds=1,
            source_policy=SourcePolicy(local_pdf=False, historical_analysis=False, market_data=False, web=True),
        )
        runtime = SourceRuntime(scope, CallBudget(total=1, market=0, web=1), lambda _call: True)
        spec = ToolSpec(
            name="web_search", description="Synthetic public search", provider="web",
            operation="web_search", category="web",
            parameters={"type": "object", "properties": {"query": {"type": "string", "minLength": 1}},
                        "required": ["query"], "additionalProperties": False},
            execute=lambda _args: SourceResult(
                "raw", "web", "web_search", "web", "partial",
                content="Synthetic public search result", fetched_at="2026-10-27T10:00:00+08:00",
                payload=({"url": "https://example.test/synthetic", "title": "Synthetic notice",
                          "content": "Synthetic event details.", "published_at": "2026-10-27"},),
            ),
        )
        return graph_policy, ControlledToolRegistry(
            policy=graph_policy, available_specs=[spec], source_runtime=runtime,
        )

    monkeypatch.setattr(server, "_build_langgraph_web_registry", registry_factory)

    class FakeToolModel:
        def __init__(self):
            self.responses = [
                AIMessage(content="", tool_calls=[{"name": "web_search", "args": {"query": "SYNTHETIC: event"},
                                                     "id": "web-call-synthetic", "type": "tool_call"}]),
                AIMessage(content="Synthetic event details are reported by the public source.", tool_calls=[]),
            ]

        def bind_tools(self, _tools):
            return self

        def invoke(self, _messages):
            return self.responses.pop(0)

    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: FakeToolModel())
    session = server.chat_store.create_session()

    with TestClient(server.app) as client:
        response = client.post("/api/chat/stream", json={
            "question": "Synthetic event 最新公告是什么", "session_id": session["id"], "use_mcp": True,
        })

    events = _events(response)
    done = next(data for name, data in events if name == "done")
    run = done["run"]
    assert response.status_code == 200
    assert any(name == "tool_call" for name, _ in events)
    assert run["status"] == "partial"
    assert run["artifacts"][0]["url"] == "https://example.test/synthetic"
    assert run["tool_artifacts"][0]["tool_name"] == "web_search"
    assert sum(item["role"] == "assistant" for item in server.chat_store.get_session(session["id"])["messages"]) == 1
    assert all("tool_transcript" not in data and "pending_tool_calls" not in data for _, data in events)
    assert server.agent_graph_checkpoint_store is None


def test_asgi_disconnect_detaches_stream_but_graph_worker_persists_final_answer(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "disconnect-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "disconnect-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    registry = ChatRunRegistry(max_workers=1)
    monkeypatch.setattr(server, "chat_run_registry", registry)
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_knowledge", "none", "", "", "explain", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: FakeListChatModel(
        responses=["断线后仍会完成持久化。"],
    ))
    session = store.create_session()
    request = Request({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/api/chat/stream", "raw_path": b"/api/chat/stream", "query_string": b"",
        "headers": [], "client": ("test", 123), "server": ("test", 80),
    })

    async def consume_through_first_delta(response):
        iterator = response.body_iterator.__aiter__()
        captured = []
        run_id = ""
        while True:
            chunk = await iterator.__anext__()
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
            captured.append(text)
            for name, data in _events(type("Response", (), {"text": text})()):
                if name == "run_started":
                    run_id = data["run_id"]
            if "event: delta\n" in text:
                await iterator.aclose()
                return run_id

    try:
        with TestClient(server.app) as client:
            response = client.portal.call(server.chat_stream, server.StreamChatRequest(
                question="解释断线后会发生什么", session_id=session["id"], use_mcp=False,
            ), request)
            run_id = client.portal.call(consume_through_first_delta, response)
            assert run_id
            assert registry.wait(run_id, timeout=5)
            saved = store.get_session(session["id"])
            assistants = [item for item in saved["messages"] if item["role"] == "assistant"]
            assert len(assistants) == 1
            assert assistants[0]["run"]["status"] == "completed"
            assert assistants[0]["run"]["content"] == "断线后仍会完成持久化。"
    finally:
        registry.shutdown()


def test_asgi_explicit_cancel_persists_stopped_graph_run(tmp_path, monkeypatch):
    monkeypatch.setenv("CHAT_AGENT_CHECKPOINT_DB_PATH", str(tmp_path / "cancel-graph.sqlite3"))
    monkeypatch.setattr(server, "LANGGRAPH_GENERAL_CHAT_ENABLED", True)
    monkeypatch.setattr(server, "DATA_DIR", tmp_path)
    store = ChatStore(str(tmp_path / "cancel-sessions.json"))
    monkeypatch.setattr(server, "chat_store", store)
    monkeypatch.setattr(server, "task_manager", type("NoopTasks", (), {"shutdown": lambda self: None})())
    registry = ChatRunRegistry(max_workers=1)
    monkeypatch.setattr(server, "chat_run_registry", registry)
    fake_ai = MagicMock()
    fake_ai.api_key = "synthetic-test-key"
    monkeypatch.setattr(server, "ai_client", fake_ai)
    monkeypatch.setattr(server, "_prepare_chat_memory", lambda *_args: "")
    monkeypatch.setattr(server, "_analyze_chat_intent", lambda *_args: ChatIntentAnalysis(
        "financial_knowledge", "none", "", "", "explain", "", False, "",
    ))
    scope = Scope.whole_corpus(source_policy=SourcePolicy(local_pdf=False))
    monkeypatch.setattr(server, "_resolve_scope", lambda *_args, **_kwargs: server.ScopeResolution(scope, ""))
    entered, release = threading.Event(), threading.Event()

    class BlockingModel:
        def stream(self, _messages):
            entered.set()
            assert release.wait(timeout=5)
            yield AIMessageChunk(content="provider returned after cancel")

    monkeypatch.setattr(server, "create_chat_model", lambda **_kwargs: BlockingModel())
    session = store.create_session()
    request = Request({
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST", "scheme": "http",
        "path": "/api/chat/stream", "raw_path": b"/api/chat/stream", "query_string": b"",
        "headers": [], "client": ("test", 123), "server": ("test", 80),
    })

    async def next_run_started(response):
        iterator = response.body_iterator.__aiter__()
        while True:
            chunk = await iterator.__anext__()
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
            for name, data in _events(type("Response", (), {"text": text})()):
                if name == "run_started":
                    return iterator, data["run_id"]

    async def consume_stopped(iterator):
        while True:
            chunk = await iterator.__anext__()
            text = chunk.decode("utf-8") if isinstance(chunk, bytes) else str(chunk)
            if any(name == "stopped" for name, _ in _events(type("Response", (), {"text": text})())):
                return

    try:
        with TestClient(server.app) as client:
            response = client.portal.call(server.chat_stream, server.StreamChatRequest(
                question="解释取消后的持久状态", session_id=session["id"], use_mcp=False,
            ), request)
            iterator, run_id = client.portal.call(next_run_started, response)
            assert entered.wait(timeout=3)
            cancelled = client.portal.call(
                server.cancel_chat_run, run_id, server.CancelChatRunRequest(session_id=session["id"]),
            )
            assert cancelled["cancelled"] is True
            release.set()
            client.portal.call(consume_stopped, iterator)
            assert registry.wait(run_id, timeout=5)
            assistants = [item for item in store.get_session(session["id"])["messages"]
                          if item["role"] == "assistant"]
            assert len(assistants) == 1
            assert assistants[0]["run"]["status"] == "stopped"
            assert assistants[0]["run"]["content"] == ""
    finally:
        release.set()
        registry.shutdown()
