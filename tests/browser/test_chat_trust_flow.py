"""智能问答可信范围与证据闭环的真实应用浏览器回归测试。

验证 M1 的可信回答底座在真实浏览器中按契约渲染：

- company_only Scope 首部 + 第 40 页 PDF 证据 + 网页来源在历史重开后完整保留；
- company_industry 范围标注「本地可检索同业样本」，绝不承诺「全行业排名」；
- stopped 运行显示「已停止」，绝不显示「已完成」误导文案；
- 390x844 移动视口下页面无横向溢出。

会话由可控 fake ``rag_qa.answer_stream`` 通过真实 ``/api/chat/stream`` SSE 端点生成，
因此本测试不消耗模型配额、不访问真实网络；仅当 ``agent-browser`` CLI 不可执行时跳过。
"""

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).resolve().parent / "visual_test_app.py"
# 关闭服务时的宽限：后台任务仍需收尾，慢关闭不算失败。
TEARDOWN_GRACE_SECONDS = 20
TEARDOWN_KILL_SECONDS = 10
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from webapp.browser_preflight import find_usable_agent_browser  # noqa: E402

_AGENT_BROWSER_CANDIDATES = (
    os.environ.get("AGENT_BROWSER"),
    shutil.which("agent-browser"),
    str(Path.home() / ".pi/agent/npm/node_modules/.bin/agent-browser"),
)
AGENT_BROWSER = find_usable_agent_browser(_AGENT_BROWSER_CANDIDATES)
pytestmark = pytest.mark.skipif(
    AGENT_BROWSER is None,
    reason="agent-browser CLI 不可用，无法执行真实应用浏览器回归",
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def _wait_for_health(url: str, process: subprocess.Popen[str]) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if process.poll() is not None:
            pytest.fail("真实应用服务在浏览器验收前退出")
        try:
            with urllib.request.urlopen(f"{url}/api/health", timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    pytest.fail("真实应用服务在 15 秒内未就绪")


@pytest.fixture
def actual_app_url():
    """每项浏览器测试都访问实际 FastAPI 应用，而非 file:// 或 mock 页面。"""
    port = _free_port()
    process = subprocess.Popen(
        [sys.executable, str(LAUNCHER), str(port)],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_health(url, process)
        yield url
    finally:
        process.terminate()
        try:
            process.communicate(timeout=TEARDOWN_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            # 后台任务拖延关闭时强制结束；只有 SIGKILL 后仍存活才算失败。
            process.kill()
            try:
                process.communicate(timeout=TEARDOWN_KILL_SECONDS)
            except subprocess.TimeoutExpired:
                pytest.fail("真实应用服务在 SIGKILL 后仍未退出")


@pytest.fixture
def browser_session(actual_app_url):
    session = f"chat-trust-{uuid.uuid4().hex}"
    _run_browser(session, "open", actual_app_url + "/#/chat")
    try:
        yield session
    finally:
        _run_browser(session, "close", allow_failure=True)


def _run_browser(session: str, command: str, *args: str, allow_failure: bool = False) -> dict:
    result = subprocess.run(
        [AGENT_BROWSER, "--session", session, "--json", command, *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode and not allow_failure:
        pytest.fail(f"agent-browser {command} 失败：{result.stderr or result.stdout}")
    if not result.stdout.strip():
        return {}
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        if allow_failure:
            return {}
        pytest.fail(f"agent-browser {command} 返回非 JSON：{result.stdout}")
    if not payload.get("success", False) and not allow_failure:
        pytest.fail(f"agent-browser {command} 失败：{payload.get('error')}")
    return payload


def _eval(session: str, script: str):
    encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
    payload = _run_browser(session, "eval", "--base64", encoded)
    result = payload["data"]["result"]
    return json.loads(result)


def _data(session: str, command: str, *args: str) -> dict:
    return (_run_browser(session, command, *args).get("data") or {})


def _start_observing(session: str) -> None:
    """清空缓冲，只观察本用例产生的 console/错误/网络事件。"""
    _run_browser(session, "console", "--clear")
    _run_browser(session, "errors", "--clear")
    _run_browser(session, "network", "requests", "--clear")


def _console_errors(session: str) -> list:
    messages = _data(session, "console").get("messages") or []
    return [message.get("text") for message in messages if message.get("type") == "error"]


def _page_errors(session: str) -> list:
    return _data(session, "errors").get("errors") or []


def _failed_requests(session: str, origin: str) -> list:
    requests = _data(session, "network", "requests").get("requests") or []
    failed = []
    for request in requests:
        url = request.get("url") or ""
        status = request.get("status")
        if not url.startswith(origin) or not isinstance(status, int):
            continue
        if url.endswith("/favicon.ico"):
            continue  # 应用未提供 favicon，与可信问答回归无关
        if not 200 <= status < 400:
            failed.append({"url": url, "status": status})
    return failed


def _parse_sse_frame(frame: str):
    """把单帧 SSE 文本解析为 (event, data)；非 data 帧返回 None。"""
    event = None
    data_lines = []
    for line in frame.splitlines():
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].strip())
    if not data_lines:
        return None
    try:
        data = json.loads("".join(data_lines))
    except json.JSONDecodeError:
        return None
    return {"event": event, "data": data}


def _chat_stream(url: str, body: dict):
    """POST /api/chat/stream 并读取完整 SSE；返回 (session_id, events)。"""
    req = urllib.request.Request(
        f"{url}/api/chat/stream",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    events = []
    session_id = None
    with urllib.request.urlopen(req, timeout=30) as response:
        buffer = ""
        while True:
            chunk = response.read(1024)
            if not chunk:
                break
            buffer += chunk.decode("utf-8", errors="replace")
            while "\n\n" in buffer:
                frame, buffer = buffer.split("\n\n", 1)
                parsed = _parse_sse_frame(frame)
                if not parsed:
                    continue
                events.append(parsed)
                if parsed["event"] == "session":
                    session_id = parsed["data"].get("session_id")
    return session_id, events


def _session_detail(url: str, session_id: str) -> dict:
    with urllib.request.urlopen(f"{url}/api/chat/sessions/{session_id}", timeout=10) as response:
        return json.loads(response.read().decode("utf-8"))


def _create_completed_chat(url: str, question: str) -> tuple[str, dict]:
    """通过真实 SSE 生成一条 company_only + PDF(40 页)/网页证据的 completed 运行。"""
    body = {
        "question": question,
        "scope_mode": "company_only",
        "use_mcp": False,
        "focus_report": {"code": "601288", "period": "2026-06-30"},
    }
    session_id, events = _chat_stream(url, body)
    assert session_id, "SSE 未返回 session 事件"
    done = next((event for event in events if event["event"] == "done"), None)
    assert done, "SSE 未返回 done 事件"
    return session_id, done["data"]["run"]


def _create_stopped_chat(url: str, question: str) -> tuple[str, dict]:
    """通过真实 SSE 生成一条 stopped 运行（fake RAG 产出部分内容后停止，无 done）。"""
    body = {
        "question": question,
        "scope_mode": "company_only",
        "use_mcp": False,
        "focus_report": {"code": "601288", "period": "2026-06-30"},
    }
    session_id, events = _chat_stream(url, body)
    assert session_id, "SSE 未返回 session 事件"
    assert not any(event["event"] == "done" for event in events), "停止运行不应出现 done 事件"
    run = _session_detail(url, session_id)["messages"][1]["run"]
    assert run["status"] == "stopped"
    return session_id, run


def _reopen_session_script(session_id: str) -> str:
    """重开会话并返回范围/证据/状态的真实 DOM 摘要。"""
    return f"""
(async () => {{
  const deadline = Date.now() + 10000;
  await openChatSession({json.dumps(session_id)});
  while (!document.querySelector('#chat-history .chat-run') && Date.now() < deadline) {{
    await new Promise(r => setTimeout(r, 100));
  }}
  const scopeLine = document.querySelector('#chat-history .chat-scope-line');
  const scopeNote = document.querySelector('#chat-history .chat-scope-note');
  const pdfPage = document.querySelector('#chat-history .chat-pdf-page');
  const webLink = document.querySelector('#chat-history .chat-web-link');
  const statusLabel = document.querySelector('#chat-history .chat-run-status-label');
  const artifacts = document.querySelector('#chat-history .chat-artifacts');
  return JSON.stringify({{
    routeVisible: !document.querySelector('#page-chat').classList.contains('hidden'),
    scopeText: scopeLine ? scopeLine.textContent : '',
    scopeNote: scopeNote ? scopeNote.textContent : '',
    pdfHref: pdfPage ? pdfPage.getAttribute('href') : '',
    pdfUrlAttr: pdfPage ? pdfPage.getAttribute('data-chat-pdf-url') : '',
    pdfTarget: pdfPage ? pdfPage.getAttribute('target') : '',
    pdfPageAttr: pdfPage ? pdfPage.getAttribute('data-chat-pdf-page') : '',
    pdfText: pdfPage ? pdfPage.textContent : '',
    webHref: webLink ? webLink.getAttribute('href') : '',
    webText: webLink ? webLink.textContent : '',
    statusText: statusLabel ? statusLabel.textContent : '',
    hasArtifacts: !!artifacts,
    artifactsOpen: artifacts ? artifacts.open : null,
    artifactsSummary: artifacts ? artifacts.querySelector('summary').textContent : '',
    runCount: document.querySelectorAll('#chat-history .chat-run').length
  }});
}})()
"""


def _overflow_script(session_id: str) -> str:
    """在各视口下重开会话、插入行情表格并检查滚动边界。"""
    return f"""
(async () => {{
  const deadline = Date.now() + 10000;
  await openChatSession({json.dumps(session_id)});
  const dates = [['2026-09-29', 28.38], ['2026-09-30', 28.54], ['2026-10-08', 28.90],
    ['2026-10-09', 28.99], ['2026-10-12', 29.38]];
  const facts = dates.map(([period, value]) => ({{metric:'price', value, unit:'元/股', period,
    period_kind:'daily', company_code:'600900', source_type:'tool', source_category:'market',
    verification:'reference', as_of:'2026-10-12', evidence_ids:['source-1:600900:' + period]}}));
  window.appendAssistantRun('#chat-history', {{content:'近5个交易日行情示例。', run:{{
    id:'layout-market-fixture', status:'completed', intent_decision:{{intent:'realtime_market'}},
    execution_plan:{{source_mode:'external_market', market_window:{{label:'近5交易日'}}}},
    scope:{{companies:[{{code:'600900', name:'长江电力'}}]}}, facts,
    tool_artifacts:[{{provider:'tencent', tool_name:'kline', source_id:'source-1', status:'success', as_of:'2026-10-12'}}]
  }}}});
  while (!document.querySelector('#chat-history .chat-inline-market') && Date.now() < deadline) {{
    await new Promise(r => setTimeout(r, 100));
  }}
  while (!document.querySelector('#chat-history .chat-run') && Date.now() < deadline) {{
    await new Promise(r => setTimeout(r, 100));
  }}
  const bounds = selector => {{
    const element = document.querySelector(selector);
    return element ? element.getBoundingClientRect().bottom : null;
  }};
  return JSON.stringify({{
    scrollWidth: document.documentElement.scrollWidth,
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    overflow: document.documentElement.scrollWidth > window.innerWidth,
    hasRun: !!document.querySelector('#chat-history .chat-run'),
    chatHistoryBottom: bounds('#chat-history'),
    chatPageBottom: bounds('#page-chat'),
    inputBottom: bounds('.chat-input-row')
  }});
}})()
"""


def _search_query_source_script(session_id: str) -> str:
    return f"""
(async () => {{
  await openChatSession({json.dumps(session_id)});
  window.appendAssistantRun('#chat-history', {{content:'搜索来源详情测试。', run:{{
    status:'completed', execution_plan:{{source_mode:'general_web'}}, tool_artifacts:[
      {{provider:'web', tool_name:'web_search', status:'success', arguments_summary:JSON.stringify({{query:'长江电力 <img src=x>'}})}},
      {{provider:'web', tool_name:'web_search', status:'success', arguments_summary:JSON.stringify({{query:'A股 最新公告'}})}}
    ]
  }}}});
  const details = document.querySelector('#chat-history .chat-artifacts');
  const collapsedByDefault = details && !details.open;
  if (details) details.open = true;
  const queries = [...document.querySelectorAll('#chat-history .chat-source-meta')]
    .filter(element => element.textContent.startsWith('搜索词：'));
  return JSON.stringify({{
    collapsedByDefault, labels:queries.map(element => element.textContent),
    injectedImages:document.querySelectorAll('#chat-history .chat-source-meta img').length
  }});
}})()
"""


def _individual_stock_chart_script(session_id: str, run: dict) -> str:
    return f"""
(async () => {{
  await openChatSession({json.dumps(session_id)});
  let fetchCount = 0;
  const originalFetch = window.fetch;
  window.fetch = function (...args) {{ fetchCount += 1; return originalFetch.apply(this, args); }};
  window.appendAssistantRun('#chat-history', {{content:'个股行情浏览器测试。', run:{json.dumps(run, ensure_ascii=False)}}});
  window.fetch = originalFetch;
  const deadline = Date.now() + 5000;
  let canvas = document.querySelector('#chat-history .chat-market-chart canvas');
  let chart = null;
  while (canvas && Date.now() < deadline) {{
    chart = window.Chart && typeof window.Chart.getChart === 'function' ? window.Chart.getChart(canvas) : null;
    if (!chart && window.Chart && window.Chart.instances) {{
      chart = Object.values(window.Chart.instances).find(instance => instance.canvas === canvas) || null;
    }}
    if (chart) break;
    await new Promise(resolve => setTimeout(resolve, 50));
  }}
  const figure = document.querySelector('#chat-history .chat-market-chart');
  const tooltip = chart && chart.options.plugins.tooltip.callbacks.label({{
    dataset:chart.data.datasets[0], dataIndex:chart.data.datasets[0].data.length - 1,
    parsed:{{y:chart.data.datasets[0].data[chart.data.datasets[0].data.length - 1]}}
  }});
  return JSON.stringify({{
    rendered:!!chart, mode:chart && chart.data.datasets[0].data,
    yTitle:chart && chart.options.scales.y.title.text,
    tooltip, title:figure && figure.querySelector('h4').textContent,
    table:!!document.querySelector('#chat-history .chat-inline-market-object table'),
    queryCount:fetchCount, overflow:document.documentElement.scrollWidth > window.innerWidth
  }});
}})()
"""


def _multi_index_chart_script(session_id: str, run: dict) -> str:
    return f"""
(async () => {{
  await openChatSession({json.dumps(session_id)});
  const fixtureRun = {json.dumps(run, ensure_ascii=False)};
  let fetchCount = 0;
  const originalFetch = window.fetch;
  window.fetch = function (...args) {{ fetchCount += 1; return originalFetch.apply(this, args); }};
  window.appendAssistantRun('#chat-history', {{content:'多指数行情图表浏览器测试。', run:fixtureRun}});
  window.fetch = originalFetch;
  const deadline = Date.now() + 5000;
  let canvas = document.querySelector('#chat-history .chat-market-chart canvas');
  let chart = null;
  while (canvas && Date.now() < deadline) {{
    chart = window.Chart && typeof window.Chart.getChart === 'function' ? window.Chart.getChart(canvas) : null;
    if (!chart && window.Chart && window.Chart.instances) {{
      chart = Object.values(window.Chart.instances).find(instance => instance.canvas === canvas) || null;
    }}
    if (chart) break;
    await new Promise(resolve => setTimeout(resolve, 50));
  }}
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  const figure = document.querySelector('#chat-history .chat-market-chart');
  const fallback = figure && figure.querySelector('.chat-market-chart-fallback');
  const pointTablePresent = !!document.querySelector('#chat-history .chat-inline-market-object table');
  const bounds = selector => {{ const element = document.querySelector(selector); return element ? element.getBoundingClientRect().bottom : null; }};
  const chartLayout = {{
    scrollWidth:document.documentElement.scrollWidth, innerWidth:window.innerWidth,
    innerHeight:window.innerHeight, chatHistoryBottom:bounds('#chat-history'),
    chatPageBottom:bounds('#page-chat'), inputBottom:bounds('.chat-input-row')
  }};
  const oldCanvas = canvas;
  const otherSession = [...document.querySelectorAll('.chat-session-item')]
    .find(item => item.dataset.sid !== {json.dumps(session_id)});
  let switchCleared = false;
  if (otherSession) {{
    await openChatSession(otherSession.dataset.sid);
    const staleChart = window.Chart && typeof window.Chart.getChart === 'function'
      ? window.Chart.getChart(oldCanvas) : null;
    switchCleared = !staleChart && document.querySelectorAll('#chat-history .chat-market-chart').length === 0;
  }}
  return JSON.stringify({{
    chartRendered:!!chart, datasetCount:chart ? chart.data.datasets.length : 0,
    baselineValues:chart ? chart.data.datasets.map(dataset => dataset.data[0]) : [],
    labels:chart ? chart.data.labels : [],
    legendCount:figure ? figure.querySelectorAll('.chat-market-chart-legend li').length : 0,
    pointTablePresent, fallbackHidden:fallback ? fallback.hidden : null, fetchCount, switchCleared,
    scrollWidth:chartLayout.scrollWidth, innerWidth:chartLayout.innerWidth,
    innerHeight:chartLayout.innerHeight, chatHistoryBottom:chartLayout.chatHistoryBottom,
    chatPageBottom:chartLayout.chatPageBottom, inputBottom:chartLayout.inputBottom
  }});
}})()
"""


def test_chat_history_reopens_with_scope_and_pdf_page_link(browser_session, actual_app_url):
    """company_only Scope 与第 40 页 PDF/网页证据在历史重开后完整保留且 URL 安全。"""
    session_id, run = _create_completed_chat(actual_app_url, question="农业银行经营现金流如何？")

    assert run["status"] == "completed"
    assert run["scope"]["mode"] == "company_only"
    assert run["scope"]["companies"][0]["code"] == "601288"
    pdf = next(artifact for artifact in run["artifacts"] if artifact["source"] == "pdf")
    assert pdf["page"] == 40
    assert pdf["pdf_url"].startswith("/api/history-pdf/")
    assert "#page=40" in pdf["pdf_url"]
    web = next(artifact for artifact in run["artifacts"] if artifact["source"] == "web")
    assert web["url"].startswith("https://")

    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _reopen_session_script(session_id))

    assert rendered["routeVisible"] is True, "必须路由到真实智能问答页"
    assert "仅分析这家公司" in rendered["scopeText"]
    assert "601288" in rendered["scopeText"]
    assert "2026 半年报" in rendered["scopeText"]
    assert rendered["pdfPageAttr"] == "40"
    assert rendered["pdfHref"] == "#/history"
    assert "#page=40" in rendered["pdfUrlAttr"]
    assert rendered["pdfUrlAttr"].startswith("/api/history-pdf/")
    assert rendered["pdfTarget"] is None
    assert rendered["pdfText"] == "PDF · 第 40 页"
    assert rendered["webHref"] == web["url"]
    assert "农业银行 2026 年半年度报告" in rendered["webText"]
    assert rendered["hasArtifacts"] is True
    assert rendered["artifactsOpen"] is False
    assert rendered["artifactsSummary"] == "证据与来源（2）"
    assert rendered["statusText"] == "✅ 已完成"
    assert rendered["runCount"] == 1
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []
    assert _failed_requests(browser_session, actual_app_url) == []


def test_chat_pdf_link_opens_history_iframe_at_the_cited_page(browser_session, actual_app_url):
    """聊天中的同源 PDF 引用应进入历史页内嵌 viewer，并定位到引用页。"""
    rendered = _eval(browser_session, """(async () => {
      const link = document.createElement('a');
      link.className = 'chat-pdf-page';
      link.href = '#/history';
      link.dataset.chatPdfUrl = '/api/history-pdf/'
        + encodeURIComponent('农业银行_601288_半年报_2026.pdf') + '?jump=1#page=40';
      link.dataset.chatPdfPage = '40';
      link.textContent = 'PDF · 第 40 页';
      document.querySelector('#chat-history').appendChild(link);
      link.click();
      const deadline = Date.now() + 10000;
      while (Date.now() < deadline) {
        const frame = document.querySelector('#history-pdf-frame');
        if (window.location.hash === '#/history' && frame && frame.src.includes('#page=40')) break;
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      const frame = document.querySelector('#history-pdf-frame');
      return JSON.stringify({
        hash: window.location.hash,
        historyVisible: !document.querySelector('#page-history').classList.contains('hidden'),
        pdfPaneVisible: !document.querySelector('#history-pdf-pane').classList.contains('hidden'),
        frameSrc: frame ? frame.getAttribute('src') : ''
      });
    })()""")
    assert rendered['hash'] == '#/history'
    assert rendered['historyVisible'] is True
    assert rendered['pdfPaneVisible'] is True
    assert '#page=40' in rendered['frameSrc']
    assert '/api/history-pdf/' in rendered['frameSrc']
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []
    assert _failed_requests(browser_session, actual_app_url) == []


def test_legacy_numeric_fallback_is_not_rendered_again(browser_session):
    rendered = _eval(browser_session, """(() => {
      const box = document.querySelector('#chat-history');
      box.innerHTML = '';
      appendAssistantRun('#chat-history', {
        content: '没有找到可核实的公开披露，暂时无法确认这个数值。',
        run: {status:'partial', tool_policy:{intent:'report_fact'}, verification_report:{status:'blocked', issues:[
          {code:'unsupported_numeric_claim', severity:'blocked'}
        ]}}
      });
      return JSON.stringify({
        text: box.textContent,
        assistantBubbles: box.querySelectorAll('.chat-msg.assistant').length,
        policyBlocks: box.querySelectorAll('.chat-policy').length,
        verification: box.querySelector('.chat-verification')
          ? box.querySelector('.chat-verification').textContent : ''
      });
    })()""")
    assert '没有找到可核实的公开披露' not in rendered['text']
    assert rendered['assistantBubbles'] == 0
    assert rendered['policyBlocks'] == 0
    assert '本次分析依据' not in rendered['text']
    assert '回答未通过核验，请查看来源和范围。' in rendered['verification']


def test_missing_chat_pdf_link_stays_inside_history_page(browser_session, actual_app_url):
    rendered = _eval(browser_session, """(async () => {
      const link = document.createElement('a');
      link.className = 'chat-pdf-page';
      link.href = '#/history';
      link.dataset.chatPdfUrl = '/api/history-pdf/missing.pdf?jump=1#page=9';
      link.dataset.chatPdfPage = '9';
      document.querySelector('#chat-history').appendChild(link);
      link.click();
      await new Promise(resolve => setTimeout(resolve, 200));
      return JSON.stringify({
        hash: window.location.hash,
        message: document.querySelector('#history-detail').textContent,
        frameSrc: document.querySelector('#history-pdf-frame').getAttribute('src')
      });
    })()""")
    assert rendered['hash'] == '#/history'
    assert '已不在本地历史记录中' in rendered['message']
    assert rendered['frameSrc'] == 'about:blank'
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


def test_chat_industry_scope_labels_local_indexed_sample(browser_session, actual_app_url):
    """行业扩展须说明样本来自本地收录报告，绝不暗示全行业排名。"""
    body = {
        "question": "农业银行与同业现金流对比如何？",
        "scope_mode": "company_industry",
        "use_mcp": False,
        "focus_report": {"code": "601288", "period": "2026-06-30"},
    }
    session_id, events = _chat_stream(actual_app_url, body)
    assert session_id, "SSE 未返回 session 事件"
    done = next((event for event in events if event["event"] == "done"), None)
    assert done, "SSE 未返回 done 事件"
    assert done["data"]["run"]["scope"]["mode"] == "company_industry"
    assert done["data"]["run"]["scope"]["industry"]["sample_kind"] == "local_indexed"

    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _reopen_session_script(session_id))

    assert rendered["routeVisible"] is True
    assert "仅包含本地已收录的同业报告" in rendered["scopeNote"]
    assert "银行业" in rendered["scopeText"] and "数据源分类" not in rendered["scopeText"]
    assert "全行业排名" not in rendered["scopeText"]
    assert "全行业排名" not in rendered["scopeNote"]
    body_text = _eval(browser_session, "JSON.stringify(document.body.textContent)")
    assert "全行业排名" not in body_text
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


def test_stopped_run_is_not_rendered_as_completed(browser_session, actual_app_url):
    """stopped 运行显示「已停止」，绝不显示「已完成」误导文案。"""
    session_id, run = _create_stopped_chat(actual_app_url, question="请分析农业银行现金流并停止")
    assert run["status"] == "stopped"

    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _reopen_session_script(session_id))

    assert rendered["statusText"] == "⏹ 已停止"
    body_text = _eval(browser_session, "JSON.stringify(document.querySelector('#chat-history').textContent)")
    assert "已停止" in body_text
    assert "已完成" not in body_text
    assert "重试回答" in body_text
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


@pytest.mark.parametrize("viewport", [(1280, 900), (768, 1000), (390, 844)])
def test_chat_layout_has_no_horizontal_overflow_across_viewports(browser_session, actual_app_url, viewport):
    """桌面/平板/移动（390x844）视口下智能问答页均无横向溢出且无 console/error。"""
    session_id, _ = _create_completed_chat(actual_app_url, question="农业银行经营现金流如何？")

    _run_browser(browser_session, "set", "viewport", str(viewport[0]), str(viewport[1]))
    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _overflow_script(session_id))

    assert rendered["hasRun"] is True, "必须先渲染出可信回答块，量测才有意义"
    assert rendered["scrollWidth"] <= rendered["innerWidth"], (
        f"{viewport} 视口横向溢出：scrollWidth={rendered['scrollWidth']} > innerWidth={rendered['innerWidth']}"
    )
    assert rendered["overflow"] is False
    if viewport[0] <= 640:
        assert rendered["chatHistoryBottom"] <= rendered["chatPageBottom"] + 1
        assert rendered["inputBottom"] <= rendered["innerHeight"] + 1
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


def test_web_search_source_details_show_each_escaped_actual_query(browser_session, actual_app_url):
    session_id, _ = _create_completed_chat(actual_app_url, question="农业银行经营现金流如何？")
    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _search_query_source_script(session_id))

    assert rendered["collapsedByDefault"] is True
    assert rendered["labels"] == ["搜索词：长江电力 <img src=x>", "搜索词：A股 最新公告"]
    assert rendered["injectedImages"] == 0
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


