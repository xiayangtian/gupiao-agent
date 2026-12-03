"""智能问答 Markdown 与网页来源展示的前端回归测试。"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
CHAT_RENDERING_JS = ROOT / "webapp" / "static" / "chat_rendering.js"
APP_JS = ROOT / "webapp" / "static" / "app.js"
NODE = shutil.which("node")

pytestmark = pytest.mark.skipif(NODE is None, reason="前端渲染回归测试需要 Node.js")


def _run_node(source: str) -> dict:
    completed = subprocess.run(
        [NODE, "-e", source], cwd=ROOT, check=True, capture_output=True, text=True,
    )
    return json.loads(completed.stdout)


def test_web_search_queries_are_visible_separately_and_escaped_in_source_details():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = r.renderRunArtifacts({{tool_artifacts:[
          {{provider:'web', tool_name:'web_search', status:'partial', arguments_summary:JSON.stringify({{query:'长江电力 <img src=x>'}})}},
          {{provider:'web', tool_name:'web_search', status:'partial', arguments_summary:JSON.stringify({{query:'A股 最新公告'}})}}
        ]}});
        console.log(JSON.stringify({{html}}));
        """
    )
    html = result['html']
    assert html.count('搜索词：') == 2
    assert '长江电力 &lt;img src=x&gt;' in html
    assert 'A股 最新公告' in html
    assert '<img src=x>' not in html


def test_knowledge_basis_shows_unretrieved_notice_only_for_explicit_flag():
    result = _run_node(
        f"""const r=require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{knowledge:r.renderRunStatus({{status:'completed',knowledge_basis:'model_knowledge_unretrieved'}}),
          legacy:r.renderRunStatus({{status:'completed'}})}}));"""
    )
    assert "依据通用知识回答，未查询外部资料" in result["knowledge"]
    assert "未检索外部来源" not in result["legacy"]


def test_chat_session_id_renderer_adds_copy_action_and_hides_compact_history_identity():
    result = _run_node(
        f"""const r=require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{html:r.renderSessionId('abc123'), unsafe:r.renderSessionId('<img>'),
          compact:r.renderSessionId('abc123', true)}}));"""
    )

    assert '会话 ID' in result["html"]
    assert '<code>abc123</code>' in result["html"]
    assert 'data-chat-action="copy-session-id"' in result["html"]
    assert 'aria-label="复制会话 ID"' in result["html"]
    assert 'aria-live="polite"' in result["html"]
    assert '&lt;img&gt;' in result["unsafe"]
    assert '<img>' not in result["unsafe"]
    assert result["compact"] == ""


def test_chat_renderer_normalizes_html_sup_citations_to_markdown_labels():
    """模型返回 HTML/转义 HTML 上标时，聊天内容应显示为可读的 [n]。"""
    result = _run_node(
        f"""
        let rendering = {{}};
        try {{ rendering = require({json.dumps(str(CHAT_RENDERING_JS))}); }} catch (_) {{}}
        const normalize = rendering.normalizeAssistantMarkdown || (value => value);
        console.log(JSON.stringify({{
          plain: normalize('结论<sup>1</sup> 来自工具'),
          escaped: normalize('结论\\\\<sup>2\\\\</sup> 来自网页')
        }}));
        """
    )

    assert result == {"plain": "结论[1] 来自工具", "escaped": "结论[2] 来自网页"}


def test_chat_renderer_removes_leaked_dsml_tool_call_markup_but_keeps_answer_text():
    """模型把 DSML/XML 工具调用作为正文输出时，聊天不得展示原始标记。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const raw = '先说明走势。<｜DSML｜ calls><｜DSML｜ invoke name="stock_prices">'
          + '<｜DSML｜ parameter name="symbol" string="true">600900</｜DSML｜ parameter>'
          + '</｜DSML｜ invoke></｜DSML｜ calls>再说明风险。';
        console.log(JSON.stringify({{normalized: rendering.normalizeAssistantMarkdown(raw)}}));
        """
    )

    assert result["normalized"] == "先说明走势。再说明风险。"


def test_chat_renderer_removes_double_delimiter_dsml_markup_from_actual_provider_format():
    """真实提供方使用 `｜｜DSML｜｜` 双竖线包裹，必须同样被完整剥离。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const raw = '图表结论。<｜｜DSML｜｜ calls><｜｜DSML｜｜ invoke name="stock_prices">'
          + '<｜｜DSML｜｜ parameter name="symbol" string="true">600900</｜｜DSML｜｜ parameter>'
          + '<｜｜DSML｜｜ parameter name="period" string="true">daily</｜｜DSML｜｜ parameter>'
          + '</｜｜DSML｜｜ invoke></｜｜DSML｜｜ calls>请结合数据判断。';
        console.log(JSON.stringify({{normalized: rendering.normalizeAssistantMarkdown(raw)}}));
        """
    )

    assert result["normalized"] == "图表结论。请结合数据判断。"


def test_chat_renderer_keeps_only_web_source_citation_fields():
    """网页来源的展示数据不得携带用于模型核验的长摘要正文。"""
    result = _run_node(
        f"""
        let rendering = {{}};
        try {{ rendering = require({json.dumps(str(CHAT_RENDERING_JS))}); }} catch (_) {{}}
        const references = rendering.webSourceReferences || (items => items);
        console.log(JSON.stringify(references([{{
          title: '新浪财经', url: 'https://finance.sina.com.cn/a',
          content: '这段摘要只供模型核验，不能展示给用户。', published_date: '2026-09-04'
        }}])));
        """
    )

    assert result == [{
        "title": "新浪财经", "url": "https://finance.sina.com.cn/a", "published_date": "2026-09-04",
    }]


def test_scope_renderer_identifies_local_industry_sample_and_fallback():
    """行业范围必须标注「本地可检索同业样本」，绝不承诺全市场排名。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify(rendering.renderScope({{
          mode: 'company_industry',
          companies: [{{code: '601288', name: '农业银行'}}],
          industry: {{name: '银行业', sample_kind: 'local_indexed'}},
          report_ids: ['601288:2026-06-30:semi_annual'],
          fallback_reason: ''
        }})));
        """
    )

    assert "仅包含本地已收录的同业报告" in result
    assert "601288" in result
    assert "农业银行" in result
    assert "银行业" in result and "数据源分类" not in result
    assert "2026 半年报" in result


def test_scope_renderer_derives_periods_from_report_ids_and_escapes():
    """展示期次必须从 report_ids 逐条推导，且所有文本转义，绝不注入 HTML。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const multi = rendering.renderScope({{
          mode: 'company_only',
          companies: [{{code: '601288', name: '<农业银行>'}}],
          report_ids: ['601288:2024-12-31:annual', '601288:2026-06-30:semi_annual'],
          fallback_reason: '<注入>'
        }});
        const whole = rendering.renderScope({{mode: 'whole_corpus', companies: [], report_ids: []}});
        const noRetrieval = rendering.renderScope(
          {{mode: 'whole_corpus', companies: [], report_ids: []}},
          {{source_summary: {{local_pdf: '未使用'}}, execution_plan: {{steps: [{{kind: 'web_search'}}]}}}}
        );
        const retrieved = rendering.renderScope(
          {{mode: 'whole_corpus', companies: [], report_ids: []}},
          {{source_summary: {{local_pdf: '已使用'}}, execution_plan: {{steps: [{{kind: 'retrieve'}}]}}}}
        );
        console.log(JSON.stringify({{multi, whole, noRetrieval, retrieved}}));
        """
    )

    assert "2024 年报" in result["multi"]
    assert "2026 半年报" in result["multi"]
    assert "<农业银行>" not in result["multi"]
    assert "&lt;农业银行&gt;" in result["multi"]
    # 未执行 retrieve 时，不得把范围选择误描述为财报检索。
    assert "未查询本地财报" in result["noRetrieval"]
    assert "已查询本地财报" in result["retrieved"]
    assert "<注入>" not in result["multi"]
    # 旧会话缺少执行记录时也必须避免暗示已检索财报。
    assert "未查询本地财报" in result["whole"]


def test_pdf_artifact_renders_only_one_collapsed_page_link_or_unavailable_state():
    """默认收起的证据区只显示 PDF 页码跳转，不展示片段。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const available = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'pdf', report_id: '601288:2026-06-30:semi_annual',
            pdf_filename: '农业银行_601288_半年报_2026.pdf', page: 12,
            snippet: '营业收入为 862 亿元',
            pdf_url: '/api/history-pdf/x.pdf?jump=12345#page=12', availability: 'available'
          }}]
        }});
        const missing = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'pdf', report_id: '601288:2026-06-30:semi_annual',
            pdf_filename: '农业银行_601288_半年报_2026.pdf', page: 12,
            snippet: '营业收入为 862 亿元',
            pdf_url: null, availability: 'missing_file'
          }}]
        }});
        console.log(JSON.stringify({{available, missing}}));
        """
    )

    assert '<details class="chat-artifacts"' in result["available"]
    assert '<summary>证据与来源（1）</summary>' in result["available"]
    assert 'data-chat-pdf-page="12"' in result["available"]
    assert 'data-chat-pdf-url="/api/history-pdf/x.pdf?jump=12345#page=12"' in result["available"]
    assert 'href="#/history"' in result["available"]
    assert "target=\"chat-pdf-viewer\"" not in result["available"]
    assert "PDF · 第 12 页" in result["available"]
    assert "营业收入为 862 亿元" not in result["available"]
    assert "片段" not in result["available"]
    assert "data-chat-pdf-page" not in result["missing"]
    assert "PDF · 第 12 页（文件不可用）" in result["missing"]


