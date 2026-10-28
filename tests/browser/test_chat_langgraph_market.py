"""Real-browser coverage for checkpointed market chat, history and mobile layout."""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).resolve().parent / "chat_langgraph_market_app.py"
from webapp.browser_preflight import find_usable_agent_browser  # noqa: E402

AGENT_BROWSER = find_usable_agent_browser((
    os.environ.get("AGENT_BROWSER"), shutil.which("agent-browser"),
    str(Path.home() / ".pi/agent/npm/node_modules/.bin/agent-browser"),
))
pytestmark = pytest.mark.skipif(AGENT_BROWSER is None, reason="agent-browser CLI unavailable")


def _port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _browser(session, *args):
    result = subprocess.run(
        [AGENT_BROWSER, "--session", session, "--json", *args], cwd=ROOT,
        capture_output=True, text=True, timeout=25,
    )
    if result.returncode:
        pytest.fail(result.stderr or result.stdout)
    payload = json.loads(result.stdout)
    if not payload.get("success"):
        pytest.fail(str(payload.get("error")))
    return payload


@pytest.fixture
def app_url():
    port = _port()
    process = subprocess.Popen(
        [sys.executable, str(LAUNCHER), str(port)], cwd=ROOT,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if process.poll() is not None:
                pytest.fail("LangGraph market browser fixture exited before startup")
            try:
                from urllib.request import urlopen
                with urlopen(url + "/api/health", timeout=1):
                    break
            except OSError:
                time.sleep(0.2)
        else:
            pytest.fail("LangGraph market browser fixture did not become healthy")
        yield url
    finally:
        process.terminate()
        try:
            process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


@pytest.mark.parametrize(("question", "expected_answer", "expected_status"), [
    ("获取600519今日股价", "Synthetic quote data was retrieved", "已完成"),
    ("分析600519近5日走势", "Synthetic market trend was checked", "已完成"),
    ("复盘今日大盘", "Synthetic market recap completed", "部分完成"),
])
def test_market_graph_answer_persists_and_fits_mobile_viewport(app_url, question, expected_answer, expected_status):
    session = "chat-langgraph-market-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/chat")
    try:
        _browser(session, "fill", "#chat-input", question)
        _browser(session, "click", "#chat-send-btn")
        _browser(session, "wait", "#chat-history .chat-run-status-label")
        first = _browser(session, "eval", """JSON.stringify((() => ({
          text: document.querySelector('#chat-history').textContent,
          status: document.querySelector('#chat-history .chat-run-status-label')?.textContent || '',
          width: document.documentElement.scrollWidth, inner: window.innerWidth
        }))())""")
        rendered = json.loads(first["data"]["result"])
        assert expected_answer in rendered["text"]
        assert expected_status in rendered["status"]

        _browser(session, "reload")
        _browser(session, "wait", "#chat-session-list .chat-session-item")
        _browser(session, "click", "#chat-session-list .chat-session-item")
        restored = _browser(session, "eval", "document.querySelector('#chat-history').textContent")
        assert expected_answer in restored["data"]["result"]

        _browser(session, "set", "viewport", "390", "844")
        mobile = _browser(session, "eval", "JSON.stringify({width:document.documentElement.scrollWidth,inner:window.innerWidth})")
        dimensions = json.loads(mobile["data"]["result"])
        assert dimensions["width"] <= dimensions["inner"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
        console = _browser(session, "console")["data"].get("messages", [])
        assert not [message for message in console if message.get("type") == "error"]
    finally:
        _browser(session, "close")
