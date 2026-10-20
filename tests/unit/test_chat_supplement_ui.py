"""Contracts for the report-supplement consent card and resume stream."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest


APP_JS = Path(__file__).parents[2] / "webapp/static/app.js"
STYLE_CSS = Path(__file__).parents[2] / "webapp/static/style.css"
CHAT_RENDERING_JS = Path(__file__).parents[2] / "webapp/static/chat_rendering.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="前端渲染回归测试需要 Node.js")


def _run_node(source: str):
    completed = subprocess.run(
        [NODE, "-e", source], cwd=CHAT_RENDERING_JS.parents[2],
        check=True, capture_output=True, text=True,
    )
    return json.loads(completed.stdout)


def _source() -> str:
    return APP_JS.read_text(encoding="utf-8")


def _function_source(source: str, name: str) -> str:
    """Extract one plain JS function so its streaming EOF branch can run in Node."""
    marker = f"function {name}("
    start = source.index(marker)
    if start >= 6 and source[start - 6:start] == "async ":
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
    raise AssertionError(f"unterminated function {name}")


def test_initial_thinking_message_is_generic_and_does_not_claim_always_searching_local_knowledge():
    source = _source()
    script = "\n".join([
        _function_source(source, "appendThinkingBubble"),
        """
const bubble = {className:'', innerHTML:''};
const box = {appendChild: function () {}};
const document = {createElement: function () { return bubble; }};
const $ = function () { return box; };
const scrollChatToBottom = function () {};
appendThinkingBubble("#chat-history");
console.log(JSON.stringify(bubble.innerHTML));
""",
    ])
    result = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=True)
    html = json.loads(result.stdout)
    assert "正在分析你的问题…" in html
    assert "知识库" not in html and "思考中" not in html


def test_clarification_options_are_rendered_as_safe_clickable_buttons():
    source = _source()
    renderer = _function_source(source, "renderChatClarificationOptions")
    script = "\n".join([
        renderer,
        """
const buttons = [];
const card = {children: [], setAttribute: function () {}, appendChild: function (item) { this.children.push(item); },
  querySelectorAll: function () { return buttons; }};
const container = {appendChild: function (item) { this.card = item; }};
const document = {createElement: function (tag) { if (tag === 'div') return card; const item = {setAttribute: function () {}, addEventListener: function (_name, fn) { this.click = fn; }}; buttons.push(item); return item; }};
let chosen = '';
renderChatClarificationOptions(container, ['财报经营指标', '<img src=x>'], function (value) { chosen = value; });
container.card.children[0].click();
console.log(JSON.stringify({text:container.card.children.map(button => button.textContent), chosen, disabled:buttons[0].disabled}));
""",
    ])
    result = _run_node(script)
    assert result == {"text": ["财报经营指标", "<img src=x>"], "chosen": "财报经营指标", "disabled": True}
    assert "innerHTML" not in renderer


def test_chat_progress_and_feedback_messages_use_plain_user_facing_language():
    server_source = (APP_JS.parents[1] / "server.py").read_text(encoding="utf-8")
    source = _source()
    assert "正在准备分析步骤…" in server_source
    assert "正在制定受限执行计划" not in server_source
    assert "反馈时请提供本会话 ID" in server_source
    assert "已复制会话 ID" in source and "复制失败，请手动选择 ID" in source
    assert "暂时无法连接问答服务，请稍后重试。" in source


def test_consent_card_is_explicitly_opt_in_and_accessible():
    source = _source()

    assert "function renderSupplementConsent(container, payload, handlers)" in source
    assert "checkbox.checked = false" in source
    assert "selected.size === 0" in source
    assert "selected.size >= payload.limit" in source
    assert "aria-live', 'polite'" in source
    assert "checkbox.setAttribute('aria-label'" in source
    assert "需要补充财报原文" in source
    assert "不补充，继续回答" in source


def test_selection_count_is_visible_from_zero_and_tracks_every_change():
    source = _source()

    assert "function updateSelectionState()" in source
    assert "'下载所选报告并继续（' + selected.size + '/' + payload.limit + '）'" in source
    assert "updateSelectionState();" in source
    # A rejected sixth selection restores its checkbox and still refreshes 5/5.
    assert "checkbox.checked = false;\n          updateSelectionState();\n          return;" in source


def test_consent_actions_preserve_authorization_boundary():
    source = _source()

    assert "action: 'decline'" in source
    assert "Array.from(selected)" in source
    assert "candidate_ids: candidateIds" in source
    assert "action: 'approve'" in source
    assert "supplements/" in source
    assert "/resolve" in source
    assert "card.setAttribute('aria-busy'" in source
    assert "checkboxes[boxIndex].disabled = busy" in source
    assert "decline.disabled = busy" in source
    assert "approve.disabled = busy || selected.size === 0" in source


def test_supplement_stream_renders_progress_then_existing_run_renderer():
    source = _source()

    assert "function consumeSupplementStream(" in source
    assert "supplement_download_started" in source
    assert "supplement_downloaded" in source
    assert "supplement_ingested" in source
    assert "supplement_failed" in source
    assert "appendAssistantRun('#chat-history'" in source
    assert "这次没有完成报告补充，已根据现有资料回答。" in source
    assert "parsed.event === 'supplement_needed'" in source


def test_resolve_stream_eof_without_done_is_a_safe_existing_evidence_fallback():
    source = _source()
    script = "\n".join([
        _function_source(source, "parseSseFrame"),
        _function_source(source, "consumeSupplementStream"),
        """