def test_artifacts_deduplicate_same_pdf_page_and_collapse_many_pages_to_home_link():
    """同一页 PDF 合并；同一 PDF 超过三页时只给首页入口；网页和工具也去重。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          artifacts: [
            {{source: 'pdf', report_id: '600900:2026-06-30:semi_annual', pdf_filename: '长江电力.pdf', page: 1, snippet: 'a', pdf_url: '/api/history-pdf/yangtze.pdf?jump=1#page=1'}},
            {{source: 'pdf', report_id: '600900:2026-06-30:semi_annual', pdf_filename: '长江电力.pdf', page: 1, snippet: 'duplicate', pdf_url: '/api/history-pdf/yangtze.pdf?jump=2#page=1'}},
            {{source: 'pdf', report_id: '600900:2026-06-30:semi_annual', pdf_filename: '长江电力.pdf', page: 2, snippet: 'b', pdf_url: '/api/history-pdf/yangtze.pdf?jump=3#page=2'}},
            {{source: 'pdf', report_id: '600900:2026-06-30:semi_annual', pdf_filename: '长江电力.pdf', page: 3, snippet: 'c', pdf_url: '/api/history-pdf/yangtze.pdf?jump=4#page=3'}},
            {{source: 'pdf', report_id: '600900:2026-06-30:semi_annual', pdf_filename: '长江电力.pdf', page: 4, snippet: 'd', pdf_url: '/api/history-pdf/yangtze.pdf?jump=5#page=4'}},
            {{source: 'web', url: 'https://example.com/news', title: '公告', snippet: 'web detail'}},
            {{source: 'web', url: 'https://example.com/news', title: '公告重复', snippet: 'web duplicate'}},
          ],
          tool_artifacts: [
            {{provider: 'market', tool_name: 'price', as_of: '2026-09-10', status: 'success', result_summary: 'r1'}},
            {{provider: 'market', tool_name: 'volume', as_of: '2026-09-10', status: 'success', result_summary: 'r2'}},
          ]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    html = result["html"]
    assert '<summary>证据与来源（4）</summary>' in html
    assert html.count('data-chat-pdf-home="true"') == 1
    assert '#page=1' in html
    assert 'data-chat-pdf-page="1"' in html
    assert html.count('https://example.com/news') == 1
    assert html.count('行情数据 ·') == 2
    assert all(value not in html for value in ('duplicate', 'web detail', '参数摘要', '结果摘要'))


def test_external_facts_are_collapsed_and_rendered_with_their_source_data():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const tool = {{provider:'tencent', tool_name:'kline', source_id:'call-1',
          as_of:'2026-10-10', fetched_at:'2026-10-11T10:00:00', status:'success',
          arguments_summary:'PRIVATE_ARGUMENTS', result_summary:'PRIVATE_RAW_RESULT'}};
        const fact = {{metric:'price', value:14.22, unit:'元/股', period:'2026-10-10',
          period_kind:'daily', entity_scope:'security', company_code:'600660',
          source_type:'tool', source_category:'market', evidence_ids:['call-1:600660:2026-10-10'],
          verification:'reference', as_of:'2026-10-10'}};
        const pdfFact = {{metric:'revenue', value:862, unit:'亿元', period:'2026', period_kind:'annual',
          entity_scope:'consolidated', company_code:'600660', source_type:'pdf', source_category:'local_pdf',
          evidence_ids:['report#p1'], verification:'verified'}};
        const inline = rendering.renderFactsAndConflicts({{facts:[fact, pdfFact]}});
        const evidence = rendering.renderRunArtifacts({{facts:[fact], tool_artifacts:[tool]}});
        console.log(JSON.stringify({{inline, evidence}}));
        """
    )

    assert "外部参考" not in result["inline"]
    assert "PDF 原文" in result["inline"]
    assert 'class="chat-artifacts"' in result["evidence"]
    assert 'open' not in result["evidence"].split(">", 1)[0]
    assert "腾讯行情" in result["evidence"]
    assert '<table class="chat-source-table">' in result["evidence"]
    assert "股价" in result["evidence"]
    assert "600660" in result["evidence"]
    assert "14.22" in result["evidence"]
    assert "2026-10-10" in result["evidence"]
    assert "PRIVATE_ARGUMENTS" not in result["evidence"]
    assert "PRIVATE_RAW_RESULT" not in result["evidence"]
    assert "证据与来源（1 个来源 · 1 条外部数据）" in result["evidence"]


def test_external_fact_values_hide_binary_float_noise_without_exposing_json_artifacts():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          facts:[{{metric:'price', value:58.300000000000004, unit:'元/股', period:'2026-10-10', company_code:'600660',
            source_type:'tool', source_category:'market', evidence_ids:['tool:tencent:quote'], verification:'reference', as_of:'2026-10-10'}}],
          tool_artifacts:[{{provider:'tencent', tool_name:'quote', as_of:'2026-10-10', status:'success'}}]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )
    assert "58.3 元/股" in result["html"]
    assert "58.300000000000004" not in result["html"]


def test_external_fact_table_escapes_untrusted_fact_fields():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          facts:[{{metric:'<img src=x>', value:7, unit:'<svg>', period:'2026-10-10', company_code:'<script>',
            source_type:'tool', source_category:'mcp', evidence_ids:['tool:mcp:lookup'], verification:'reference', as_of:'2026-10-10'}}],
          tool_artifacts:[{{provider:'mcp', tool_name:'lookup', as_of:'2026-10-10', status:'success'}}]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )
    html = result["html"]
    assert "<img" not in html and "<script>" not in html and "<svg>" not in html
    assert "&lt;img" in html and "&lt;script&gt;" in html and "&lt;svg&gt;" in html


def test_same_source_facts_are_grouped_but_different_times_and_statuses_stay_separate():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const tools = [
          {{provider:'tencent', tool_name:'kline', source_id:'call-a', as_of:'2026-10-10', status:'success'}},
          {{provider:'tencent', tool_name:'kline', source_id:'call-b', as_of:'2026-10-10', status:'success'}},
          {{provider:'tencent', tool_name:'kline', source_id:'call-c', as_of:'2026-10-11', status:'success'}},
          {{provider:'tencent', tool_name:'kline', source_id:'call-d', as_of:'2026-10-11', status:'partial'}},
        ];
        const facts = [
          {{metric:'price', value:10, unit:'元/股', period:'2026-10-10', company_code:'600660', source_type:'tool', source_category:'market', evidence_ids:['call-a:600660:2026-10-10'], verification:'reference', as_of:'2026-10-10'}},
          {{metric:'price', value:11, unit:'元/股', period:'2026-10-10', company_code:'600660', source_type:'tool', source_category:'market', evidence_ids:['call-b:600660:2026-10-10'], verification:'reference', as_of:'2026-10-10'}},
          {{metric:'price', value:12, unit:'元/股', period:'2026-10-11', company_code:'600660', source_type:'tool', source_category:'market', evidence_ids:['call-c:600660:2026-10-11'], verification:'reference', as_of:'2026-10-11'}},
          {{metric:'price', value:13, unit:'元/股', period:'2026-10-11', company_code:'600660', source_type:'tool', source_category:'market', evidence_ids:['call-d:600660:2026-10-11'], verification:'reference', as_of:'2026-10-11'}},
        ];
        const html = rendering.renderRunArtifacts({{facts, tool_artifacts:tools}});
        console.log(JSON.stringify({{html}}));
        """
    )

    html = result["html"]
    assert html.count('class="chat-source-group"') == 3
    assert "10" in html and "11" in html and "12" in html and "13" in html
    assert "部分获取" in html


def test_unmatched_external_fact_is_not_attributed_to_an_unrelated_source():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          tool_artifacts:[{{provider:'tencent', tool_name:'kline', source_id:'source-a', as_of:'2026-10-10', status:'success'}}],
          facts:[{{metric:'price', value:8, unit:'元/股', period:'2026-10-10', company_code:'600660',
            source_type:'tool', source_category:'market', evidence_ids:['source-b:600660:2026-10-10'],
            verification:'reference', as_of:'2026-10-10'}}]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    assert "来源未关联" in result["html"]
    assert "source-b" not in result["html"]
    assert result["html"].count('class="chat-source-group"') == 1
    assert 'class="chat-source-group chat-source-unmatched"' in result["html"]


def test_source_table_limits_initial_rows_to_twenty_and_provides_a_collapsed_remainder():
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const facts = Array.from({{length:25}}, (_, i) => ({{
          metric:'price', value:i+1, unit:'元/股', period:'2026-10-' + String(i+1).padStart(2,'0'),
          company_code:'600660', source_type:'tool', source_category:'market',
          evidence_ids:['call-1:600660:' + i], verification:'reference', as_of:'2026-10-25'
        }}));
        const html = rendering.renderRunArtifacts({{facts, tool_artifacts:[{{provider:'tencent', tool_name:'kline', source_id:'call-1', as_of:'2026-10-25', status:'success'}}]}});
        console.log(JSON.stringify({{html}}));
        """
    )

    html = result["html"]
    assert html.count('class="chat-source-fact-row"') == 25
    assert '<details class="chat-source-more">' in html
    assert "查看更多 5 条" in html
    assert 'class="chat-source-more" open' not in html


