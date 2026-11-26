"""Execute offline evaluation cases through the real chat ASGI/SSE route.

The runner drives the *actual* ``POST /api/chat/stream`` orchestration with frozen
Scope, clock, model, retrieval and market providers. Every provider entry point
counts its physical attempts, and outbound TCP is denied for the whole run, so a
missing injection fails the case instead of silently reaching a real service.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import socket
import time
import urllib.request
from collections import Counter
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping
from unittest.mock import patch

import httpx
import requests
from fastapi import FastAPI
from fastapi.testclient import TestClient

from webapp.chat_models import CompanyRef, Scope
from webapp.chat_runtime_eval_cases import RuntimeCase

HARNESS_VERSION = "chat-runtime-offline-v4"

# Frozen evaluation clock: the baseline must not change with the wall clock.
FROZEN_NOW = dt.datetime(2026, 10, 8, 15, 0, tzinfo=dt.timezone(dt.timedelta(hours=8)))
CORPUS_PATH = Path(__file__).resolve().parents[1] / "tests/fixtures/chat_runtime_eval_corpus.json"
_COMPANY_NAMES = {"601288": "农业银行", "600519": "贵州茅台", "600900": "长江电力"}

# Plan step kinds must match the server's frozen intent contract in webapp/execution_plan.py.
_INTENT_PLANS: Mapping[str, Mapping[str, Any]] = {
    "report_fact": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "financial_trend": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "company_trend": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "market_quote": {"source_mode": "external_market", "steps": [("quote", "market_quote", []), ("answer", "answer", ["quote"])]},
    "market_trend": {"source_mode": "external_market", "steps": [("kline", "market_kline", []), ("answer", "answer", ["kline"])]},
    "market_recap": {"source_mode": "market_recap", "steps": [("overview", "market_overview", []), ("answer", "answer", ["overview"])]},
    "general_knowledge": {"source_mode": "general_knowledge", "steps": [("answer", "answer", [])]},
    "research_task": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
}

_PLANS: Mapping[str, Mapping[str, Any]] = {
    "knowledge": {"source_mode": "general_knowledge", "steps": [("answer", "answer", [])]},
    "report": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "followup": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "failure": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "recovery": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "research": {"source_mode": "local_evidence", "steps": [("retrieve", "retrieve", []), ("answer", "answer", ["retrieve"])]},
    "market": {"source_mode": "external_market", "steps": [("quote", "market_quote", []), ("answer", "answer", ["quote"])]},
    "recap": {"source_mode": "market_recap", "steps": [("overview", "market_overview", []), ("answer", "answer", ["overview"])]},
}


@dataclass
class ProviderFixture:
    """Per-case physical-attempt counter; adapters call ``record_attempt`` at source entry."""

    version: str
    case_id: str = ""
    calls: Counter[str] = field(default_factory=Counter)
    limits: Mapping[str, int] = field(default_factory=dict)
    prompt_characters: int = 0
    selected_depth: str | None = None
    depth_contract_passed: bool | None = None
    web_search_enabled: bool = False
    research_synthesis_index: int = 0
    candidate_evidence_ids: set[str] = field(default_factory=set)
    ranked_evidence_ids: set[str] = field(default_factory=set)
    windowed_evidence_ids: set[str] = field(default_factory=set)
    cited_evidence_ids: set[str] = field(default_factory=set)

    def record_attempt(self, source: str) -> None:
        self.calls[source] += 1
        limit = self.limits.get(source)
        if limit is not None and self.calls[source] > limit:
            raise AssertionError(f"offline source call limit exceeded: {source}")

    def assert_all_calls_frozen(self) -> None:
        unknown = set(self.calls) - set(self.limits)
        exceeded = {name: count for name, count in self.calls.items()
                    if name in self.limits and count > self.limits[name]}
        if unknown or exceeded:
            raise AssertionError(f"unexpected provider attempts: unknown={sorted(unknown)} exceeded={exceeded}")


@dataclass(frozen=True)
class RuntimeObservation:
    events: tuple[str, ...]
    persisted_status: str
    answer: str
    session_id: str
    run_id: str
    call_attempts: Mapping[str, int]
    first_frame_seconds: float | None
    first_content_seconds: float | None
    total_seconds: float | None
    usage: Mapping[str, Any] | None
    facts: tuple[Mapping[str, Any], ...]
    artifacts: tuple[Mapping[str, Any], ...]
    terminal: Mapping[str, Any]
    prompt_characters: int = 0
    prompt_measure: str = "character_estimate"
    retrieval_diagnostics: Mapping[str, str] = field(default_factory=dict)
    selected_depth: str | None = None
    depth_contract_passed: bool | None = None
    research_loop: Mapping[str, Any] = field(default_factory=dict)
    research_claims: tuple[Mapping[str, Any], ...] = ()
    conflicts: tuple[Mapping[str, Any], ...] = ()


def _deny_network(*_args: Any, **_kwargs: Any) -> Any:
    raise AssertionError("offline chat evaluation attempted outbound network access")


def _network_guard(stack: ExitStack) -> None:
    """Block real TCP/HTTP transports; the ASGI TestClient transport stays in-process."""
    stack.enter_context(patch.object(socket, "create_connection", _deny_network))
    stack.enter_context(patch.object(socket.socket, "connect", _deny_network))
    stack.enter_context(patch.object(urllib.request, "urlopen", _deny_network))
    stack.enter_context(patch.object(requests.Session, "request", _deny_network))
    stack.enter_context(patch.object(httpx.HTTPTransport, "handle_request", _deny_network))
    stack.enter_context(patch.object(httpx.AsyncHTTPTransport, "handle_async_request", _deny_network))


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    for frame in text.replace("\r\n", "\n").split("\n\n"):
        if not frame.strip():
            continue
        event_name = "message"
        data_lines: list[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                event_name = line.partition(":")[2].strip()
            elif line.startswith("data:"):
                data_lines.append(line.partition(":")[2].lstrip())
        if not data_lines:
            continue
        try:
            data = json.loads("\n".join(data_lines))
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid SSE payload for {event_name}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"SSE payload for {event_name} must be an object")
        events.append((event_name, data))
    return events


def load_corpus(path: Path | None = None) -> tuple[dict[str, Any], ...]:
    """Load the versioned, synthetic offline evidence corpus."""
    raw = json.loads((path or CORPUS_PATH).read_text(encoding="utf-8"))
    if raw.get("schema_version") != 1 or not isinstance(raw.get("documents"), list):
        raise ValueError("corpus fixture must be schema_version 1 with a documents array")
    documents = []
    for document in raw["documents"]:
        if not isinstance(document, dict) or not document.get("report_id") or not document.get("text"):
            raise ValueError("corpus document requires report_id and text")
        entry = dict(document)
        entry.setdefault("id", str(entry.get("evidence_id") or entry["report_id"]))
        entry.setdefault("source", "pdf")
        entry.setdefault("section", "经营情况讨论")
        documents.append(entry)
    return tuple(documents)


class _FixtureStore:
    """Deterministic in-memory vector-store stand-in that still honours Scope where-filters."""

    def __init__(self, documents: Iterable[Mapping[str, Any]], fixture: ProviderFixture, *,
                 unavailable: bool, gap_documents: Iterable[Mapping[str, Any]] | None = None) -> None:
        def normalize(item: Mapping[str, Any]) -> dict[str, Any]:
            document = dict(item)
            document.setdefault("id", str(document.get("evidence_id") or document.get("report_id") or "fixture"))
            document.setdefault("source", "pdf")
            document.setdefault("section", "经营情况讨论")
            return document
        self._documents = tuple(normalize(document) for document in documents)
        self._gap_documents = (None if gap_documents is None
                               else tuple(normalize(document) for document in gap_documents))
        self._fixture = fixture
        self._unavailable = unavailable

    def query(self, _question: str, top_k: int = 8, where: Any = None) -> list[dict[str, Any]]:
        self._fixture.record_attempt("retrieval")
        if self._unavailable:
            raise RuntimeError("fixture retrieval unavailable")
        allowed: set[str] | None = None
        if isinstance(where, Mapping) and isinstance(where.get("report_id"), Mapping):
            allowed = {str(item) for item in where["report_id"].get("$in", ())}
        source_documents = (self._gap_documents
                            if self._fixture.calls["retrieval"] > 1 and self._gap_documents is not None
                            else self._documents)
        hits = [dict(document) for document in source_documents
                if allowed is None or document["report_id"] in allowed]
        self._fixture.candidate_evidence_ids.update(
            str(hit.get("evidence_id") or hit.get("id") or "") for hit in hits
        )
        return hits[:max(1, top_k)]

    def list_report_ids(self) -> list[str]:
        return sorted({str(document["report_id"]) for document in self._documents})


def _thaw_fixture(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_fixture(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [_thaw_fixture(child) for child in value]
    return value


class _FixtureAI:
    """Fixed model stand-in returning a case plan and a fixed answer; counts model attempts."""

    api_key = "offline-evaluation-key"

    def __init__(self, case: RuntimeCase, fixture: ProviderFixture) -> None:
        self._case = case
        self._fixture = fixture
        answers = case.provider_fixture.get("model") or ()
        first = answers[0] if answers else {}
        self._answer = str(first.get("answer") or "固定离线替身回答。") if isinstance(first, Mapping) else "固定离线替身回答。"
        self._model = str(first.get("model") or "fixed-offline") if isinstance(first, Mapping) else "fixed-offline"
        self._research_synthesis_index = 0

    def _plan_json(self) -> str:
        custom = self._case.provider_fixture.get("research_plan")
        if isinstance(custom, Mapping):
            return json.dumps(_thaw_fixture(custom), ensure_ascii=False)
        spec = _INTENT_PLANS.get(self._case.expected_intent) or _PLANS[self._case.category]
        return json.dumps({
            "objective": str(self._case.turns[-1]),
            "source_mode": spec["source_mode"],
            "steps": [{"id": step_id, "kind": kind, "required": True, "depends_on": list(depends)}
                      for step_id, kind, depends in spec["steps"]],
            "acceptance": ["固定离线用例按预期完成"],
        }, ensure_ascii=False)

    def _intent_json(self, messages: Any) -> str:
        """Return a frozen ChatIntentAnalysis fixture, distinct from planner JSON."""
        user_text = ""
        context_text = ""
        if isinstance(messages, (list, tuple)) and messages:
            raw = messages[-1].get("content") if isinstance(messages[-1], Mapping) else ""
            try:
                payload = json.loads(str(raw or ""))
            except json.JSONDecodeError:
                payload = {}
            if isinstance(payload, Mapping):
                user_text = str(payload.get("current_question") or "")
                context_text = str(payload.get("previous_context_data") or "")

        expected = self._case.expected_intent
        is_trend_followup = expected == "report_fact" and any(
            term in user_text for term in ("同比", "环比", "趋势", "历年")
        )
        code_match = re.search(r"(?<!\d)(\d{6})(?!\d)", user_text)
        stock_code = code_match.group(1) if code_match else ""
        if expected == "general_knowledge":
            category, subject_kind, subject_name, task_kind = "financial_knowledge", "none", "", "explain"
        elif expected in {"market_trend", "market_quote", "market_recap"}:
            category = "market_analysis"
            broad = expected == "market_recap"
            subject_kind = "broad_market" if broad else "equity"
            subject_name = "A股市场" if broad else (stock_code or "目标股票")
            task_kind = "recap" if broad else ("trend" if expected == "market_trend" else "quote")
        else:
            category, subject_kind = "financial_report", "equity"
            case_codes = tuple(str(item) for item in self._case.scope.get("companies", ()))
            fallback_company = _COMPANY_NAMES.get(case_codes[0], "目标公司") if case_codes else "目标公司"
            subject_name = next(
                (name for name in _COMPANY_NAMES.values() if name in user_text + context_text),
                fallback_company,
            )
            task_kind = "research" if expected == "research" else (
                "report_trend" if is_trend_followup else "report_fact"
            )
        time_pattern = r"(?:近\s*\d+\s*(?:年|月|日)|(?<!\d)\d{4}(?!\d)(?:年|[-/.]\d{1,2}月?)?(?:半年报|年报|季报)?|今天|今日|近期|最近)"
        time_match = re.search(time_pattern, user_text) or re.search(time_pattern, context_text)
        if (time_match is None or "年" not in time_match.group(0)) and is_trend_followup:
            period = str(self._case.scope.get("period") or "")
            if period and len(period) >= 4 and period[:4].isdigit():
                time_match = re.match(r".+", period[:4] + "年")
        return json.dumps({
            "category": category,
            "subject_kind": subject_kind,
            "subject_name": subject_name,
            "stock_code": stock_code,
            "task_kind": task_kind,
            "time_expression": time_match.group(0) if time_match else "",
            "needs_clarification": False,
            "clarification_question": "",
        }, ensure_ascii=False)

    def _research_synthesis_json(self, messages: Any) -> str:
        input_payload: Mapping[str, Any] = {}
        if isinstance(messages, (list, tuple)) and messages:
            raw = messages[-1].get("content") if isinstance(messages[-1], Mapping) else ""
            try:
                parsed = json.loads(str(raw or ""))
            except json.JSONDecodeError:
                parsed = {}
            if isinstance(parsed, Mapping):
                input_payload = parsed
        completed_steps = input_payload.get("completed_steps", input_payload.get("steps", ()))
        artifact_ids = [str(item.get("id")) for step in completed_steps
                        if isinstance(step, Mapping) for item in step.get("artifacts", ())
                        if isinstance(item, Mapping) and item.get("id")]
        fact_ids = [str(item.get("id")) for step in completed_steps
                    if isinstance(step, Mapping) for item in step.get("facts", ())
                    if isinstance(item, Mapping) and item.get("id")]
        sequence = self._case.provider_fixture.get("research_synthesis") or ()
        index = self._fixture.research_synthesis_index
        self._fixture.research_synthesis_index += 1
        if isinstance(sequence, (tuple, list)) and index < len(sequence):
            template = _thaw_fixture(sequence[index])
        else:
            if fact_ids:
                claim = {"id": "offline-supported-fact", "text": "范围内事实支持该结论。",
                         "kind": "verified_fact", "fact_ids": ["$fact_first"],
                         "artifact_ids": [], "assumptions": [], "status": "supported"}
            elif artifact_ids:
                claim = {"id": "offline-supported-artifact", "text": "范围内材料支持该研究判断。",
                         "kind": "evidence_based_inference", "fact_ids": [],
                         "artifact_ids": ["$artifact_last"], "assumptions": [], "status": "supported"}
            else:
                claim = {"id": "offline-unknown", "text": "当前材料不足以确认具体结论。",
                         "kind": "unknown_or_unverified", "fact_ids": [], "artifact_ids": [],
                         "assumptions": [], "status": "unverified"}
            template = {"answer": "已根据范围内材料整理结论；具体数值以可核验事实为准。",
                        "analysis": {"schema_version": 1, "claims": [claim],
                                     "open_gaps": [], "summary": "固定离线结构化综合。"}}
        serialized = json.dumps(template, ensure_ascii=False)
        replacements = {
            "$artifact_first": artifact_ids[0] if artifact_ids else "missing-artifact",
            "$artifact_last": artifact_ids[-1] if artifact_ids else "missing-artifact",
            "$fact_first": fact_ids[0] if fact_ids else "missing-fact",
            "$fact_last": fact_ids[-1] if fact_ids else "missing-fact",
        }
        for placeholder, value in replacements.items():
            serialized = serialized.replace(placeholder, value)
        return serialized

    def _record_prompt(self, messages: Any, system: Any, tools: Any = None) -> None:
        total = len(str(system or ""))
        if isinstance(messages, (list, tuple)):
            total += sum(len(str(message.get("content") or "")) for message in messages
                         if isinstance(message, Mapping))
        if tools:
            total += len(json.dumps(tools, ensure_ascii=False, sort_keys=True))
        self._fixture.prompt_characters += total

    def _record_answer_contract(self, system: Any) -> None:
        prompt = str(system or "")
        match = re.search(r"答案深度：(direct|analytical|research)", prompt)
        if not match:
            return
        depth = match.group(1)
        self._fixture.selected_depth = depth
        brief = "按用户指定保持简洁" in prompt
        required = (
            "verified_fact", "deterministic_calculation", "evidence_based_inference",
            "scenario_assumption", "unknown_or_unverified", "unsupported", "chain-of-thought",
        )
        contract_ok = all(marker in prompt for marker in required)
        if depth == "direct":
            contract_ok = contract_ok and "直接、简洁地回答" in prompt
        elif depth == "analytical" and brief:
            contract_ok = contract_ok and "简洁" in prompt and "证据" in prompt and "限制" in prompt
        elif depth == "analytical":
            contract_ok = contract_ok and all(marker in prompt for marker in (
                "核心判断", "关键数据", "支持证据", "反向信号", "限制",
            ))
        else:
            contract_ok = contract_ok and all(marker in prompt for marker in (
                "有界研究结构", "研究范围", "子问题", "结论", "未解事项",
            ))
        self._fixture.depth_contract_passed = contract_ok

    def chat(self, *, messages: Any = None, system: Any = None, response_format: Any = None, **_kwargs: Any) -> dict[str, Any]:
        self._fixture.record_attempt("model")
        self._record_prompt(messages, system)
        if isinstance(response_format, Mapping) and response_format.get("type") == "json_object":
            if "需求分析器" in str(system or ""):
                content = self._intent_json(messages)
            elif "金融研究综合器" in str(system or ""):
                content = self._research_synthesis_json(messages)
            else:
                content = self._plan_json()
            return {"content": content}
        return {"content": self._answer}

    def chat_stream(self, *, messages: Any = None, system: Any = None, tools: Any = None, **_kwargs: Any):
        self._fixture.record_attempt("model")
        self._record_prompt(messages, system, tools)
        self._record_answer_contract(system)
        if (self._fixture.web_search_enabled and self._case.id == "explicit-research"
                and self._fixture.calls["web"] == 0
                and any(isinstance(tool, Mapping)
                        and tool.get("function", {}).get("name") == "web_search"
                        for tool in (tools or ()))):
            yield {"type": "tool_calls", "tool_calls": [{
                "id": "fixture-search-1", "name": "web_search",
                "arguments": json.dumps({"query": "农业银行 2026 半年报 经营情况"}, ensure_ascii=False),
            }]}
            return
        answer = self._answer
        if self._case.id == "market-quote-only" and _kwargs.get("response_format") == {"type": "json_object"}:
            context = "\n".join(str(item.get("content") or "") for item in (messages or ())
                                if isinstance(item, Mapping))
            shared = re.search(r"公共字段适用于以下每条Fact：(\{[^\n]+\})", context)
            fact = re.search(r'(?m)^(\{"fact_id":"fact_[^\n]+\})$', context)
            if shared and fact:
                fields = json.loads(shared.group(1))
                fields.update(json.loads(fact.group(1)))
                answer = json.dumps({"answer": answer, "claims": [fields]}, ensure_ascii=False)
        yield {"type": "delta", "text": answer, "reasoning": ""}
        yield {"type": "done", "answer": answer, "reasoning": "",
               "model": self._model, "usage": {}}


class _FixtureRagConfig:
    """Controlled offline RAG/MCP configuration: no web search, no real models."""

    enabled = True
    store_path = ""
    chunk_size = 800
    chunk_overlap = 100
    top_k = 8
    embedding_model = "fixture-offline"
    auto_ingest = False
    enhanced_analysis = False
    analysis_dimensions: tuple[str, ...] = ()
    mcp_tools = True
    mcp_tool_timeout = 5
    mcp_max_tool_rounds = 3
    mcp_max_tool_calls = 4
    mcp_tool_whitelist: tuple[str, ...] = ()
    web_search = False
    web_search_timeout = 5
    market_recap_max_tool_calls = 16
    rerank = False
    rerank_candidates = 30
    rerank_score_threshold = 0.5
    rerank_margin_threshold = 0.05

    @classmethod
    def load(cls) -> "_FixtureRagConfig":
        return cls()


class _FixtureEvidenceNormalizer:
    """Evidence normalizer that maps fixture citations to PDF artifacts without a real file.

    The file-existence lookup is local infrastructure, not the security invariant; Scope
    membership and fact derivation still run through the real FactNormalizer path.
    """

    def __init__(self, *_args: Any, **_kwargs: Any) -> None:
        from webapp.chat_evidence import EvidenceNormalizer
        self._real = EvidenceNormalizer()

    def normalize_rag_citations(self, citations: Any, *, analysis_dir: str, reports_dir: str,
                                jump_version: int) -> tuple[Any, ...]:
        from webapp.chat_evidence import pdf_page_url
        from webapp.chat_models import EvidenceArtifact

        artifacts = []
        for citation in citations or ():
            if not isinstance(citation, Mapping):
                continue
            if str(citation.get("source") or "") != "pdf":
                continue
            page = citation.get("page")
            snippet = str(citation.get("snippet") or "")
            report_id = str(citation.get("report_id") or "")
            if not report_id or not snippet or not isinstance(page, int) or isinstance(page, bool) or page <= 0:
                continue
            filename = f"{report_id.replace(':', '-')}.pdf"
            artifacts.append(EvidenceArtifact.pdf(
                report_id, filename, page, snippet,
                pdf_url=pdf_page_url(filename, page, jump_version),
            ))
        return tuple(artifacts)

    def normalize_web_sources(self, rows: Any, *, fetched_at: str) -> tuple[Any, ...]:
        return self._real.normalize_web_sources(rows, fetched_at=fetched_at)

    def normalize_tool_event(self, *args: Any, **kwargs: Any) -> Any:
        return self._real.normalize_tool_event(*args, **kwargs)


class _FixtureMarketMcp:
    """Local MCP stand-in for the recap aggregation; counts one attempt per tool call."""

    def __init__(self, fixture: ProviderFixture) -> None:
        self._fixture = fixture

    def call_tool(self, name: str, _arguments: Any = None, **_kwargs: Any) -> dict[str, Any]:
        self._fixture.record_attempt("mcp")
        return {"tool": name, "as_of": "2026-10-08",
                "data": [{"name": name, "date": "2026-10-08", "pool_count": 50}],
                "note": "固定离线替身聚合结果，仅代表样本池"}


class _FixtureQuote:
    """Local Tencent quote stand-in; never reaches the network."""

    def __init__(self, fixture: ProviderFixture, rows: Iterable[Mapping[str, Any]]) -> None:
        self._fixture = fixture
        self._rows = tuple(dict(row) for row in rows)

    def realtime(self, symbols: Iterable[str] = (), **_kwargs: Any) -> list[dict[str, Any]]:
        self._fixture.record_attempt("market")
        wanted = {str(symbol) for symbol in symbols}
        return [dict(row) for row in self._rows if not wanted or str(row.get("symbol")) in wanted]

    def kline(self, symbol: str, **_kwargs: Any) -> list[dict[str, Any]]:
        self._fixture.record_attempt("market")
        return [dict(row) for row in self._rows if str(row.get("symbol")) == str(symbol)]

    def indices(self, **_kwargs: Any) -> list[dict[str, Any]]:
        self._fixture.record_attempt("market")
        return [dict(row) for row in self._rows]


class OfflineChatHarness:
    """Apply the case's frozen providers to the real server module for one case."""

    def __init__(self, case: RuntimeCase, *, workspace: Path, corpus: Iterable[Mapping[str, Any]] | None = None,
                 context_window_strategy: str = "relevance", context_budget_enabled: bool = True,
                 proactive_web_search: bool = False) -> None:
        if context_window_strategy not in {"legacy", "relevance"}:
            raise ValueError("unsupported context window strategy")
        self.case = case
        self.workspace = workspace
        self.context_window_strategy = context_window_strategy
        self.context_budget_enabled = bool(context_budget_enabled)
        self.proactive_web_search = bool(proactive_web_search)
        web_fixture = self.case.provider_fixture.get("web")
        fixture_web_available = not (isinstance(web_fixture, Mapping) and web_fixture.get("available") is False)
        self.web_search_enabled = bool(self.proactive_web_search and fixture_web_available)
        self.fixture = ProviderFixture(version="fixed-offline-v2", case_id=case.id, limits=case.max_calls,
                                       web_search_enabled=self.web_search_enabled)
        self._corpus = tuple(corpus if corpus is not None else load_corpus())

    def _frozen_scope(self) -> Scope:
        raw = self.case.scope
        mode = str(raw.get("mode") or "")
        codes = tuple(str(code) for code in raw.get("companies") or ())
        report_ids = tuple(str(item) for item in raw.get("report_ids") or ())
        if mode in {"general_knowledge", "whole_corpus"} or not codes:
            return Scope("whole_corpus", (), (), fallback_reason="离线评测冻结范围")
        company = CompanyRef(codes[0], _COMPANY_NAMES.get(codes[0], codes[0]))
        return Scope("company_only", (company,), report_ids)

    def _retrieval_unavailable(self) -> bool:
        entries = self.case.provider_fixture.get("retrieval") or ()
        return any(isinstance(entry, Mapping) and entry.get("error") for entry in entries)

    def _install(self, stack: ExitStack, server: Any) -> None:
        from financial_report_fetcher.rag.qa import RagQA

        initial_documents = self.case.provider_fixture.get("retrieval_override", self._corpus)
        gap_documents = self.case.provider_fixture.get("gap_retrieval")
        store = _FixtureStore(initial_documents, self.fixture,
                              unavailable=self._retrieval_unavailable(), gap_documents=gap_documents)
        ai = _FixtureAI(self.case, self.fixture)
        fixture = self.fixture

        class FixtureGraphModel:
            def stream(self, messages: Any):
                from langchain_core.messages import AIMessageChunk
                fixture.record_attempt("model")
                system = next((getattr(message, "content", "") for message in messages
                               if getattr(message, "type", "") == "system"), "")
                ai._record_prompt([], system)
                ai._record_answer_contract(system)
                yield AIMessageChunk(content=ai._answer)

            def bind_tools(self, _tools: Any):
                return self

            def invoke(self, messages: Any):
                from langchain_core.messages import AIMessage
                return AIMessage(content="".join(chunk.content for chunk in self.stream(messages)))
        def fixture_tool_executor(name: str, arguments: Mapping[str, Any]) -> str:
            if name != "web_search":
                raise AssertionError(f"unexpected offline tool: {name}")
            self.fixture.record_attempt("web")
            return json.dumps({"source": "web_search", "results": [{
                "title": "固定离线资讯背景", "url": "https://fixture.invalid/research",
                "content": "固定离线替身资讯，用于验证研究搜索来源持久化。",
                "date": "2026-10-08", "query": arguments.get("query", ""),
            }]}, ensure_ascii=False)
        rag_qa = RagQA(store, ai, top_k=8,
                       tool_executor=fixture_tool_executor if self.web_search_enabled else None,
                       company_code_resolver=lambda _text: None,
                       context_window_strategy=self.context_window_strategy,
                       context_budget_enabled=self.context_budget_enabled)
        original_query = rag_qa._query_with_priority
        original_context_evidence = rag_qa._context_evidence
        original_build_citations = rag_qa._build_citations

        def tracked_query(*args: Any, **kwargs: Any):
            hits = original_query(*args, **kwargs)
            self.fixture.ranked_evidence_ids.update(
                str(hit.get("evidence_id") or hit.get("id") or "") for hit in hits
            )
            return hits

        def tracked_context_evidence(hits: Any, question: str):
            evidence = original_context_evidence(hits, question)
            for hit, item in zip(hits, evidence):
                passage = rag_qa._selected_passage(hit, question)
                for claim in self.case.expected_claims:
                    if (claim.evidence_id == item["id"] and claim.subject in passage
                            and str(claim.value) in passage):
                        self.fixture.windowed_evidence_ids.add(claim.evidence_id)
            return evidence

        def tracked_citations(hits: Any, answer: str, question: str | None = None):
            import re
            for number in re.findall(r"\[(\d+)\]", answer or ""):
                index = int(number) - 1
                if 0 <= index < len(hits):
                    hit = hits[index]
                    self.fixture.cited_evidence_ids.add(
                        str(hit.get("evidence_id") or hit.get("id") or "")
                    )
            return original_build_citations(hits, answer, question)

        rag_qa._query_with_priority = tracked_query
        rag_qa._context_evidence = tracked_context_evidence
        rag_qa._build_citations = tracked_citations
        quote_rows = self.case.provider_fixture.get("market") or ()
        scope = self._frozen_scope()
        market_rows = tuple(dict(row) for row in quote_rows if isinstance(row, Mapping))
        use_mcp = self.case.category == "recap"
        case_web_available = self.web_search_enabled
        case_rag_config = type("CaseRagConfig", (_FixtureRagConfig,), {
            "mcp_max_tool_calls": 7 if use_mcp else _FixtureRagConfig.mcp_max_tool_calls,
            "web_search": case_web_available,
        })

        def frozen_scope(_body: Any, _run_id: str = "", *, requires_company: bool = False,
                         question: str | None = None) -> Any:
            from webapp.chat_scope import ScopeResolution
            if scope.mode == "whole_corpus" and requires_company:
                return ScopeResolution(None, "离线评测未提供公司范围。")
            return ScopeResolution(scope)

        def frozen_window(question: str) -> Any:
            from webapp.chat_time import resolve_market_window
            return resolve_market_window(question, now=FROZEN_NOW)

        original_resolve_request = server.resolve_chat_request

        def frozen_request(question: str, scope_request: Any, pending: Any, _now: Any, **kwargs: Any):
            return original_resolve_request(question, scope_request, pending, FROZEN_NOW, **kwargs)

        patches = {
            "DATA_DIR": self.workspace,
            "chat_store": _isolated_store(self.workspace),
            "ai_client": ai,
            "create_chat_model": lambda **_kwargs: FixtureGraphModel(),
            "rag_qa": rag_qa,
            "rag_store": None,  # The app lifespan must not close/reopen the host store between cases.
            "tencent_quote": _FixtureQuote(self.fixture, market_rows),
            "_resolve_scope": frozen_scope,
            "resolve_market_window": frozen_window,
            "resolve_chat_request": frozen_request,
            "EvidenceNormalizer": _FixtureEvidenceNormalizer,
            "RagConfig": case_rag_config,
            "market_data_mcp": _FixtureMarketMcp(self.fixture),
            "_mcp_tool_defs_cache": [
                {"type": "function", "function": {"name": "stock_zt_pool"}},
                {"type": "function", "function": {"name": "stock_sector_fund_flow_rank"}},
                {"type": "function", "function": {"name": "get_realtime_quote"}},
            ],
        }
        for name, value in patches.items():
            stack.enter_context(patch.object(server, name, value))
        if case_web_available:
            class NoDeepSeek:
                available = False
                def __init__(self, *args: Any, **kwargs: Any):
                    pass

            class FixtureWebSearch:
                available = True
                def __init__(self, *args: Any, **kwargs: Any):
                    pass
                def search(inner_self, query: str) -> str:
                    self.fixture.record_attempt("web")
                    return json.dumps({"source": "web_search", "results": [{
                        "title": "固定离线资讯背景", "url": "https://fixture.invalid/news",
                        "content": "固定离线替身资讯，仅用于验证搜索来源接线。",
                        "date": "2026-10-08", "query": query,
                    }]}, ensure_ascii=False)

            stack.enter_context(patch.object(server, "DeepSeekWebSearch", NoDeepSeek))
            stack.enter_context(patch.object(server, "TavilyWebSearch", FixtureWebSearch))
            stack.enter_context(patch.object(server, "_search_usage_store", lambda: server.SearchUsageStore(
                str(self.workspace / "search-usage.sqlite3"))))

        web_tool = [{"type": "function", "function": {"name": "web_search", "parameters": {
            "type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"],
        }}}] if case_web_available else []
        if use_mcp:
            recap_tools = [
                {"type": "function", "function": {"name": "stock_zt_pool", "parameters": {"type": "object", "properties": {}}}},
                {"type": "function", "function": {"name": "stock_sector_fund_flow_rank", "parameters": {"type": "object", "properties": {}}}},
            ]
            stack.enter_context(patch.object(server, "_build_chat_tool_defs", lambda _cfg: recap_tools + web_tool))
            stack.enter_context(patch.object(server, "_build_chat_tool_executor", _fixture_recap_executor(self.fixture)))
        else:
            stack.enter_context(patch.object(server, "_build_chat_tool_defs", lambda _cfg: web_tool or None))

    def run(self, app: FastAPI) -> RuntimeObservation:
        from webapp import server

        self.workspace.mkdir(parents=True, exist_ok=True)
        with ExitStack() as stack:
            _network_guard(stack)
            stack.enter_context(patch.dict(os.environ, {"TASK_DB_PATH": str(self.workspace / "tasks.sqlite3")}))
            self._install(stack, server)
            return _drive(self.case, app, self.fixture, web_search_enabled=self.web_search_enabled)