@pytest.mark.parametrize("viewport", [(1280, 900), (390, 844)])
def test_individual_stock_chart_uses_price_axis_and_keeps_facts_table(browser_session, actual_app_url, viewport):
    session_id, _ = _create_completed_chat(actual_app_url, question="农业银行经营现金流如何？")
    run = {
        "status": "completed", "intent_decision": {"intent": "realtime_market"},
        "execution_plan": {"source_mode": "external_market", "market_window": {"label": "近3日"}},
        "scope": {"companies": [{"code": "600900", "name": "长江电力"}]},
        "facts": [
            {"metric": "price", "value": value, "unit": "元/股", "period": day,
             "period_kind": "daily", "entity_scope": "security", "company_code": "600900",
             "source_type": "tool", "source_category": "market", "verification": "reference"}
            for day, value in [("2026-10-08", 29.1), ("2026-10-09", 29.25), ("2026-10-12", 29.4)]
        ],
    }
    _run_browser(browser_session, "set", "viewport", str(viewport[0]), str(viewport[1]))
    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, _individual_stock_chart_script(session_id, run))

    assert rendered["rendered"] is True
    assert rendered["mode"] == [29.1, 29.25, 29.4]
    assert "元/股" in rendered["yTitle"]
    assert "29.4" in rendered["tooltip"] and "+1.03%" in rendered["tooltip"]
    assert rendered["title"] == "个股收盘价走势"
    assert rendered["table"] is True
    assert rendered["queryCount"] == 0
    assert rendered["overflow"] is False
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []


@pytest.mark.parametrize("viewport", [(1280, 900), (768, 1000), (390, 844)])
def test_multi_index_chart_renders_in_actual_app_without_fetch_or_overflow(browser_session, actual_app_url, viewport):
    """多指数图表只消费当前 run facts，保留表格并适配桌面/平板/移动布局。"""
    session_id, _ = _create_completed_chat(actual_app_url, question="农业银行经营现金流如何？")
    run = {
        "status": "completed",
        "intent_decision": {"intent": "market_recap"},
        "execution_plan": {"source_mode": "market_recap", "market_window": {"label": "近5个交易日"}},
        "facts": [
            {
                "metric": "index_close", "value": close, "unit": "点", "period": day,
                "period_kind": "daily", "entity_scope": "index", "company_code": code,
                "source_type": "tool", "source_category": "market", "verification": "reference",
            }
            for code, values in {
                "sh000001": [3000, 3030, 3015], "sz399001": [10000, 10100, 10050],
                "sz399006": [2000, 2050, 2030], "sh000688": [1000, 1020, 1010],
            }.items()
            for day, close in zip(["2026-09-29", "2026-09-30", "2026-10-12"], values)
        ],
    }
    script = _multi_index_chart_script(session_id, run)
    _run_browser(browser_session, "set", "viewport", str(viewport[0]), str(viewport[1]))
    _run_browser(browser_session, "open", f"{actual_app_url}/#/chat")
    _start_observing(browser_session)
    rendered = _eval(browser_session, script)

    assert rendered["chartRendered"] is True
    assert rendered["datasetCount"] == 4
    assert rendered["baselineValues"] == [0, 0, 0, 0]
    assert rendered["labels"] == ["2026-09-29", "2026-09-30", "2026-10-12"]
    assert rendered["legendCount"] == 4
    assert rendered["pointTablePresent"] is True
    assert rendered["fallbackHidden"] is True
    assert rendered["fetchCount"] == 0, "图表不得发起新数据请求"
    assert rendered["switchCleared"] is True, "切换会话后不得残留旧图表实例"
    assert rendered["scrollWidth"] <= rendered["innerWidth"]
    if viewport[0] <= 640:
        assert rendered["chatHistoryBottom"] <= rendered["chatPageBottom"] + 1
        assert rendered["inputBottom"] <= rendered["innerHeight"] + 1
    assert _console_errors(browser_session) == []
    assert _page_errors(browser_session) == []