def test_tool_entries_with_different_as_of_remain_distinct():
    """同一来源但数据截至时间不同，不得被过度合并。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          tool_artifacts: [
            {{provider: 'market', tool_name: 'price', as_of: '2026-09-10T09:00:00'}},
            {{provider: 'market', tool_name: 'price', as_of: '2026-09-10T10:00:00'}},
          ]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    html = result["html"]
    assert html.count('行情数据 ·') == 2
    assert '数据截至 2026-09-10T09:00:00' in html
    assert '数据截至 2026-09-10T10:00:00' in html


def test_pdf_with_exactly_three_pages_keeps_each_page_link():
    """阈值是超过三页；恰好三页仍应保留三个精准页码链接。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          artifacts: [1, 2, 3].map(page => ({{
            source: 'pdf', report_id: '600900:2026-06-30:semi_annual',
            pdf_filename: '长江电力.pdf', page,
            pdf_url: '/api/history-pdf/yangtze.pdf?jump=1#page=' + page
          }}))
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    html = result["html"]
    assert '<summary>证据与来源（3）</summary>' in html
    assert html.count('data-chat-pdf-page=') == 3
    assert 'data-chat-pdf-home=' not in html


def test_pdf_artifact_rejects_unsafe_or_non_positive_page_urls():
    """PDF 跳页 URL 只接受服务端同源相对路径；不可信输入渲染为不可用。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const dangerous = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'pdf', report_id: 'r', pdf_filename: 'a.pdf', page: 1,
            snippet: 's', pdf_url: 'javascript:alert(1)', availability: 'available'
          }}]
        }});
        const zeroPage = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'pdf', report_id: 'r', pdf_filename: 'a.pdf', page: 0,
            snippet: 's', pdf_url: '/api/history-pdf/a.pdf#page=1', availability: 'available'
          }}]
        }});
        console.log(JSON.stringify({{dangerous, zeroPage}}));
        """
    )

    assert "javascript:" not in result["dangerous"]
    assert "data-chat-pdf-page" not in result["dangerous"]
    assert "PDF · 第 1 页（文件不可用）" in result["dangerous"]
    assert "data-chat-pdf-page" not in result["zeroPage"]


def test_web_artifact_requires_http_url_and_escapes_title():
    """网页证据只接受 http/https URL，标题与摘要必须转义。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const ok = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'web', url: 'https://finance.example.com/a',
            title: '<公告>', snippet: '摘要', published_at: '2026-09-01', fetched_at: '2026-09-02'
          }}]
        }});
        const bad = rendering.renderRunArtifacts({{
          artifacts: [{{
            source: 'web', url: 'ftp://example.com/a', title: 'x', snippet: 'y',
            published_at: '', fetched_at: '2026-09-02'
          }}]
        }});
        console.log(JSON.stringify({{ok, bad}}));
        """
    )

    assert "https://finance.example.com/a" in result["ok"]
    assert "&lt;公告&gt;" in result["ok"]
    assert "<公告>" not in result["ok"]
    assert "发布于" not in result["ok"]
    assert "抓取于" not in result["ok"]
    assert "摘要" not in result["ok"]
    assert "ftp://" not in result["bad"]


def test_run_status_renders_regenerate_for_incomplete_runs_without_a_fake_continue_placeholder():
    """停止/部分/失败给出清晰文本与「重试回答」；恢复入口只由真实研究运行提供。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const stopped = rendering.renderRunStatus({{status: 'stopped', id: 'run-stopped'}});
        const partial = rendering.renderRunStatus({{status: 'partial', id: 'run-partial'}});
        const failed = rendering.renderRunStatus({{status: 'failed', id: 'run-failed'}});
        const completed = rendering.renderRunStatus({{status: 'completed', id: 'run-debug-123'}});
        const legacy = rendering.renderRunStatus({{status: 'completed', legacy_evidence_unavailable: true}});
        console.log(JSON.stringify({{stopped, partial, failed, completed, legacy}}));
        """
    )

    assert "已停止" in result["stopped"]
    assert "反馈编号" not in result["stopped"]
    assert 'data-chat-action="copy-run-id"' not in result["stopped"]
    assert "重试回答" in result["stopped"]
    assert 'data-chat-action="continue"' not in result["stopped"]
    assert "继续研究" not in result["stopped"]
    assert "部分完成" in result["partial"]
    assert "反馈编号" not in result["partial"]
    assert "重试回答" in result["partial"]
    assert "未能完成" in result["failed"]
    assert "反馈编号" not in result["failed"]
    assert "重试回答" in result["failed"]
    assert "已完成" in result["completed"]
    assert "反馈编号" not in result["completed"]
    assert 'data-chat-action="copy-run-id"' not in result["completed"]
    assert "重试回答" not in result["completed"]
    assert "较早的回答，原始来源明细未保存" in result["legacy"]


def test_tool_artifact_renders_only_provider_and_as_of_without_summaries():
    """无跳转 URL 的工具证据仅保留来源与数据截至时间。"""
    result = _run_node(
        f"""
        const rendering = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = rendering.renderRunArtifacts({{
          tool_artifacts: [{{
            provider: 'stock-data-mcp', tool_name: 'get_financial_metrics',
            as_of: '2026-09-10T10:00:00', status: 'success',
            arguments_summary: '{{"code": "601288", "metric": "营收',
            result_summary: '营业收入为 862 亿元'
          }}]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    assert "股票数据服务" in result["html"]
    assert "数据截至 2026-09-10T10:00:00" in result["html"]
    assert "get_financial_metrics" not in result["html"]
    assert "参数摘要" not in result["html"]
    assert "结果摘要" not in result["html"]
    assert "营业收入为 862 亿元" not in result["html"]


def test_chat_focus_bar_clears_label_when_no_focus_report():
    """无聚焦报告时 renderChatFocusBar 不抛错且清空标签，聚焦存在时文案不变。

    浏览器回归（tests/browser/test_chat_trust_flow.py）暴露了 ``STATE.chatFocusReport``
    为 null 时直接读取 ``fr.company`` 的运行时错误；本测试在纯 JS 环境复现该守卫，
    未加守卫时（读取空引用）会在 Node 抛错，从而构成红态。
    """
    result = _run_node(
        f"""
        const fs = require('fs');
        const vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function renderChatFocusBar() {{');
        const end = src.indexOf('function currentScopeMode()', start);
        if (start < 0 || end < 0) throw new Error('renderChatFocusBar/currentScopeMode 未找到');
        const fnSource = src.slice(start, end);

        function runWith(focusReport) {{
          const events = [];
          const label = {{ textContent: 'STALE' }};
          const bar = {{ classList: {{ add: (c) => events.push('bar-add:' + c), remove: (c) => events.push('bar-remove:' + c) }} }};
          const sandbox = {{
            $: (sel) => sel === '#chat-focus-bar' ? bar : (sel === '#chat-focus-label' ? label : null),
            $$: () => [],
            STATE: {{ chatFocusReport: focusReport }},
            renderChatScopeBar: () => events.push('scope-bar'),
          }};
          vm.createContext(sandbox);
          vm.runInContext(fnSource + '\\nrenderChatFocusBar();', sandbox);
          return {{ labelText: label.textContent, events }};
        }}

        let nullThrew = false;
        let nullResult = null;
        try {{ nullResult = runWith(null); }} catch (e) {{ nullThrew = true; }}
        const withCompany = runWith({{ code: '601288', period: '2026-06-30', company: '农业银行' }});
        console.log(JSON.stringify({{ nullThrew, nullResult, withCompany }}));
        """
    )

    assert result["nullThrew"] is False
    assert result["nullResult"]["labelText"] == ""
    assert "bar-add:hidden" in result["nullResult"]["events"]
    assert "scope-bar" in result["nullResult"]["events"]
    assert result["withCompany"]["labelText"] == "聚焦报告：农业银行（601288 · 2026-06-30）——检索优先本报告"
    assert "bar-add:hidden" not in result["withCompany"]["events"]
    assert "bar-remove:hidden" in result["withCompany"]["events"]


def test_m2_rendering_marks_reference_conflict_and_business_policy():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{
          policy: r.renderPolicy({{intent: 'realtime_market', allowed_tools: ['get_quote']}}),
          facts: r.renderFactsAndConflicts({{facts: [{{metric: '价格', value: 10, unit: '元/股', verification: 'reference', source_type: 'tool', as_of: '2026-09-15'}}], conflicts: [{{reason: '同指标同期间同口径数值不一致', facts: [{{source_type: 'pdf'}}, {{source_type: 'tool'}}]}}]}}),
          verification: r.renderVerification({{status: 'partial'}})
        }}));
        """
    )
    assert result['policy'] == ''
    assert '外部参考' not in result['facts']
    assert '数据口径或时间不一致' in result['facts'] and 'PDF 原文' in result['facts'] and '外部数据' in result['facts']
    assert 'role="status"' in result['verification']


def test_blocked_verification_uses_short_prompt_only_when_answer_is_actually_hidden():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const numeric = {{status:'blocked', issues:[{{code:'unsupported_numeric_claim', severity:'blocked'}}]}};
        const scope = {{status:'blocked', issues:[{{code:'scope_violation', severity:'blocked'}}]}};
        console.log(JSON.stringify({{
          numericVisible:r.renderVerification(numeric, true),
          numericHidden:r.renderVerification(numeric, false),
          scope:r.renderVerification(scope, true),
          policy:r.renderPolicy({{intent:'report_fact'}})
        }}));
        """
    )
    assert result['numericVisible'] == ''
    assert '回答未通过核验' in result['numericHidden']
    assert result['scope'] == result['numericHidden']
    assert '没有找到可核实的公开披露' not in result['numericHidden']
    assert result['policy'] == ''


def test_research_rendering_shows_business_steps_acceptance_and_recovery_only_when_resumable():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const plan = {{steps:[{{id:'v', label:'核对来源'}}], acceptance:['证据充分']}};
        const stopped = {{status:'stopped', research_run_id:'r1', research_summary:{{resume_from_step_id:'比较'}}}};
        console.log(JSON.stringify({{plan:r.renderResearchPlan(plan), recovery:r.renderResearchRecovery(stopped), completed:r.renderResearchRecovery({{status:'completed', research_run_id:'r1'}})}}));
        """
    )
    assert '核对来源' in result['plan'] and '完成标准' in result['plan']
    assert '继续研究' in result['recovery'] and '可从「比较」继续' in result['recovery']
    assert result['completed'] == ''


def test_research_recovery_hides_dead_button_for_finished_or_unavailable_runs():
    """完成/不可恢复的研究运行不得再渲染点击后必然失败的「继续研究」按钮。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const stopped = {{status:'stopped', research_run_id:'r1', research_summary:{{status:'stopped', resume_from_step_id:'比较'}}}};
        const finished = {{status:'stopped', research_run_id:'r1', research_summary:{{status:'completed'}}}};
        const withCompletedRun = r.renderResearchRecovery({{status:'failed', research_run_id:'r1'}}, {{status:'completed'}});
        const liveStopped = r.renderResearchRecovery({{status:'stopped', research_run_id:'r1'}}, {{status:'running'}});
        console.log(JSON.stringify({{stopped:r.renderResearchRecovery(stopped), finished:r.renderResearchRecovery(finished), withCompletedRun, liveStopped}}));
        """
    )
    assert '继续研究' in result['stopped'] and '可从「比较」继续' in result['stopped']
    assert result['finished'] == ''
    assert result['withCompletedRun'] == ''
    # 用户刚停止、持久化状态还没回到前端的运行仍要保留入口，不能把停止后的恢复入口也删掉。
    assert '继续研究' in result['liveStopped']


