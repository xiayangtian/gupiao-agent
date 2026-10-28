"""Local-only app fixture for LangGraph general-chat browser acceptance."""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_TMP = Path(tempfile.mkdtemp(prefix="chat-langgraph-browser-"))
atexit.register(shutil.rmtree, _TMP, ignore_errors=True)
os.environ["TASK_DB_PATH"] = str(_TMP / "tasks.sqlite3")
os.environ["CHAT_AGENT_CHECKPOINT_DB_PATH"] = str(_TMP / "graph.sqlite3")

from langchain_core.language_models.fake_chat_models import FakeListChatModel  # noqa: E402

import webapp.server as server  # noqa: E402
from webapp.chat_intent import ChatIntentAnalysis  # noqa: E402
from webapp.chat_store import ChatStore  # noqa: E402

server.DATA_DIR = _TMP
server.chat_store = ChatStore(str(_TMP / "sessions.json"))
server.LANGGRAPH_GENERAL_CHAT_ENABLED = True
server.ai_client.api_key = "offline-browser-fixture"
server._prepare_chat_memory = lambda *_args: ""
server._analyze_chat_intent = lambda *_args: ChatIntentAnalysis(
    "financial_knowledge", "none", "", "", "explain", "", False, "",
)
server.RagConfig.load = staticmethod(lambda: type("Cfg", (), {
    "mcp_tools": False, "web_search": False, "mcp_max_tool_calls": 0,
    "mcp_max_tool_rounds": 0, "mcp_tool_whitelist": [], "top_k": 4,
})())
server._build_chat_tool_defs = lambda _cfg: None
server.create_chat_model = lambda **_kwargs: FakeListChatModel(responses=[
    "分散投资可以降低个别资产带来的非系统性风险，但不能消除整体市场风险。",
])


def main() -> None:
    import uvicorn
    uvicorn.run(server.app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")


if __name__ == "__main__":
    main()