def _fixture_recap_executor(fixture: ProviderFixture):
    """MCP executor stand-in for the recap case; counts one physical attempt per call."""
    def build(_cfg: Any, **_kwargs: Any):
        def execute(name: str, _arguments: Mapping[str, Any]) -> str:
            fixture.record_attempt("mcp")
            return json.dumps({"tool": name, "pool_count": 50, "note": "固定离线替身聚合结果"}, ensure_ascii=False)
        return execute
    return build


def _isolated_store(workspace: Path):
    from webapp.chat_store import ChatStore
    return ChatStore(str(workspace / "sessions.json"))


def _drive(case: RuntimeCase, app: FastAPI, fixture: ProviderFixture, *, web_search_enabled: bool = False) -> RuntimeObservation:
    """POST each turn to /api/chat/stream and inspect its durable final AnswerRun.

    Starlette's TestClient buffers StreamingResponse bodies, so timing fields are
    deliberately unavailable instead of being misreported as server latency.
    """
    session_id = ""
    all_events: list[tuple[str, dict[str, Any]]] = []
    started = time.perf_counter()
    with TestClient(app) as client:
        for turn in case.turns:
            response = client.post("/api/chat/stream", json={
                "question": turn,
                "session_id": session_id or None,
                "use_mcp": case.category == "recap" or web_search_enabled,
                "scope_mode": "auto",
            })
            if response.status_code != 200:
                raise RuntimeError(f"offline chat endpoint returned HTTP {response.status_code}")
            events = _parse_sse(response.text)
            all_events.extend(events)
            session_event = next((payload for name, payload in events if name == "session"), None)
            if session_event and isinstance(session_event.get("session_id"), str):
                session_id = session_event["session_id"]
            if not session_id:
                raise AssertionError("chat stream did not provide a session identity")
            terminal_events = [(name, payload) for name, payload in events
                               if name in {"done", "error", "stopped", "supplement_needed"}]
            if len(terminal_events) != 1:
                raise AssertionError(f"expected exactly one terminal SSE event, got {len(terminal_events)}")
    elapsed = time.perf_counter() - started
    fixture.assert_all_calls_frozen()
    names = [name for name, _ in all_events]
    run_ids = [payload.get("run_id") for name, payload in all_events if name == "run_started"]
    if len(run_ids) != len(case.turns) or any(not value for value in run_ids):
        raise AssertionError("each chat turn must emit exactly one run_started identity")
    final_name, terminal = next((name, payload) for name, payload in reversed(all_events)
                                if name in {"done", "error", "stopped", "supplement_needed"})
    run = terminal.get("run") if isinstance(terminal.get("run"), dict) else {}
    status = str(run.get("status") or ("failed" if final_name == "error" else final_name))
    answer = str(run.get("content") or terminal.get("answer") or terminal.get("error") or "")
    # Re-read durable state from the server ChatStore rather than trusting SSE alone.
    from webapp import server
    saved = server.chat_store.get_session(session_id) or {}
    durable_run = next((message.get("run") for message in reversed(saved.get("messages", []))
                        if isinstance(message, dict) and isinstance(message.get("run"), dict)
                        and message["run"].get("id") == run_ids[-1]), None)
    if durable_run is None:
        raise AssertionError("terminal AnswerRun was not persisted in ChatStore")
    if durable_run.get("status") != status:
        raise AssertionError("terminal SSE status does not match the persisted AnswerRun")
    research_loop: dict[str, Any] = {
        "iterations": 0, "source_calls": 0, "new_facts": 0,
        "new_artifacts": 0, "decision": "none", "stop_reason": "", "no_gain_calls": 0,
    }
    research_claims: tuple[Mapping[str, Any], ...] = ()
    conflicts: tuple[Mapping[str, Any], ...] = ()
    research_run_id = durable_run.get("research_run_id")
    research_run = (server.chat_store.get_research_run(session_id, research_run_id)
                    if isinstance(research_run_id, str) and research_run_id else None)
    if research_run is not None:
        iterations = research_run.iterations
        latest = iterations[-1] if iterations else None
        research_loop = {
            "iterations": len(iterations),
            "source_calls": sum(item.calls_used for item in iterations),
            "new_facts": sum(len(item.new_fact_ids) for item in iterations),
            "new_artifacts": sum(len(item.new_artifact_ids) for item in iterations),
            "decision": latest.decision if latest is not None else "none",
            "stop_reason": latest.stop_reason if latest is not None else "",
            "no_gain_calls": sum(item.decision in {"no_gain", "duplicate"} for item in iterations),
        }
        conflicts = tuple(
            conflict for step in research_run.step_runs for conflict in step.conflicts
        )
        final_analysis = next((step.analysis for step in reversed(research_run.step_runs)
                               if step.status == "completed" and step.analysis is not None), None)
        if final_analysis is not None:
            research_claims = tuple({
                "kind": claim.kind, "status": claim.status, "text": claim.text,
                "fact_ids": claim.fact_ids, "artifact_ids": claim.artifact_ids,
            } for claim in final_analysis.claims)
    from webapp.chat_retrieval_window import diagnose_retrieval

    return RuntimeObservation(
        events=tuple(names), persisted_status=status, answer=answer,
        session_id=session_id, run_id=str(run_ids[-1]),
        call_attempts=dict(fixture.calls), first_frame_seconds=None,
        first_content_seconds=None, total_seconds=elapsed,
        usage=run.get("usage") if isinstance(run.get("usage"), dict) else None,
        facts=tuple(item for item in durable_run.get("facts", []) if isinstance(item, Mapping)),
        artifacts=tuple(item for item in durable_run.get("artifacts", []) if isinstance(item, Mapping)),
        terminal=terminal,
        prompt_characters=fixture.prompt_characters,
        prompt_measure="character_estimate",
        selected_depth=fixture.selected_depth,
        depth_contract_passed=fixture.depth_contract_passed,
        research_loop=research_loop,
        research_claims=research_claims,
        conflicts=conflicts,
        retrieval_diagnostics={
            claim.evidence_id: diagnose_retrieval(
                claim.evidence_id,
                candidate_ids=tuple(fixture.candidate_evidence_ids),
                ranked_ids=tuple(fixture.ranked_evidence_ids),
                windowed_ids=tuple(fixture.windowed_evidence_ids),
                cited_ids=tuple(fixture.cited_evidence_ids),
            )
            for claim in case.expected_claims if "#p" in claim.evidence_id
        },
    )


def run_case(case: RuntimeCase, app: FastAPI, *, fixture: ProviderFixture | None = None,
             workspace: Path | None = None) -> RuntimeObservation:
    """Evaluate one case end-to-end against its own frozen providers."""
    if workspace is None:
        import tempfile
        workspace = Path(tempfile.mkdtemp(prefix=f"chat-eval-{case.id}-"))
    harness = OfflineChatHarness(case, workspace=workspace)
    if fixture is not None:
        harness.fixture = fixture
    return harness.run(app)