def test_research_steps_render_public_running_failed_and_blocked_states():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const plan = {{steps:[{{id:'retrieve', label:'检索已授权披露'}}]}};
        const running = r.renderResearchSteps({{plan:plan, step_runs:[{{step_id:'retrieve', status:'running'}}]}});
        const failed = r.renderResearchSteps({{plan:plan, step_runs:[{{step_id:'retrieve', status:'failed'}}]}});
        console.log(JSON.stringify({{running, failed}}));
        """
    )
    assert '检索已授权披露' in result['running']
    assert '进行中' in result['running']
    assert '未能完成' in result['failed']


def test_workspace_item_shows_persisted_scope_status_and_favorite_actions():
    """工作台行显示持久化范围/状态，不能只依赖会话标题。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{html: r.renderWorkspaceItem({{
          session_id: 'session-1', run_id: 'run-1', title: '农业银行现金流核验',
          company_codes: ['601288'], industry: '银行业', periods: ['2026-06-30'],
          intent: 'report_fact', status: 'completed', updated_at: '2026-09-17T10:00:00Z',
          favorite: false
        }})}}));
        """
    )
    html = result['html']
    assert '农业银行' in html
    assert 'completed' in html
    assert '收藏' in html
    assert '601288' in html
    assert 'data-research-action="favorite"' in html


def test_research_workspace_has_no_memory_or_decision_controls():
    """已完成研究不得再渲染保存记忆或决策的入口。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const html = r.renderWorkspaceItem({{
          session_id: 'session-1', run_id: 'run-1', title: '现金流核验',
          status: 'completed', updated_at: '2026-09-17T10:00:00Z'
        }});
        console.log(JSON.stringify({{html}}));
        """
    )

    source = CHAT_RENDERING_JS.read_text(encoding="utf-8")
    assert 'data-research-action="save-decision"' not in result["html"]
    assert 'data-research-memory-kind' not in result["html"]
    assert 'data-research-action="save-decision"' not in source
    assert 'data-research-memory-kind' not in source


def test_chat_messages_render_saved_shanghai_timestamps_and_clear_transient_stage():
    source = APP_JS.read_text(encoding="utf-8")

    assert "timeZone: 'Asia/Shanghai'" in source
    assert "function appendMessageTimestamp(parent, value)" in source
    assert "created_at: m.created_at" in source
    assert "function clearTransientStage()" in source
    assert "clearTransientStage();\n    delete chatStreams[key];" in source
    assert "if (stageEl && stageEl.parentNode) stageEl.parentNode.removeChild(stageEl);" in source


def test_user_message_timestamp_is_rendered_as_a_sibling_outside_the_bubble():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function formatChatTimestamp(value) {{');
        const end = src.indexOf('function appendChatElapsed(sel, elapsedSeconds) {{', start);
        function element(tag) {{
          return {{tagName:tag.toUpperCase(), className:'', dataset:{{}}, children:[],
            appendChild(child) {{ this.children.push(child); child.parentNode = this; }},
            set innerHTML(value) {{ this._innerHTML = value; }},
            get innerHTML() {{ return this._innerHTML || ''; }},
            set textContent(value) {{ this._textContent = value; }},
            get textContent() {{ return this._textContent || ''; }}
          }};
        }}
        const box = element('div');
        const sandbox = {{document:{{createElement:element}}, $:() => box,
          window:{{}}, escapeHtml:value => String(value)}};
        vm.createContext(sandbox);
        vm.runInContext(src.slice(start, end) +
          '; appendChatMsg("#chat-history", "user", "问题", "2026-10-16T08:20:00Z");', sandbox);
        const bubble = box.children[0];
        const time = box.children[1];
        console.log(JSON.stringify({{
          topLevelTags:box.children.map(node => node.tagName),
          bubbleClass:bubble.className,
          bubbleChildTags:bubble.children.map(node => node.tagName),
          timeClass:time && time.className,
          timeText:time && time.textContent,
          timeDateTime:time && time.dateTime
        }}));
        """
    )

    assert result["topLevelTags"] == ["DIV", "TIME"]
    assert result["bubbleClass"] == "chat-msg user"
    assert result["bubbleChildTags"] == []
    assert result["timeClass"] == "chat-msg-time"
    assert result["timeText"] == "10/16 16:20"
    assert result["timeDateTime"] == "2026-10-16T08:20:00Z"


def test_assistant_timestamp_is_rendered_after_the_answer_bubble():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function appendAssistantRun(sel, message) {{');
        const end = src.indexOf('// analysis 来源引用', start);
        const wrapper = {{className:'', innerHTML:'', insertAdjacentHTML() {{}}}};
        const box = {{appendChild(node) {{ this.child = node; }}, scrollHeight:0}};
        const empty = () => '';
        const sandbox = {{
          window:{{ChatRendering:{{normalizeAssistantMarkdown:value => value,
            renderScope:empty, renderExecutionSummary:empty, renderInlineMarketFacts:empty,
            renderResearchPlan:empty, renderResearchSteps:empty, renderPolicy:empty,
            renderFactsAndConflicts:empty, renderRunArtifacts:empty, renderVerification:empty,
            renderRunStatus:empty, renderResearchRecovery:empty, renderRunReuseActions:empty}}}},
          $:() => box, renderMarkdown:value => '<p>' + value + '</p>',
          renderChatAnswerMarkdown:value => '<rich>' + value + '</rich>',
          formatChatTimestamp:() => '10/16 16:20', escapeHtml:value => String(value),
          document:{{createElement:() => wrapper}}, appendSupplementSummary:empty,
          researchRunOwners:{{}}, chatSessionId:'fixture-session'
        }};
        vm.createContext(sandbox);
        vm.runInContext(src.slice(start, end) +
          '; appendAssistantRun("#chat-history", {{content:"回答", created_at:"2026-10-16T08:20:00Z", run:{{}}}});', sandbox);
        console.log(JSON.stringify({{html:wrapper.innerHTML}}));
        """
    )

    assert '</div><time class="chat-msg-time" datetime="2026-10-16T08:20:00Z">10/16 16:20</time>' in result["html"]


def test_answer_presentation_renderer_is_used_only_for_chat_assistant_output():
    source = APP_JS.read_text(encoding="utf-8")
    assert "function renderChatAnswerMarkdown(text)" in source
    assert "ChatAnswerPresentation.render(text)" in source
    assert "renderChatAnswerMarkdown(displayed)" in source
    assert "renderChatAnswerMarkdown(st.answerText)" in source
    assert "role === 'user' ? escapeHtml(content) : renderChatAnswerMarkdown(displayed)" in source
    assert "appendQa" in source
    assert "div.innerHTML = role === 'user' ? escapeHtml(content) : renderMarkdown(content);" in source


def test_chat_answer_renderer_falls_back_when_markdown_it_did_not_load():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const source = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = source.indexOf('function renderChatAnswerMarkdown(text) {{');
        const end = source.indexOf('\\n}}\\n', start) + 2;
        let called = false;
        const sandbox = {{
          window: {{ChatAnswerPresentation: {{render() {{ called = true; throw new Error('markdown-it unavailable'); }}}}}},
          renderMarkdown: text => '<safe-fallback>' + text + '</safe-fallback>'
        }};
        vm.createContext(sandbox);
        vm.runInContext(source.slice(start, end), sandbox);
        console.log(JSON.stringify({{html:sandbox.renderChatAnswerMarkdown("answer"), called}}));
        """
    )
    assert result == {"html": "<safe-fallback>answer</safe-fallback>", "called": False}


def test_market_direction_labels_require_computable_structured_facts():
    result = _run_node(
        f"""
        const r=require({json.dumps(str(CHAT_RENDERING_JS))});
        const run={{execution_plan:{{source_mode:'external_market'}},facts:[
          {{source_category:'market',metric:'price',value:10,unit:'元',period:'2026-10-01',company_code:'600000'}},
          {{source_category:'market',metric:'price',value:12,unit:'元',period:'2026-10-02',company_code:'600000'}},
          {{source_category:'market',metric:'price',value:8,unit:'元',period:'2026-10-03',company_code:'600000'}},
          {{source_category:'market',metric:'price',value:0,unit:'元',period:'2026-10-01',company_code:'600001'}},
          {{source_category:'market',metric:'price',value:5,unit:'元',period:'2026-10-02',company_code:'600001'}},
          {{source_category:'market',metric:'price',value:4,unit:'元',period:'2026-10-01',company_code:'600002'}},
          {{source_category:'market',metric:'price',value:4,unit:'元',period:'2026-10-02',company_code:'600002'}}]}};
        const html=r.renderInlineMarketFacts(run);
        console.log(JSON.stringify({{html}}));
        """
    )
    html = result["html"]
    assert "chat-market-direction-up" in html and "上涨" in html
    assert "chat-market-direction-down" in html and "下跌" in html
    assert 'class="chat-market-direction-neutral">无法计算 —</span>' in html
    assert 'class="chat-market-direction-neutral">持平 0.00%</span>' in html
    assert 'class="chat-market-direction-neutral">持平 —' not in html


def test_research_workspace_document_has_no_memory_surface():
    page = (ROOT / "webapp/static/index.html").read_text(encoding="utf-8")
    script = APP_JS.read_text(encoding="utf-8")

    assert "research-memory-panel" not in page
    assert "research-decision-dialog" not in page
    assert "/api/research/memory/" not in script


def test_workspace_item_shows_persisted_evidence_availability_flag():
    """工作台行必须显示由持久化 artifacts 派生的证据可用性，而不是占位文案。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const base = {{
          session_id: 'session-1', run_id: 'run-1', title: '现金流核验',
          company_codes: ['601288'], periods: ['2026-06-30'], status: 'completed',
          updated_at: '2026-09-17T10:00:00Z', favorite: false
        }};
        console.log(JSON.stringify({{
          available: r.renderWorkspaceItem({{...base, evidence_available: true}}),
          unavailable: r.renderWorkspaceItem({{...base, evidence_available: false}})
        }}));
        """
    )

    assert '证据：可用' in result['available']
    assert '证据：暂不可用' in result['unavailable']



