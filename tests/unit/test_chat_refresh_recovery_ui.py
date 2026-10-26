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
let chatSessionId = null;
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
