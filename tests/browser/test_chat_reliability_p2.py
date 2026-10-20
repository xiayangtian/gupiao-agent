"""P2 real-browser checks against a local fake app; never call external sources."""
from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import urllib.request
import uuid
from pathlib import Path

import pytest

from tests.browser.test_chat_source_runtime import AGENT_BROWSER, _browser

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).with_name("chat_reliability_p2_app.py")
pytestmark = pytest.mark.skipif(not Path(AGENT_BROWSER).is_file(), reason="agent-browser CLI unavailable")


@pytest.fixture(scope="module")
def app_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(LAUNCHER), str(port)], cwd=ROOT,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail("P2 fixture exited before becoming healthy")
            try:
                with urllib.request.urlopen(url + "/api/health", timeout=1):
                    break
            except OSError:
                time.sleep(.2)
        else:
            pytest.fail("P2 fixture did not become healthy")
        yield url
    finally:
        process.terminate()
        try:
            process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


def _send(session, question):
    _browser(session, "click", "#chat-new-btn")
    _browser(session, "fill", "#chat-input", question)
    _browser(session, "click", "#chat-send-btn")
    _browser(session, "wait", "#chat-history .chat-run")
    payload = _browser(session, "eval", "JSON.stringify((() => {const run=[...document.querySelectorAll('#chat-history .chat-run')].at(-1);"
                       "return {text:run?.textContent||'',note:run?.querySelector('.chat-run-status-note')?.textContent||'',"
                       "overflow:document.documentElement.scrollWidth>window.innerWidth};})())")
    return json.loads(payload["data"]["result"])


def _calls(url):
    with urllib.request.urlopen(url + "/_fixture/p2-calls", timeout=2) as response:
        return json.load(response)


def test_unscoped_market_request_defaults_to_a_share_today(app_url):
    session = "p2-market-default-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/chat")
    try:
        before = _calls(app_url)
        view = _send(session, "行情")
        assert "无法安全识别" not in view["text"]
        assert _calls(app_url) != before
        assert not view["overflow"]
        session_id = json.loads(_browser(session, "eval", "JSON.stringify(chatSessionId)")["data"]["result"])
        with urllib.request.urlopen(app_url + "/api/chat/sessions/" + session_id, timeout=5) as response:
            detail = json.load(response)
        run = next(message["run"] for message in reversed(detail["messages"])
                   if message.get("role") == "assistant" and message.get("run"))
        assert run["execution_plan"]["source_mode"] == "market_recap"
        assert run["execution_plan"]["window_origin"] == "default"
        assert run["execution_plan"]["market_window"]["label"] == "今日"
        assert run["retrieval_report_ids"] == []
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_company_without_report_market_and_recap_show_actual_coverage(app_url):
    session = "p2-coverage-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/chat")
    try:
        company = _send(session, "600519 2026-09-24 股价走势")
        assert "贵州茅台" in company["text"]
        assert "2026-09-24" in company["text"]
        recap = _send(session, "2026-09-24 A股复盘")
        assert "返回上限为 50 条" in recap["text"]
        assert "总量未知" in recap["text"]
        assert "行业资金流" in recap["text"]
        assert not recap["overflow"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_session_id_stays_stable_is_copyable_and_hidden_from_history_list(app_url):
    session = "p2-session-id-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/chat")
    try:
        _browser(session, "click", "#chat-new-btn")
        _browser(session, "wait", "#chat-session-identity code")
        first_id = json.loads(_browser(session, "eval", "JSON.stringify(document.querySelector('#chat-session-identity code')?.textContent || '')")["data"]["result"])
        assert first_id
        assert json.loads(_browser(session, "eval", "JSON.stringify(!!document.querySelector('#chat-session-identity [data-chat-action=\\\"copy-session-id\\\"]'))")["data"]["result"])
        _browser(session, "eval", "Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText:async value => {window.__copiedSessionId=value;}}})")
        _browser(session, "click", "#chat-session-identity [data-chat-action=\"copy-session-id\"]")
        copied = json.loads(_browser(session, "eval", "JSON.stringify({id:window.__copiedSessionId,status:document.querySelector('[data-chat-copy-status]')?.textContent||''})")["data"]["result"])
        assert copied["id"] == first_id
        assert copied["status"] == "已复制会话 ID"

        _browser(session, "fill", "#chat-input", "600519 2026-09-24 股价走势")
        _browser(session, "click", "#chat-send-btn")
        _browser(session, "wait", "#chat-history .chat-run")
        same_id = json.loads(_browser(session, "eval", "JSON.stringify(document.querySelector('#chat-session-identity code')?.textContent || '')")["data"]["result"])
        list_id = json.loads(_browser(session, "eval", "JSON.stringify(document.querySelector('.chat-session-item.active .chat-session-id code')?.textContent || '')")["data"]["result"])
        status = json.loads(_browser(session, "eval", "JSON.stringify({text:document.querySelector('#chat-history .chat-run-status')?.textContent||'',copy:!!document.querySelector('#chat-history [data-chat-action=\\\"copy-run-id\\\"]')})")["data"]["result"])
        assert same_id == first_id
        assert list_id == ""
        assert "反馈编号" not in status["text"] and not status["copy"]

        _browser(session, "fill", "#chat-input", "600519 今日行情")
        _browser(session, "click", "#chat-send-btn")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            count = json.loads(_browser(session, "eval", "JSON.stringify(document.querySelectorAll('#chat-history .chat-run').length)")["data"]["result"])
            if count >= 2:
                break
            time.sleep(.2)
        assert count >= 2
        assert json.loads(_browser(session, "eval", "JSON.stringify(document.querySelector('#chat-session-identity code')?.textContent || '')")["data"]["result"]) == first_id

        second_id = json.loads(_browser(session, "eval", "(async()=>{const r=await fetch('/api/chat/sessions',{method:'POST'});const d=await r.json();await openChatSession(d.session_id);return JSON.stringify(d.session_id)})()")["data"]["result"])
        assert second_id and second_id != first_id
        restored_id = json.loads(_browser(session, "eval", "(async()=>{await openChatSession(" + json.dumps(first_id) + ");return JSON.stringify(document.querySelector('#chat-session-identity code')?.textContent || '')})()")["data"]["result"])
        assert restored_id == first_id
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_knowledge_label_keyboard_and_mobile_overflow(app_url):
    session = "p2-knowledge-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/chat")
    try:
        _browser(session, "set", "viewport", "390", "844")
        before = _calls(app_url)
        view = _send(session, "什么是市盈率？")
        assert "依据通用知识回答，未查询外部资料" in view["note"]
        assert "市盈率" in view["text"]
        assert _calls(app_url) == before
        assert not view["overflow"]
        _browser(session, "click", "#chat-input")
        _browser(session, "press", "Tab")
        _browser(session, "press", "Shift+Tab")
        focus = _browser(session, "eval", "JSON.stringify((() => {const input=document.querySelector('#chat-input');"
                         "return {tag:document.activeElement?.tagName,aria:input?.getAttribute('aria-label'),"
                         "focus:getComputedStyle(input).outlineStyle};})())")
        focus_state = json.loads(focus["data"]["result"])
        assert focus_state["tag"] == "INPUT"
        assert focus_state["aria"] or _browser(session, "eval", "document.querySelector('#chat-input')?.placeholder")["data"]["result"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
        assert not [item for item in _browser(session, "console")["data"].get("messages", [])
                    if item.get("type") == "error"]
    finally:
        _browser(session, "close", allow_failure=True)