def test_quality_renderer_shows_safe_health_and_probe_statuses():
    """质量 UI 显示转义刷新时间和本地命令，绝不回显任意失败原文。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{
          available: r.renderResearchQuality({{
            available: true,
            generated_at: '<img src=x onerror=alert(1)>',
            health: {{passed: true, case_name: 'scope-leak-case'}},
            probe: {{passed: true, failure_prose: 'scope-leak-case'}}
          }}),
          unavailable: r.renderResearchQuality({{available: false}})
        }}));
        """
    )

    assert "健康评测" in result["available"]
    assert "负向探针" in result["available"]
    assert "生成时间：&lt;img src=x onerror=alert(1)&gt;" in result["available"]
    assert "<img src=x onerror=alert(1)>" not in result["available"]
    assert "scope-leak-case" not in result["available"]
    command = (
        "python3 scripts/run_chat_evaluation.py"
        " --fixture tests/fixtures/chat_eval_cases.json"
        " --output data/research_quality_summary.json"
    )
    assert "<code>" + command + "</code>" in result["available"]
    assert "<code>" + command + "</code>" in result["unavailable"]
    assert "尚无本地质量摘要" in result["unavailable"]


def test_refresh_workspace_requires_visible_chat_page_and_workspace_panel():
    """离开聊天页后的异步写入不能刷新隐藏的工作台。"""
    result = _run_node(
        f"""
        const fs = require('fs');
        const vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function researchWorkspacePanelIsVisible() {{');
        const end = src.indexOf('async function loadResearchQuality()', start);
        if (start < 0 || end < 0) throw new Error('refreshResearchWorkspaceIfOpen 未找到');
        const fnSource = src.slice(start, end);

        async function refreshCount(workspaceHidden, chatHidden) {{
          let calls = 0;
          const workspace = {{classList: {{contains: () => workspaceHidden}}}};
          const chatPage = {{classList: {{contains: () => chatHidden}}}};
          const sandbox = {{
            $: (selector) => selector === '#research-workspace' ? workspace :
              (selector === '#page-chat' ? chatPage : null),
            researchWorkspaceFilters: () => ({{status: 'completed'}}),
            loadResearchWorkspace: () => {{ calls += 1; return Promise.resolve(); }},
            Promise,
          }};
          vm.createContext(sandbox);
          vm.runInContext(fnSource, sandbox);
          await sandbox.refreshResearchWorkspaceIfOpen();
          return calls;
        }}

        (async () => console.log(JSON.stringify({{
          visible: await refreshCount(false, false),
          workspaceHidden: await refreshCount(true, false),
          chatHidden: await refreshCount(false, true),
        }})))();
        """
    )

    assert result == {"visible": 1, "workspaceHidden": 0, "chatHidden": 0}



def test_delete_result_and_export_state_are_textual():
    """会话删除和导出状态均以文本表达，不能只用颜色传达。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{
          deleted: r.renderDeleteResult(),
          export: r.renderExportState('partial')
        }}));
        """
    )
    assert '会话已删除' in result['deleted']
    assert '研究记忆' not in result['deleted']
    assert '部分完成' in result['export']


def test_run_reuse_actions_reuse_existing_run_identity_without_new_privileges():
    """编辑重问/分支追问沿用既有 run/session 身份，不新增特权动作。"""
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify({{
          run: r.renderRunReuseActions({{id: 'run-1', status: 'completed'}}),
          legacy: r.renderRunReuseActions({{legacy_evidence_unavailable: true}}),
          missing: r.renderRunReuseActions(null)
        }}));
        """
    )

    assert 'data-chat-action="edit-reask"' in result['run']
    assert 'data-chat-action="branch-followup"' in result['run']
    assert '改写后再问' in result['run'] and '另开会话追问' in result['run']
    assert result['legacy'] == ''
    assert result['missing'] == ''


def test_chat_retry_question_prefers_original_text_and_strips_legacy_timestamp():
    result = _run_node(
        f"""
        const fs = require('fs');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function chatRunQuestion(runBlock) {{');
        const end = src.indexOf('// 「编辑重问」', start);
        const fn = src.slice(start, end);
        const classes = {{contains: name => name === 'chat-msg' || name === 'user'}};
        const stored = {{classList:classes, dataset:{{question:'今日 A 股 <行情>'}}, textContent:'今日 A 股 <行情> 10月16日 09:15'}};
        const storedQuestion = Function('bubble', fn + 'return chatRunQuestion({{previousElementSibling:bubble}});')(stored);
        const copy = {{textContent:'今日 A 股行情 10月16日 09:15', querySelectorAll() {{
          return [{{remove() {{ copy.textContent = '今日 A 股行情'; }}}}];
        }}}};
        const legacy = {{classList:classes, dataset:{{}}, textContent:'带时间戳', cloneNode() {{return copy;}}}};
        const legacyQuestion = Function('bubble', fn + 'return chatRunQuestion({{previousElementSibling:bubble}});')(legacy);
        const time = {{classList:{{contains:name => name === 'chat-msg-time'}}, previousElementSibling:stored}};
        const siblingTimestampQuestion = Function('runBlock', fn + 'return chatRunQuestion(runBlock);')({{previousElementSibling:time}});
        console.log(JSON.stringify({{storedQuestion, legacyQuestion, siblingTimestampQuestion}}));
        """
    )
    assert result['storedQuestion'] == '今日 A 股 <行情>'
    assert result['legacyQuestion'] == '今日 A 股行情'
    assert result['siblingTimestampQuestion'] == '今日 A 股 <行情>'


def test_inline_market_facts_render_daily_and_period_changes_from_saved_facts():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const facts = [
          ['2026-09-29', 28.38], ['2026-09-30', 28.54], ['2026-10-08', 28.90],
          ['2026-10-09', 28.99], ['2026-10-12', 29.38]
        ].map(([period, value]) => ({{
          metric:'price', value, unit:'元/股', period, period_kind:'daily', company_code:'600900',
          source_type:'tool', source_category:'market', verification:'reference', as_of:'2026-10-12'
        }}));
        const html = r.renderInlineMarketFacts({{
          intent_decision:{{intent:'realtime_market'}},
          execution_plan:{{source_mode:'external_market', market_window:{{label:'近5交易日'}}}},
          scope:{{companies:[{{code:'600900', name:'长江电力'}}]}}, facts
        }});
        console.log(JSON.stringify(html));
        """
    )
    assert 'chat-inline-market' in result
    assert '近5交易日' in result
    assert '2026-09-29' in result and '2026-10-12' in result
    assert '28.38' in result and '29.38' in result
    assert '+0.56%' in result and '+1.26%' in result and '+1.35%' in result
    assert '+3.52%' in result
    assert '长江电力（600900）' in result


def test_daily_market_recap_renders_single_day_index_and_verified_market_summary_rows():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const fact = (metric, value, unit, code, period) => ({{metric, value, unit, period,
          period_kind:'daily', company_code:code, source_type:'tool', source_category:'market',
          verification:'reference', as_of:'2026-10-15T15:05:00+08:00'}});
        const facts = [
          fact('index_close', 3900, '点', 'sh000001', '2026-10-15'),
          fact('index_close', 3880, '点', 'sh000001', '2026-10-14'),
          fact('index_close', 3716.28, '点', 'sz399001', '2026-10-15'),
          fact('index_close', 3707.48, '点', 'sz399001', '2026-10-14'),
          fact('market_advancing_count', 3000, '家', 'ALL_A', '2026-10-15'),
          fact('market_declining_count', 1800, '家', 'ALL_A', '2026-10-15'),
          fact('market_unchanged_count', 200, '家', 'ALL_A', '2026-10-15'),
          fact('market_limit_up_count', 36, '家', 'ALL_A', '2026-10-15'),
          fact('market_limit_down_count', 26, '家', 'ALL_A', '2026-10-15'),
          fact('market_volume_ratio', 1.25, '倍', 'ALL_A', '2026-10-15'),
          fact('market_total_turnover', 85000, '亿元', 'ALL_A', '2026-10-15'),
          fact('market_classified_security_count', 5568, '只', 'ALL_A', '2026-10-15'),
          fact('market_volume_sample_count', 5567, '只', 'ALL_A', '2026-10-15'),
          fact('market_turnover_sample_count', 5567, '只', 'ALL_A', '2026-10-15'),
          fact('market_volume_ratio_sample_count', 5000, '只', 'ALL_A', '2026-10-15'),
          fact('market_volume_ratio_active_count', 5100, '只', 'ALL_A', '2026-10-15'),
          fact('market_volume_ratio_coverage', 98.04, '百分比', 'ALL_A', '2026-10-15')
        ];
        const html = r.renderInlineMarketFacts({{
          execution_plan:{{source_mode:'market_recap', market_window:{{label:'今日'}}}}, facts,
          tool_artifacts:[{{provider:'akshare', tool_name:'a_share_market_snapshot', status:'success', as_of:'2026-10-15T15:05:00+08:00', result_summary:'来源涨停池 36 家、跌停池 26 家'}}]
        }});
        console.log(JSON.stringify(html));
        """
    )
    assert '<table' in result and '<th scope="col">指标</th>' in result
    assert '较上一交易日' in result
    assert '上证指数' in result and '20' in result and '+0.52%' in result
    assert '8.8 点' in result and '8.80000000000018' not in result
    assert '上涨家数' in result and '3,000' in result
    assert '涨停家数' in result and '跌停家数' in result
    assert '加权量比' in result and '1.25' in result
    assert '量比有效样本数' in result and '5,000 只' in result
    assert '已分类证券数' in result and '5,568 只' in result
    assert '成交量样本数' in result and '5,567 只' in result
    assert '成交额样本数' in result and '5,567 只' in result
    assert '98.04 %' in result and '98.04 百分比' not in result
    assert '有成交股票数' in result and '5,100 只' in result
    assert '来源涨停池 36 家、跌停池 26 家' not in result


def test_single_day_index_close_fact_renders_a_table_without_inventing_change():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        console.log(JSON.stringify(r.renderInlineMarketFacts({{
          execution_plan:{{source_mode:'external_market', market_window:{{label:'今日'}}}},
          facts:[{{metric:'index_close', value:3900, unit:'点', period:'2026-10-15',
            period_kind:'daily', company_code:'sh000001', source_category:'market'}}]
        }})));
        """
    )
    assert '<table' in result
    assert '上证指数' in result
    assert '—' in result


