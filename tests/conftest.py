"""Isolate lifecycle tests from live news, chat history and graph checkpoints."""

import atexit
import os
import shutil
import tempfile
from pathlib import Path


_TEST_DATA = Path(tempfile.mkdtemp(prefix="gp-agent-news-tests-"))
os.environ["INVESTMENT_NEWS_DB_PATH"] = str(_TEST_DATA / "investment_news.sqlite3")
os.environ["INVESTMENT_NEWS_SCHEDULER_ENABLED"] = "0"
os.environ["CHAT_AGENT_GRAPH_GENERAL_ENABLED"] = "0"
os.environ["CHAT_AGENT_GRAPH_MARKET_ENABLED"] = "0"
atexit.register(shutil.rmtree, _TEST_DATA, ignore_errors=True)

# Import before server.py creates module-level stores. Tests must never share
# a session file or checkpoint database with the developer's running service.
from webapp import chat_store as _chat_storage
_chat_storage.DEFAULT_PATH = str(_TEST_DATA / "chat_sessions.json")
os.environ["CHAT_AGENT_CHECKPOINT_DB_PATH"] = str(_TEST_DATA / "chat_checkpoints.sqlite3")
