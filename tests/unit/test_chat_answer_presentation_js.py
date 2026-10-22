import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
RENDERER_JS = ROOT / "webapp/static/chat_answer_presentation.js"
NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="前端渲染回归测试需要 Node.js")


def _run_node(source: str) -> dict:
    completed = subprocess.run([NODE, "-e", source], cwd=ROOT, check=True, capture_output=True, text=True)
    return json.loads(completed.stdout)


def render(markdown: str) -> str:
    result = _run_node(
        f"const r=require({json.dumps(str(RENDERER_JS))});"
        f"console.log(JSON.stringify({{html:r.render({json.dumps(markdown)})}}));"
    )
    return result["html"]


def test_renderer_wraps_conclusion_and_risk_sections():
    result = render("## 核心判断\n\n维持谨慎观察。\n\n## 风险与限制\n\n披露样本不完整。")
    assert 'chat-answer-section--conclusion' in result
    assert 'chat-answer-section--risk' in result
    assert '核心判断' in result and '维持谨慎观察' in result
    assert '风险与限制' in result and '披露样本不完整' in result


def test_renderer_gives_nested_risk_heading_its_own_section():
    result = render("## 核心判断\n\n结论仍需关注。\n\n### 风险与限制\n\n风险数据尚不完整。")
    conclusion_start = result.index('<section class="chat-answer-section chat-answer-section--conclusion">')
    risk_start = result.index('<section class="chat-answer-section chat-answer-section--risk">')
    conclusion_end = result.index('</section>', conclusion_start)

    assert conclusion_start < conclusion_end < risk_start
    assert '结论仍需关注' in result and '风险数据尚不完整' in result


def test_renderer_labels_table_cells_and_marks_comparison():
    result = render("## 对比\n\n| 指标 | 甲公司 | 乙公司 |\n| --- | --- | --- |\n| 毛利率 | 40% | 35% |")
    assert 'chat-answer-section--comparison' in result
    assert 'chat-answer-table--comparison' in result
    assert 'data-label="甲公司"' in result
    assert 'data-label="乙公司"' in result


def test_renderer_keeps_direct_answers_plain_and_escapes_untrusted_html():
    result = render("市盈率是价格与每股收益之比。\n\n<img src=x onerror=alert(1)>")
    assert 'chat-answer-section' not in result
    assert '&lt;img src=x onerror=alert(1)&gt;' in result
    assert '<img src=x' not in result


def test_renderer_supports_paragraph_labels_and_unstyled_analysis_sections():
    result = render("**核心判断：**\n\n谨慎。\n\n支持证据：\n\n数据充分。")
    assert 'chat-answer-section--conclusion' in result
    assert 'chat-answer-section--analysis' in result
    assert '谨慎' in result and '数据充分' in result


def test_renderer_rejects_unsafe_link_schemes_and_keeps_http_links():
    result = render("[恶意](javascript:alert(1)) [引用](https://example.com)")
    assert 'href="javascript:' not in result
    assert 'href="https://example.com"' in result


def test_semantic_answer_styles_cover_responsive_sections_and_direction_labels():
    css = (ROOT / "webapp/static/style.css").read_text()
    for selector in (
        ".chat-answer-section--conclusion",
        ".chat-answer-section--risk",
        ".chat-answer-table--comparison",
        ".chat-market-direction-up",
        ".chat-market-direction-down",
        ".chat-market-direction-neutral",
        ".chat-msg.assistant a:focus-visible",
        ".chat-answer-section--risk a",
        '.chat-answer-table--comparison td::before',
    ):
        assert selector in css
    result = render("## 对比\n\n| 指标 | 甲公司 | 乙公司 |\n| --- | --- | --- |\n| 毛利率 | 40% | 35% |\n\n## 风险与限制\n\n样本有限。\n\n[来源](https://example.com)")
    assert 'chat-answer-section--comparison' in result
    assert 'chat-answer-section--risk' in result
    assert 'data-label="甲公司"' in result and 'data-label="乙公司"' in result
    assert 'href="https://example.com"' in result


def test_renderer_does_not_style_unknown_headings_or_false_positive_tables():
    result = render("## 用户自定义风险判断\n\n说明。\n\n| 名称 |\n| --- |\n| 项目 |")
    assert 'chat-answer-section--risk' not in result
    assert 'chat-answer-section--conclusion' not in result
    assert 'chat-answer-table--comparison' not in result
    assert 'chat-answer-table' in result