def test_inline_market_facts_do_not_infer_across_conflicts_and_expand_long_windows():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const base = {{intent_decision:{{intent:'realtime_market'}}, facts:[]}};
        const fact = (period, value) => ({{metric:'price', value, unit:'元/股', period,
          company_code:'600900', source_category:'market'}});
        const conflict = r.renderInlineMarketFacts({{...base, facts:[fact('2026-01-01',10), fact('2026-01-01',11)]}});
        const single = r.renderInlineMarketFacts({{...base, facts:[fact('2026-01-01',10)]}});
        const mixedObjects = r.renderInlineMarketFacts({{...base, facts:[
          fact('2026-01-01',10), {{...fact('2026-01-02',20), company_code:'000001'}}
        ]}});
        const nonMarket = r.renderInlineMarketFacts({{intent_decision:{{intent:'report_fact'}}, facts:[
          fact('2026-01-01',10), fact('2026-01-02',20)
        ]}});
        const longFacts = Array.from({{length:21}}, (_, i) => {{
          const day = String(i + 1).padStart(2, '0');
          return fact('2026-01-' + day, 10 + i);
        }});
        const long = r.renderInlineMarketFacts({{...base, facts:longFacts}});
        console.log(JSON.stringify({{conflict, single, mixedObjects, nonMarket, long}}));
        """
    )
    assert result['conflict'] == ''
    assert result['single'] == ''
    assert result['mixedObjects'] == ''
    assert result['nonMarket'] == ''
    assert '展开剩余 1 条' in result['long']


def test_append_assistant_run_places_market_table_inside_answer_bubble():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function appendAssistantRun(sel, message) {{');
        const end = src.indexOf('// analysis 来源引用', start);
        const wrapper = {{className:'', innerHTML:'', insertAdjacentHTML() {{}}}};
        const events = [];
        const box = {{appendChild(node) {{ this.child = node; events.push('append'); }}, scrollHeight:0}};
        const empty = () => '';
        const sandbox = {{
          window:{{ChatMarketCharts:{{mount(container) {{ events.push(box.child === container ? 'mount-after-append' : 'mount-before-append'); }}}}, ChatRendering:{{
            normalizeAssistantMarkdown:value => value, renderScope:empty, renderExecutionSummary:empty,
            renderInlineMarketFacts:() => '<section class="chat-inline-market">逐日行情</section>',
            renderResearchPlan:empty, renderResearchSteps:empty, renderPolicy:empty,
            renderFactsAndConflicts:empty, renderRunArtifacts:empty, renderVerification:empty,
            renderRunStatus:empty, renderResearchRecovery:empty, renderRunReuseActions:empty
          }}}},
          $:() => box, renderMarkdown:value => '<p>' + value + '</p>',
          renderChatAnswerMarkdown:value => '<rich>' + value + '</rich>',
          formatChatTimestamp:() => '', escapeHtml:value => String(value),
          document:{{createElement:() => wrapper}}, appendSupplementSummary:empty,
          researchRunOwners:{{}}, chatSessionId:'fixture-session'
        }};
        vm.createContext(sandbox);
        vm.runInContext(src.slice(start, end) + '; appendAssistantRun("#chat-history", {{content:"短期结论", run:{{}}}});', sandbox);
        console.log(JSON.stringify({{html:wrapper.innerHTML, events}}));
        """
    )
    assert '<rich>短期结论</rich></div><section class="chat-inline-market">逐日行情</section>' in result['html']
    assert result['events'] == ['append', 'mount-after-append']


def test_market_index_chart_data_aligns_four_indices_and_normalizes_to_common_start():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const facts = [
          ['sh000001','上证指数',[3000,3060,3030]],
          ['sz399001','深证成指',[10000,10100,9900]],
          ['sz399006','创业板指',[2000,1980,2100]],
          ['sh000688','科创50指数',[1000,1050,1025]]
        ].flatMap(([code, _name, closes]) => closes.map((value, i) => ({{
          metric:'index_close', value, unit:'点', period:['2026-01-05','2026-01-06','2026-01-07'][i],
          period_kind:'daily', entity_scope:'index', company_code:code, source_type:'tool', source_category:'market',
          verification:'reference', as_of:'2026-01-07'
        }})));
        const run = {{execution_plan:{{source_mode:'market_recap'}}, facts}};
        const available = typeof r.marketIndexChartData === 'function';
        console.log(JSON.stringify({{available, data:available ? r.marketIndexChartData(run) : null}}));
        """
    )
    assert result['available'] is True
    data = result['data']
    assert data['periods'] == ['2026-01-05', '2026-01-06', '2026-01-07']
    assert [series['code'] for series in data['series']] == [
        'sh000001', 'sz399001', 'sz399006', 'sh000688'
    ]
    assert data['series'][0]['label'].startswith('上证指数')
    assert data['series'][0]['closeValues'] == [3000, 3060, 3030]
    assert data['series'][0]['changePctValues'] == pytest.approx([0, 2, 1])
    assert data['series'][1]['changePctValues'] == pytest.approx([0, 1, -1])


def test_market_index_chart_data_excludes_conflicting_or_unaligned_facts():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const fact = (code, period, value, extra={{}}) => ({{
          metric:'index_close', value, unit:'点', period, period_kind:'daily', company_code:code,
          source_type:'tool', source_category:'market', verification:'reference', entity_scope:'index', as_of:'2026-01-06', ...extra
        }});
        const daily = [
          fact('sh000001','2026-01-05',3000), fact('sh000001','2026-01-05',3001), fact('sh000001','2026-01-06',3030),
          fact('sz399001','2026-01-05',10000), fact('sz399001','2026-01-06',10100),
          fact('sz399006','2026-01-05',2000), fact('sz399006','2026-01-06',2200),
          fact('badcode','2026-01-05',100), fact('badcode','2026-01-06',110),
          fact('sh000688','2026-01-05',1000,{{source_category:'web'}}),
          fact('sh000688','2026-01-06',1050,{{source_category:'web'}})
        ];
        const conflictRun = {{execution_plan:{{source_mode:'market_recap'}}, facts:daily}};
        const mixedRun = {{execution_plan:{{source_mode:'market_recap'}}, facts:[
          fact('sh000001','2026-01-05',3000), fact('sh000001','2026-01-06',3030),
          fact('sz399001','2026-01-05',10000), fact('sz399001','2026-01-06',10100),
          fact('sz399006','2026-01-05',2000,{{period_kind:'weekly'}}),
          fact('sz399006','2026-01-06',2200,{{period_kind:'weekly'}})
        ]}};
        const oneIndex = {{execution_plan:{{source_mode:'market_recap'}}, facts:[
          fact('sh000001','2026-01-05',3000), fact('sh000001','2026-01-06',3030)
        ]}};
        const oneSharedDate = {{execution_plan:{{source_mode:'market_recap'}}, facts:[
          fact('sh000001','2026-01-05',3000), fact('sh000001','2026-01-06',3030),
          fact('sz399001','2026-01-06',10100), fact('sz399001','2026-01-07',10200)
        ]}};
        const nonMarket = {{execution_plan:{{source_mode:'general_web'}}, facts:daily}};
        const available = typeof r.marketIndexChartData === 'function';
        const data = available ? r.marketIndexChartData(conflictRun) : null;
        console.log(JSON.stringify({{available, data, mixed:available ? r.marketIndexChartData(mixedRun) : null,
          oneIndex:available ? r.marketIndexChartData(oneIndex) : null,
          oneSharedDate:available ? r.marketIndexChartData(oneSharedDate) : null,
          nonMarket:available ? r.marketIndexChartData(nonMarket) : null}}));
        """
    )
    assert result['available'] is True
    assert [series['code'] for series in result['data']['series']] == ['sz399001', 'sz399006']
    assert result['data']['periods'] == ['2026-01-05', '2026-01-06']
    assert result['mixed'] is None
    assert result['oneIndex'] is None
    assert result['oneSharedDate'] is None
    assert result['nonMarket'] is None


