"""Execute refresh recovery UI with synthetic session responses only."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

def _function_source(source, name):
    marker = f"function {name}("
    start = source.index(marker)
    if source[start - 6:start] == "async ":
        start -= 6
    opening = source.index("{", start)
    depth = 0
    for index in range(opening, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError(name)


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_session_switch_during_research_read_does_not_render_old_answers():
    source = (Path(__file__).parents[2] / "webapp/static/app.js").read_text()
    script = _function_source(source, "openChatSession") + """
let chatSessionId = null, chatSessionLoadSequence = 0;
const chatStreams = {}, rendered = [];
const $ = () => null;
const renderChatSessionList = () => {};
const clearChatHistory = () => {};
const updateChatSendBtn = () => {};
const scrollChatToBottom = () => {};
const appendAssistantRun = (target, message) => rendered.push(message.content);
const appendChatMsg = (target, role, content) => rendered.push(content);
let releaseResearch, researchStarted;
const started = new Promise(resolve => { researchStarted = resolve; });
const fetch = async url => {
  if (url.includes('/research/')) {
    researchStarted();
    return new Promise(resolve => { releaseResearch = () => resolve({ok: true,
      json: async () => ({run: {}})}); });
  }
  return {ok: true, json: async () => ({messages: url.endsWith('/old') ? [
    {role: 'assistant', content: 'old research answer', run: {research_run_id: 'synthetic-run'}},
    {role: 'user', content: 'old followup'},
  ] : [{role: 'user', content: 'new session question'}]})};
};
(async () => {
  const oldLoad = openChatSession('old');
  await started;
  await openChatSession('new');
  releaseResearch();
  await oldLoad;
  console.log(JSON.stringify({chatSessionId, rendered}));
})().catch(err => { console.error(err); process.exit(1); });
"""
    result = subprocess.run([shutil.which("node"), "-e", script], check=True,
                            capture_output=True, text=True)
    assert json.loads(result.stdout) == {
        "chatSessionId": "new", "rendered": ["new session question"],
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
@pytest.mark.parametrize("pending_read", ["session", "research"])
def test_same_session_reload_discards_older_pending_history(pending_read):
    source = (Path(__file__).parents[2] / "webapp/static/app.js").read_text()
    script = _function_source(source, "openChatSession") + """
let chatSessionId = null, chatSessionLoadSequence = 0;
const chatStreams = {}, rendered = [];
const $ = () => null;
const renderChatSessionList = () => {}, updateChatSendBtn = () => {};
const clearChatHistory = () => { rendered.length = 0; };
const scrollChatToBottom = () => {};
const appendAssistantRun = (target, message) => rendered.push(message.content);
const appendChatMsg = (target, role, content) => rendered.push(content);
let release, signalStarted, sessionReads = 0;
const started = new Promise(resolve => { signalStarted = resolve; });
const pause = () => { signalStarted(); return new Promise(resolve => { release = resolve; }); };
const fetch = async url => {
  if (url.includes('/research/')) {
    await pause();
    return {ok: true, json: async () => ({run: {}})};
  }
  const firstRead = sessionReads++ === 0;
  return {ok: true, json: async () => {
    if (firstRead && PENDING_READ === 'session') await pause();
    return {messages: [{role: 'assistant', content: firstRead ? 'stale answer' : 'persisted answer',
      run: firstRead && PENDING_READ === 'research' ? {research_run_id: 'synthetic-run'} : {}}]};
  }};
};
(async () => {
  const oldLoad = openChatSession('synthetic-session');
  await started;
  // Recovery completion reloads the same session while its older read is pending.
  await openChatSession('synthetic-session');
  release();
  await oldLoad;
  console.log(JSON.stringify(rendered));
})().catch(err => { console.error(err); process.exit(1); });
"""
    script = "const PENDING_READ = " + json.dumps(pending_read) + ";\n" + script
    result = subprocess.run([shutil.which("node"), "-e", script], check=True,
                            capture_output=True, text=True)
    assert json.loads(result.stdout) == ["persisted answer"]


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
@pytest.mark.parametrize("disconnect", ["eof", "error", "stop"])
def test_admitted_stream_disconnect_retains_read_only_recovery(disconnect):
    source = (Path(__file__).parents[2] / "webapp/static/app.js").read_text()
    script = _function_source(source, "submitQuestion") + """