consumeSupplementStream({
  ok: true,
  body: { getReader: function () { return { read: async function () { return { done: true }; } }; } },
}, {}).then(
  function () { console.error('EOF unexpectedly succeeded'); process.exit(1); },
  function (error) {
    if (error.message !== '补充流未完成') process.exit(2);
    console.log('safe EOF rejection');
  },
);
""",
    ])
    result = subprocess.run([NODE, "-e", script], capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr or result.stdout
    assert result.stdout.strip() == "safe EOF rejection"
    # The action catch clears busy controls before it renders this safe fallback.
    assert "setBusy(false, '这次没有完成报告补充，已根据现有资料回答。')" in source


def test_consent_card_styles_keep_controls_keyboard_and_mobile_accessible():
    css = STYLE_CSS.read_text(encoding="utf-8")

    assert ".chat-supplement-consent" in css
    assert "min-height: 44px" in css
    assert ".chat-supplement-consent button:focus-visible" in css
    assert "@media (max-width: 640px)" in css
    assert "flex-direction: column-reverse" not in css
    assert "flex-direction: column;" in css
def _supplement_view(run: dict):
    """Run the persisted-summary mapper in Node against real chat_rendering.js."""
    return _run_node(
        "const rendering = require(" + json.dumps(str(CHAT_RENDERING_JS)) + ");\n"
        "const run = " + json.dumps(run, ensure_ascii=False) + ";\n"
        "console.log(JSON.stringify(rendering.supplementSummaryView(run)));\n"
    )


def _waiting_consent_status_html(status: str) -> str:
    return _run_node(
        "const rendering = require(" + json.dumps(str(CHAT_RENDERING_JS)) + ");\n"
        "console.log(JSON.stringify(rendering.renderRunStatus({status: "
        + json.dumps(status) + "})));\n"
    )


def _candidate(candidate_id: str, period: str, label: str, report_type: str = "semi_annual") -> dict:
    return {
        "id": candidate_id, "company": "农业银行", "code": "601288", "period": period,
        "report_type": report_type, "label": label, "source": "cninfo",
    }


def _supplement_run(status: str, **overrides) -> dict:
    supplement = {
        "status": status, "limit": 5, "candidates": [], "ingested_report_ids": [],
        "skipped_report_ids": [], "failed": [], "resumed_at": "",
    }
    supplement.update(overrides)
    return {"status": "partial", "supplement": supplement}


def test_persisted_supplement_summary_reports_what_was_authorized_and_ingested():
    view = _supplement_view(_supplement_run(
        "completed",
        candidates=[
            _candidate("candidate-a", "2025-06-30", "2025 半年报"),
            _candidate("candidate-b", "2024-06-30", "2024 半年报"),
        ],
        ingested_report_ids=["601288:2025-06-30:semi_annual"],
        failed=[{"candidate_id": "candidate-b", "reason": "download_failed"}],
        resumed_at="2026-09-15T10:00:00",
    ))

    assert view["headline"] == "已按你的确认补充 1 份财报"
    assert view["periods"] == ["2025 半年报"]
    assert view["waiting"] is False
    # 失败项从受控候选身份推导，不泄露候选 id、报告 id 或下载地址。
    assert view["failures"] == [
        {"reason": "下载未成功", "company": "农业银行", "period": "2024 半年报"},
    ]
    serialized = json.dumps(view, ensure_ascii=False)
    assert "candidate-b" not in serialized
    assert "601288:" not in serialized


def test_persisted_supplement_summary_states_declined_and_failed_plainly():
    declined = _supplement_view(_supplement_run(
        "declined", candidates=[_candidate("candidate-a", "2025-06-30", "2025 半年报")],
    ))
    failed = _supplement_view(_supplement_run(
        "failed", candidates=[_candidate("candidate-a", "2025-06-30", "2025 半年报")],
        failed=[{"candidate_id": "candidate-a", "reason": "ingest_failed"}],
    ))

    assert "未补充财报" in declined["headline"]
    assert declined["periods"] == []
    assert "补充未成功" in failed["headline"]
    assert failed["failures"] == [
        {"reason": "报告处理未成功", "company": "农业银行", "period": "2025 半年报"},
    ]


def test_unknown_supplement_failure_reason_stays_human_readable():
    view = _supplement_view(_supplement_run(
        "failed", failed=[{"candidate_id": "candidate-x", "reason": "upstream_timeout"}],
    ))

    assert view["failures"] == [{"reason": "补充未成功"}]
    assert "upstream_timeout" not in json.dumps(view, ensure_ascii=False)


def test_ingested_periods_are_derived_from_report_ids_when_candidates_are_missing():
    view = _supplement_view(_supplement_run(
        "completed", ingested_report_ids=["601288:2025-06-30:annual"],
    ))

    assert view["periods"] == ["2025 年报"]
    assert "601288" not in json.dumps(view, ensure_ascii=False)


def test_authorized_headline_counts_each_ingested_report_not_unique_labels():
    view = _supplement_view(_supplement_run(
        "completed", ingested_report_ids=[
            "601288:2025-03-31:quarterly",
            "601288:2025-06-30:quarterly",
        ],
    ))

    # 同一年两份季报的可读标签可去重，但经授权补充数量必须忠实计两份。
    assert view["headline"] == "已按你的确认补充 2 份财报"
    assert view["periods"] == ["2025 季报"]


def test_waiting_consent_run_shows_honest_non_actionable_supplement_state():
    view = _supplement_view(_supplement_run(
        "proposed", candidates=[_candidate("candidate-a", "2025-06-30", "2025 半年报")],
    ))
    status_html = _waiting_consent_status_html("waiting_consent")

    assert view["waiting"] is True
    assert view["periods"] == ["2025 半年报"]
    assert "请选择" in view["headline"]
    assert "等待你确认补充报告" in status_html
    assert "chat-run-status-waiting_consent" in status_html
    # 重载后无法再确认：不得渲染任何失效的确认/重生成按钮。
    assert "button" not in status_html


def test_reloaded_history_renders_supplement_summary_through_text_content():
    source = _source()

    assert "function appendSupplementSummary(box, run)" in source
    assert "rendering.supplementSummaryView(run)" in source
    assert "appendSupplementSummary(wrapper, run);" in source
    assert "head.textContent = view.headline" in source
    assert "aria-label', '未能补充的财报'" in source
    # 摘要节点只用 textContent 写入持久化数据，不得拼 innerHTML。
    assert "section.innerHTML" not in source
    assert "chat-supplement-summary-failures" in source


def test_supplement_summary_styles_stay_mobile_safe():
    css = STYLE_CSS.read_text(encoding="utf-8")

    assert ".chat-supplement-summary" in css
    assert ".chat-supplement-summary-failures" in css
    assert "overflow-wrap: anywhere" in css