def test_render_inline_market_facts_places_accessible_index_chart_before_point_tables():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const facts = ['sh000001','sz399001'].flatMap((code, index) => [
          {{metric:'index_close', value:index ? 10000 : 3000, unit:'点', period:'2026-01-05', period_kind:'daily', entity_scope:'index', company_code:code, source_type:'tool', source_category:'market', verification:'reference'}},
          {{metric:'index_close', value:index ? 10100 : 3030, unit:'点', period:'2026-01-06', period_kind:'daily', entity_scope:'index', company_code:code, source_type:'tool', source_category:'market', verification:'reference'}}
        ]);
        const run = {{execution_plan:{{source_mode:'market_recap', market_window:{{label:'近5交易日'}}}}, facts}};
        const html = r.renderInlineMarketFacts(run);
        const oneIndex = r.renderInlineMarketFacts({{execution_plan:run.execution_plan, facts:facts.filter(f => f.company_code === 'sh000001')}});
        console.log(JSON.stringify({{html, oneIndex}}));
        """
    )
    html = result['html']
    assert '<figure class="chat-market-chart"' in html
    assert 'data-chat-market-chart' in html
    assert '上证指数' in html and '深证成指' in html
    assert '共同基准点' in html and '0%' in html
    assert html.index('<figure class="chat-market-chart"') < html.index('chat-inline-market-object')
    assert 'chat-inline-market-object' in result['oneIndex']
    assert 'data-chat-market-chart' not in result['oneIndex']


def test_individual_stock_chart_uses_raw_close_prices_and_rejects_unqualified_series():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const fact = (period, value, extra={{}}) => ({{
          metric:'price', value, unit:'元/股', period, period_kind:'daily', entity_scope:'security',
          company_code:'600900', source_type:'tool', source_category:'market', verification:'reference',
          ...extra
        }});
        const facts = [fact('2026-01-07',11), fact('2026-01-05',10), fact('2026-01-06',10.5)];
        const run = {{execution_plan:{{source_mode:'external_market', market_window:{{label:'近3日'}}}},
          scope:{{companies:[{{code:'600900',name:'长江电力'}}]}}, facts}};
        const available = typeof r.marketChartData === 'function';
        const data = available ? r.marketChartData(run) : null;
        const html = r.renderInlineMarketFacts(run);
        const single = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10)]}}) : null;
        const conflict = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10), fact('2026-01-05',11), fact('2026-01-06',12)]}}) : null;
        const mixed = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10), fact('2026-01-06',11,{{period_kind:'weekly'}})]}}) : null;
        const badDate = available ? r.marketChartData({{...run, facts:[fact('2026-02-30',10), fact('2026-03-01',11)]}}) : null;
        const wrongScope = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10,{{entity_scope:'index'}}), fact('2026-01-06',11,{{entity_scope:'index'}})]}}) : null;
        const scopeMismatch = available ? r.marketChartData({{...run, scope:{{companies:[{{code:'601288',name:'农业银行'}}]}}}}) : null;
        const weekly = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10,{{period_kind:'weekly'}}), fact('2026-01-12',12,{{period_kind:'weekly'}})]}}) : null;
        const monthly = available ? r.marketChartData({{...run, facts:[fact('2026-01-01',10,{{period_kind:'monthly'}}), fact('2026-02-01',12,{{period_kind:'monthly'}})]}}) : null;
        const duplicate = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10), fact('2026-01-05',10), fact('2026-01-06',11)]}}) : null;
        const invalidValue = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',0), fact('2026-01-06',11)]}}) : null;
        const badSource = available ? r.marketChartData({{...run, facts:[fact('2026-01-05',10,{{source_type:'pdf'}}), fact('2026-01-06',11,{{source_type:'pdf'}})]}}) : null;
        console.log(JSON.stringify({{available, data, html, single, conflict, mixed, badDate, wrongScope, scopeMismatch, weekly, monthly, duplicate, invalidValue, badSource}}));
        """
    )
    assert result['available'] is True
    assert result['data']['mode'] == 'stock_price'
    assert result['data']['periods'] == ['2026-01-05', '2026-01-06', '2026-01-07']
    assert result['data']['series'][0]['closeValues'] == [10, 10.5, 11]
    assert result['data']['series'][0]['changePctValues'] == pytest.approx([0, 5, 10])
    assert result['single'] is None and result['conflict'] is None
    assert result['mixed'] is None and result['badDate'] is None and result['wrongScope'] is None
    assert result['scopeMismatch'] is None
    assert result['weekly']['periodKind'] == 'weekly'
    assert result['monthly']['periodKind'] == 'monthly'
    assert result['duplicate']['periods'] == ['2026-01-05', '2026-01-06']
    assert result['invalidValue'] is None and result['badSource'] is None
    assert 'aria-label="长江电力收盘价折线图"' in result['html']
    assert '个股收盘价' in result['html']
    assert 'data-chat-market-chart' in result['html']
    assert result['html'].index('<figure class="chat-market-chart"') < result['html'].index('chat-inline-market-object')


def test_clear_chat_history_destroys_market_charts_before_clearing_dom():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('function clearChatHistory() {{');
        const end = src.indexOf('async function deleteSelectedChatSessions', start);
        const events = [];
        const box = {{set innerHTML(value) {{ if (value === '') events.push('clear'); }}}};
        const sandbox = {{window:{{ChatMarketCharts:{{destroyAll() {{ events.push('destroy'); }}}}}}, $:() => box}};
        vm.createContext(sandbox);
        if (start < 0 || end < 0) {{ console.log(JSON.stringify({{available:false, events}})); }}
        else {{
          vm.runInContext(src.slice(start, end) + '; clearChatHistory();', sandbox);
          console.log(JSON.stringify({{available:true, events}}));
        }}
        """
    )
    assert result['available'] is True
    assert result['events'] == ['destroy', 'clear']


def test_bulk_session_delete_batches_requests_within_server_limit():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('async function deleteSelectedChatSessions()');
        const end = src.indexOf('async function renameChatSession', start);
        const ids = Array.from({{length:205}}, (_, i) => 'session-' + i);
        const calls = [], alerts = [];
        const sandbox = {{
          chatSessionDeleteProgress: null, renderChatSessionList: () => {{}}, updateChatSessionDeleteUI: () => {{}},
          selectedChatSessionIds: new Set(ids), chatStreams: {{}}, chatSessionId: 'not-selected',
          confirm: () => true, clearChatHistory: () => {{}}, loadChatSessions: async () => {{}},
          alert: message => alerts.push(message),
          fetch: async (_url, options) => {{
            const sessionIds = JSON.parse(options.body).session_ids;
            calls.push(sessionIds.length);
            const ok = sessionIds.length <= 100;
            return {{ok, status: ok ? 200 : 422,
              json: async () => ({{deleted_session_ids: sessionIds, missing_session_ids: []}})}};
          }}
        }};
        (async () => {{
          if (start < 0 || end < 0) {{ console.log(JSON.stringify({{available:false}})); return; }}
          vm.createContext(sandbox);
          vm.runInContext(src.slice(start, end), sandbox);
          await sandbox.deleteSelectedChatSessions();
          console.log(JSON.stringify({{available:true, calls, alerts}}));
        }})().catch(error => {{ console.error(error); process.exitCode = 1; }});
        """
    )
    assert result == {"available": True, "calls": [100, 100, 5], "alerts": ["已删除 205 个会话。"]}


