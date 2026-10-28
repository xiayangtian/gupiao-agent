"""Local-only app fixture for LangGraph market-route browser acceptance."""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="chat-langgraph-market-browser-"))
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
os.environ["TASK_DB_PATH"] = str(_TMP / "tasks.sqlite3")
os.environ["CHAT_AGENT_CHECKPOINT_DB_PATH"] = str(_TMP / "graph.sqlite3")

import webapp.server as server  # noqa: E402
from webapp.chat_intent import ChatIntentAnalysis  # noqa: E402
from webapp.chat_models import Scope, SourcePolicy  # noqa: E402
from webapp.chat_policy import QuestionRoute  # noqa: E402
from webapp.chat_request_resolution import ResolvedRequest  # noqa: E402
from webapp.chat_store import ChatStore  # noqa: E402
from webapp.chat_time import MarketWindow  # noqa: E402

server.DATA_DIR = _TMP
server.chat_store = ChatStore(str(_TMP / "sessions.json"))
server.LANGGRAPH_GENERAL_CHAT_ENABLED = False
server.LANGGRAPH_MARKET_CHAT_ENABLED = True
server.ai_client.api_key = "synthetic-browser-key"
server._prepare_chat_memory = lambda *_args: ""
server._analyze_chat_intent = lambda *_args: ChatIntentAnalysis(
    "market_analysis", "none", "equity", "2026-10-28", "quote", "今日", False, "",
)


def _resolved_request(question, *_args, **_kwargs):
    if "复盘" in question or "大盘" in question:
        intent = "market_recap"
        window = MarketWindow("今日", "explicit", date(2026, 10, 28), date(2026, 10, 28), None)
        return ResolvedRequest(
            QuestionRoute(intent, False, True), question, window, None, "explicit",
            frozenset({"market_indices"}),
        )
    if "走势" in question or "近5日" in question:
        intent = "market_trend"
        window = MarketWindow("近5交易日", "rolling_trading_days", date(2026, 10, 22),
                              date(2026, 10, 28), 5)
        return ResolvedRequest(
            QuestionRoute(intent, True, True), question, window, None, "explicit",
            frozenset({"market_kline"}),
        )
    intent = "market_quote"
    window = MarketWindow("今日", "explicit", date(2026, 10, 28), date(2026, 10, 28), None)
    return ResolvedRequest(
        QuestionRoute(intent, True, True), question, window, None, "explicit",
        frozenset({"market_quote"}),
    )


server.resolve_chat_request = _resolved_request
server._resolve_scope = lambda _body, _run_id="", *, requires_company=False, **_kwargs: server.ScopeResolution(
    replace(
        Scope.company_only("600519", "Synthetic Company") if requires_company else Scope.whole_corpus(),
        source_policy=SourcePolicy(local_pdf=False, market_data=True),
    ), "",
)


class _MarketQA:
    def answer_from_context(self, _question, **kwargs):
        text = {
            "market_quote": "Synthetic quote data was retrieved for this request.",
            "market_trend": "Synthetic market trend was checked for the requested period.",
            "market_recap": "Synthetic market recap completed from index samples.",
        }[kwargs.get("market_intent")]
        yield {
            "type": "done", "answer": text,
            "market_claims": [], "market_draft_error": "", "model": "synthetic-market-model",
            "citations": [], "web_sources": [],
        }


def _forbidden_legacy_orchestrator(*_args, **_kwargs):
    raise AssertionError("market graph browser path must not call the legacy planner/executor")


server.ExecutionPlanner = _forbidden_legacy_orchestrator
server.ExecutionExecutor = _forbidden_legacy_orchestrator
server.RagConfig.load = staticmethod(lambda: type("Cfg", (), {
    "mcp_tools": False, "web_search": False, "web_search_timeout": 1,
    "mcp_max_tool_calls": 9, "mcp_max_tool_rounds": 0,
    "mcp_tool_whitelist": [], "market_recap_max_tool_calls": 9, "top_k": 4,
})())
server._build_chat_tool_defs = lambda _cfg: None
server._chat_qa_or_degraded = lambda: _MarketQA()
server.tencent_quote.realtime = lambda symbols: [{
    "symbol": symbols[0], "name": "Synthetic Company", "price": 123.4,
    "prev_close": 122.0, "time": "2026-10-28 15:00:00",
}]


def _synthetic_kline(symbol, *, period, count, adjust):
    if symbol == "600519":
        bars = [
            {"date": "2026-10-22", "close": 120.0},
            {"date": "2026-10-23", "close": 121.0},
            {"date": "2026-10-26", "close": 122.0},
            {"date": "2026-10-27", "close": 123.0},
            {"date": "2026-10-28", "close": 123.4},
        ]
    else:
        bars = [{"date": "2026-10-28", "close": 3000.0, "open": 2990.0}]
    return [dict(bar, symbol=symbol, kline_period=period) for bar in bars[-count:]]


server.tencent_quote.kline = _synthetic_kline


def main() -> None:
    import uvicorn
    uvicorn.run(server.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")


if __name__ == "__main__":
    main()