const chatStreams = {}, recovered = [];
let chatSessionId = 'synthetic-session';
const STATE = {}, chatDrafts = [];
const $ = () => null;
const appendChatMsg = () => {}, renderDraftBar = () => {};
const appendThinkingBubble = () => null;
const currentScopeMode = () => 'auto';
const isCurrentChatStream = () => true;
const appendAssistantRun = () => {}, scrollChatToBottom = () => {};
const loadChatSessions = () => {}, updateChatSendBtn = () => {};
const recoverActiveChatRun = (sid, runs) => recovered.push({sid, runs});
const parseSseFrame = frame => JSON.parse(frame);
let reads = 0;
const fetch = async () => ({ok: true, body: {getReader: () => ({read: async () => {
  if (!reads++) return {value: new TextEncoder().encode(JSON.stringify({
    event: 'run_started', data: {run_id: 'original-run'}
  }) + '\\n\\n'), done: false};
  if (DISCONNECT === 'error') throw new Error('synthetic transport failure');
  if (DISCONNECT === 'stop') chatStreams['synthetic-session'].stopped = true;
  return {done: true};
}})}});
(async () => {
  await submitQuestion('synthetic question', 'synthetic-session');
  console.log(JSON.stringify(recovered));
})().catch(err => { console.error(err); process.exit(1); });
"""
    script = "const DISCONNECT = " + json.dumps(disconnect) + ";\n" + script
    result = subprocess.run([shutil.which("node"), "-e", script], check=True,
                            capture_output=True, text=True)
    assert json.loads(result.stdout) == ([] if disconnect == "stop" else [{
        "sid": "synthetic-session", "runs": [{"run_id": "original-run"}],
    }])


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_recovery_renders_completed_snapshot_without_another_history_request():
    source = (Path(__file__).parents[2] / "webapp/static/app.js").read_text()
    script = (_function_source(source, "recoverActiveChatRun") + "\n"
              + _function_source(source, "openChatSession") + """
const chatStreams = {}, rendered = [], requests = [];
let chatSessionId = 'synthetic-session', chatSessionLoadSequence = 0;
const $ = () => null;
const updateChatSendBtn = () => {}, renderChatSessionList = () => {};
const clearChatHistory = () => { rendered.length = 0; };
const scrollChatToBottom = () => {};
const appendAssistantRun = (target, message) => rendered.push(message.content);
const appendChatMsg = () => {};
const setTimeout = fn => fn();
const fetch = async url => {
  requests.push(url);
  if (requests.length > 1) throw new Error('synthetic transient read failure');
  return {ok: true, json: async () => ({active_runs: [], messages: [
    {role: 'assistant', content: 'persisted answer', run: {}}
  ]})};
};
(async () => {
  await recoverActiveChatRun('synthetic-session', [{run_id: 'original-run'}]);
  console.log(JSON.stringify({rendered, requests, remaining: Object.keys(chatStreams)}));
})().catch(err => { console.error(err); process.exit(1); });
""")
    result = subprocess.run([shutil.which("node"), "-e", script], check=True,
                            capture_output=True, text=True)
    assert json.loads(result.stdout) == {
        "rendered": ["persisted answer"],
        "requests": ["/api/chat/sessions/synthetic-session"], "remaining": [],
    }


@pytest.mark.skipif(shutil.which("node") is None, reason="requires Node.js")
def test_recovery_polls_original_session_then_loads_persisted_answer():
    source = (Path(__file__).parents[2] / "webapp/static/app.js").read_text()
    assert "recoverActiveChatRun(sid, data.active_runs)" in _function_source(source, "openChatSession")
    script = _function_source(source, "recoverActiveChatRun") + """
const chatStreams = {};
let chatSessionId = 'synthetic-session';
const requests = [], opened = [];
const updateChatSendBtn = () => {};
const setTimeout = (fn) => { fn(); };
const fetch = async (url, options) => {
  if (options && options.method) throw new Error('recovery must not replay or cancel');
  requests.push(url);
  return {ok: true, json: async () => ({active_runs: requests.length === 1 ? [{run_id: 'original-run'}] : [], messages: [
    {role: 'assistant', content: 'persisted answer'}]})};
};
const openChatSession = async (sid) => { opened.push(sid); };
(async () => {
  const promise = recoverActiveChatRun('synthetic-session', [{run_id: 'original-run'}]);
  const runId = chatStreams['synthetic-session'].runId;
  await recoverActiveChatRun('synthetic-session', [{run_id: 'original-run'}]);
  await promise;
  console.log(JSON.stringify({runId, requests, opened, remaining: Object.keys(chatStreams)}));
})().catch(err => { console.error(err); process.exit(1); });
"""
    result = subprocess.run([shutil.which("node"), "-e", script], check=True,
                            capture_output=True, text=True)
    assert json.loads(result.stdout) == {
        "runId": "original-run", "requests": ["/api/chat/sessions/synthetic-session"] * 2,
        "opened": ["synthetic-session"], "remaining": [],
    }