def test_bulk_session_delete_preserves_retryable_ids_after_partial_failure():
    result = _run_node(
        f"""
        const fs = require('fs'), vm = require('vm');
        const src = fs.readFileSync({json.dumps(str(APP_JS))}, 'utf8');
        const start = src.indexOf('async function deleteSelectedChatSessions()');
        const end = src.indexOf('async function renameChatSession', start);
        const ids = Array.from({{length:205}}, (_, i) => 'session-' + i);
        const calls = [], alerts = [];
        let clearCount = 0, reloadCount = 0, cancelCount = 0;
        const sandbox = {{
          chatSessionDeleteProgress: null, renderChatSessionList: () => {{}}, updateChatSessionDeleteUI: () => {{}},
          selectedChatSessionIds: new Set(ids), chatSessionId: ids[0],
          chatStreams: {{[ids[0]]: {{reader: {{cancel: () => {{ cancelCount++; return Promise.resolve(); }}}}}}}},
          confirm: () => true, clearChatHistory: () => {{ clearCount++; }},
          loadChatSessions: async () => {{ reloadCount++; }}, alert: message => alerts.push(message),
          fetch: async (_url, options) => {{
            const sessionIds = JSON.parse(options.body).session_ids;
            calls.push(sessionIds.length);
            const ok = calls.length === 1;
            return {{ok, status: ok ? 200 : 500,
              json: async () => ({{deleted_session_ids: sessionIds, missing_session_ids: []}})}};
          }}
        }};
        (async () => {{
          vm.createContext(sandbox);
          vm.runInContext(src.slice(start, end), sandbox);
          await sandbox.deleteSelectedChatSessions();
          console.log(JSON.stringify({{
            calls, alerts, remaining: sandbox.selectedChatSessionIds.size,
            current: sandbox.chatSessionId, clearCount, reloadCount, cancelCount
          }}));
        }})().catch(error => {{ console.error(error); process.exitCode = 1; }});
        """
    )
    assert result == {
        "calls": [100, 100],
        "alerts": ["已删除 100 个会话；剩余 105 个未处理。批量删除失败：HTTP 500"],
        "remaining": 105,
        "current": None,
        "clearCount": 1,
        "reloadCount": 1,
        "cancelCount": 1,
    }


def test_chat_user_facing_copy_avoids_internal_terms_and_names_actions_clearly():
    result = _run_node(
        f"""
        const r = require({json.dumps(str(CHAT_RENDERING_JS))});
        const facts = r.renderFactsAndConflicts({{facts:[{{metric:'revenue', value:100, unit:'亿元', source_type:'pdf'}}],
          conflicts:[{{reason:'数值有差异', facts:[{{source_type:'pdf'}}, {{source_type:'tool'}}]}}]}});
        const verification = r.renderVerification({{status:'partial'}});
        const summary = r.renderExecutionSummary({{execution_plan:{{source_mode:'general_web', steps:[
          {{kind:'web_search'}}, {{kind:'answer'}}]}}, source_summary:{{local_pdf:'未使用'}}}});
        const artifacts = r.renderRunArtifacts({{tool_artifacts:[{{provider:'stock-data-mcp',
          tool_name:'get_financial_metrics', status:'success', as_of:'2026-10-12'}}]}});
        console.log(JSON.stringify({{
          policy:r.renderPolicy({{intent:'research_task'}}), facts, verification, summary, artifacts,
          toolStarted:r.chatToolActivity('get_financial_metrics','started'),
          toolDone:r.chatToolActivity('get_financial_metrics','completed'),
          toolFailed:r.chatToolActivity('get_financial_metrics','failed'),
          stepStarted:r.executionStepMessage('market_indices','started'),
          stepFailed:r.executionStepMessage('market_indices','failed'),
          actions:r.renderRunReuseActions({{id:'run-1'}})
        }}));
        """
    )
    assert result['policy'] == ''
    assert '营业收入' in result['facts'] and 'revenue' not in result['facts']
    assert '数据口径或时间不一致' in result['facts'] and '外部数据' in result['facts']
    assert '部分数据来自外部来源' in result['verification']
    assert '本次参考资料：网页资料、综合分析' in result['summary']
    assert '未查询本地财报' in result['summary'] and '仅模型' not in result['summary']
    assert '股票数据服务' in result['artifacts'] and 'MCP' not in result['artifacts']
    assert 'get_financial_metrics' not in result['artifacts']
    assert result['toolStarted'] == '正在查询财务指标…'
    assert result['toolDone'] == '已获取财务指标'
    assert result['toolFailed'] == '暂时无法获取财务指标'
    assert result['stepStarted'] == '正在查询 A 股指数行情…'
    assert result['stepFailed'] == '暂时无法获取 A 股指数行情'
    assert '改写后再问' in result['actions'] and '另开会话追问' in result['actions']


@pytest.mark.parametrize("focus", [None, {"code": "600690", "period": "2025-12-31"}])
def test_empty_history_load_does_not_create_a_replacement_session(focus):
    result = _run_node(
        f"""
        const fs=require('fs'),vm=require('vm');
        const src=fs.readFileSync({json.dumps(str(APP_JS))},'utf8');
        const start=src.indexOf('async function loadChatSessions()');
        const end=src.indexOf('function updateChatSessionIdentity()',start);
        const calls=[];
        const sandbox={{chatSessions:[],chatSessionId:null,STATE:{{chatFocusReport:{json.dumps(focus)}}},
          renderChatSessionList:()=>{{}},openChatSession:async()=>{{}},
          newChatSession:()=>calls.push('create-session'),
          fetch:async()=>({{ok:true,json:async()=>({{sessions:[]}})}})}};
        vm.createContext(sandbox);vm.runInContext(src.slice(start,end),sandbox);
        (async()=>{{await sandbox.loadChatSessions();await sandbox.loadChatSessions();
          console.log(JSON.stringify({{calls,session:sandbox.chatSessionId}}));}})();
        """
    )
    assert result == {'calls': [], 'session': None}


def test_bulk_delete_ignores_double_click_and_shows_progress_through_all_batches():
    result = _run_node(
        f"""
        const fs=require('fs'),vm=require('vm');
        const src=fs.readFileSync({json.dumps(str(APP_JS))},'utf8');
        const start=src.indexOf('async function deleteSelectedChatSessions()');
        const end=src.indexOf('async function renameChatSession',start);
        const ids=Array.from({{length:205}},(_,i)=>'session-'+i);
        let release;const gate=new Promise(resolve=>release=resolve);
        const calls=[],states=[];
        const sandbox={{chatSessionDeleteProgress:null,selectedChatSessionIds:new Set(ids),
          chatSessionId:null,chatStreams:{{}},confirm:()=>true,alert:()=>{{}},clearChatHistory:()=>{{}},
          loadChatSessions:async()=>{{}},
          updateChatSessionDeleteUI:()=>states.push(sandbox.chatSessionDeleteProgress? sandbox.chatSessionDeleteProgress.done:null),
          fetch:async(_url,options)=>{{const part=JSON.parse(options.body).session_ids;calls.push(part.length);
            if(calls.length===1)await gate;
            return {{ok:true,json:async()=>({{deleted_session_ids:part,missing_session_ids:[]}})}};}}
        }};
        vm.createContext(sandbox);vm.runInContext(src.slice(start,end),sandbox);
        (async()=>{{const first=sandbox.deleteSelectedChatSessions();await sandbox.deleteSelectedChatSessions();
          release();await first;
          console.log(JSON.stringify({{calls,states,selected:sandbox.selectedChatSessionIds.size,busy:sandbox.chatSessionDeleteProgress}}));}})()
          .catch(error=>{{console.error(error);process.exitCode=1;}});
        """
    )
    assert result == {'calls': [100, 100, 5], 'states': [0, 100, 200, 205, None], 'selected': 0, 'busy': None}


def test_session_manage_toolbar_names_all_205_sessions_without_truncating_selection():
    result = _run_node(
        f"""
        const fs=require('fs'),vm=require('vm');
        const src=fs.readFileSync({json.dumps(str(APP_JS))},'utf8');
        const start=src.indexOf('function renderChatSessionList()');
        const end=src.indexOf('function bindChatSessionList()',start);
        const ids=Array.from({{length:205}},(_,i)=>'session-'+i);
        const box={{innerHTML:''}};
        const sandbox={{updateChatSessionIdentity:()=>{{}},$:()=>box,
          chatSessionManageMode:true,chatSessionDeleteProgress:null,chatSessionId:null,
          chatSessions:ids.map(id=>({{id,title:id,message_count:0}})),selectedChatSessionIds:new Set(ids),
          escapeHtml:value=>value}};
        vm.createContext(sandbox);vm.runInContext(src.slice(start,end),sandbox);
        sandbox.renderChatSessionList();
        console.log(JSON.stringify({{label:box.innerHTML.includes('全选全部 205 个'),
          action:box.innerHTML.includes('删除全部（205）'),
          checked:(box.innerHTML.match(/ checked/g)||[]).length}}));
        """
    )
    assert result == {'label': True, 'action': True, 'checked': 206}


def test_explicit_new_session_refreshes_list_so_it_is_not_invisible_to_select_all():
    result = _run_node(
        f"""
        const fs=require('fs'),vm=require('vm');
        const src=fs.readFileSync({json.dumps(str(APP_JS))},'utf8');
        const start=src.indexOf('function newChatSession()');
        const end=src.indexOf('function scrollChatToBottom()',start);
        let refresh=0;
        const sandbox={{chatSessionId:null,chatSessions:[],clearChatHistory:()=>{{}},
          renderChatSessionList:()=>{{}},updateChatSendBtn:()=>{{}},$:()=>null,
          fetch:async()=>({{ok:true,json:async()=>({{session_id:'new-session'}})}}),
          loadChatSessions:async()=>{{refresh++;sandbox.chatSessions=[{{id:'new-session',message_count:0}}];}}}};
        vm.createContext(sandbox);vm.runInContext(src.slice(start,end),sandbox);
        sandbox.newChatSession();
        setImmediate(()=>console.log(JSON.stringify({{refresh,ids:sandbox.chatSessions.map(s=>s.id)}})));
        """
    )
    assert result == {'refresh': 1, 'ids': ['new-session']}
