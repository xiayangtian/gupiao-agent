"""回答核验观察模式的前端展示回归。"""
import json

import pytest

from tests.browser.test_chat_trust_flow import (
    AGENT_BROWSER, _chat_stream, _console_errors, _eval, _page_errors,
    actual_app_url, browser_session,
)

pytestmark = pytest.mark.skipif(AGENT_BROWSER is None, reason="agent-browser CLI 不可用，无法执行真实应用浏览器回归")


def test_numeric_observation_keeps_candidate_visible_without_policy_panel(browser_session):
    rendered = _eval(browser_session, """(() => {
      const box = document.querySelector('#chat-history');
      box.innerHTML = '';
      appendAssistantRun('#chat-history', {
        content: '营收为 100 亿元。',
        run: {
          status: 'partial',
          tool_policy: {intent: 'report_fact'},
          verification_report: {status: 'blocked', issues:[
            {code: 'unsupported_numeric_claim', severity: 'blocked'}
          ]}
        }
      });
      return JSON.stringify({
        text: box.textContent,
        candidate: box.querySelector('.chat-msg.assistant')
          ? box.querySelector('.chat-msg.assistant').textContent : '',
        policyBlocks: box.querySelectorAll('.chat-policy').length,
        verificationBlocks: box.querySelectorAll('.chat-verification').length,
        overflow: document.documentElement.scrollWidth > window.innerWidth
      });
    })()""")
    assert "营收为 100 亿元。" in rendered["candidate"]
    assert rendered["policyBlocks"] == 0
    assert rendered["verificationBlocks"] == 0
    assert "本次分析依据" not in rendered["text"]
    assert "没有找到可核实的公开披露" not in rendered["text"]
    assert rendered["overflow"] is False
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


def test_m2_policy_fixture_covers_industry_realtime_event_conflict_tool_failure_and_scope(browser_session, actual_app_url):
    def stream(question, *, scope_mode="company_only"):
        return _chat_stream(actual_app_url, {
            "question": question,
            "scope_mode": scope_mode,
            "focus_report": {"code": "601288", "period": "2026-06-30"},
            "use_mcp": True,
        })

    industry_session, industry_events = stream("农业银行行业验收", scope_mode="auto")
    industry_run = next(event for event in industry_events if event["event"] == "done")["data"]["run"]
    assert industry_run["scope"]["mode"] == "company_industry"

    realtime_session, realtime_events = stream("农业银行实时验收")
    realtime_run = next(event for event in realtime_events if event["event"] == "done")["data"]["run"]
    assert realtime_run["facts"][0]["verification"] == "reference"
    assert realtime_run["facts"][0]["as_of"]

    event_session, event_events = stream("农业银行公告事件验收")
    event_run = next(event for event in event_events if event["event"] == "done")["data"]["run"]
    assert event_run["artifacts"][0]["source"] == "web"

    conflict_session, conflict_events = stream("农业银行冲突验收")
    conflict_run = next(event for event in conflict_events if event["event"] == "done")["data"]["run"]
    assert conflict_run["verification_report"]["status"] == "partial"
    assert conflict_run["conflicts"]

    _, failed_events = stream("农业银行工具失败验收")
    failed_run = next(event for event in failed_events if event["event"] == "done")["data"]["run"]
    assert failed_run["status"] == "partial"

    _, scope_events = stream("农业银行范围越界验收")
    scope_run = next(event for event in scope_events if event["event"] == "done")["data"]["run"]
    assert scope_run["facts"] == []

    for session_id, expected_text in (
        (industry_session, "本地可检索同业样本"),
        (realtime_session, "外部参考"),
        (event_session, "公告"),
        (conflict_session, "存在口径/时间差异"),
    ):
        rendered = _eval(browser_session, f"""(async () => {{
          await openChatSession({json.dumps(session_id)});
          await new Promise(resolve => setTimeout(resolve, 200));
          return JSON.stringify({{text: document.querySelector('#chat-history').textContent,
            overflow: document.documentElement.scrollWidth > window.innerWidth}});
        }})()""")
        assert expected_text in rendered["text"]
        assert rendered["overflow"] is False
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []
