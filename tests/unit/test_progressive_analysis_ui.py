"""渐进式财报分析前端契约测试。"""

import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from financial_report_fetcher.analysis_result import (
    AnalysisDocument,
    EvidenceReference,
    EvidenceSummary,
    QuickConclusion,
    QuickResult,
)
from financial_report_fetcher.evidence.models import (
    EntityScope,
    SourceLocator,
    SourceType,
    VerificationState,
)


ROOT = Path(__file__).resolve().parents[2]
INDEX = ROOT / "webapp" / "static" / "index.html"
WORKFLOW_JS = ROOT / "webapp" / "static" / "analysis_workflow.js"
NODE = shutil.which("node")


class _MarkupParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.nodes = []

    def handle_starttag(self, tag, attrs):
        self.nodes.append((tag, dict(attrs)))


def _nodes():
    parser = _MarkupParser()
    parser.feed(INDEX.read_text(encoding="utf-8"))
    return parser.nodes


def _run_node(source: str) -> dict:
    if NODE is None:
        pytest.skip("渐进式前端测试需要 Node.js")
    completed = subprocess.run(
        [NODE, "-e", source], cwd=ROOT, check=True, capture_output=True, text=True
    )
    return json.loads(completed.stdout)


def test_progressive_analysis_places_quick_result_before_dynamic_topics():
    nodes = _nodes()
    status = next(attrs for _, attrs in nodes if attrs.get("id") == "analysis-background-status")
    quick_index = next(i for i, (_, attrs) in enumerate(nodes) if attrs.get("data-analysis-tab") == "quick")
    topics_index = next(i for i, (_, attrs) in enumerate(nodes) if attrs.get("id") == "analysis-dynamic-tabs")

    assert status["role"] == "status"
    assert status["aria-live"] == "polite"
    assert status["aria-atomic"] == "true"
    assert quick_index < topics_index


def test_partial_analysis_explains_ocr_pages_without_exposing_raw_errors():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const state = {{stage: 'partial', errors: [
          {{stage:'ocr', item_id:'12', code:'OCR_NO_CONTENT', message:'秘密路径'}},
          {{stage:'ocr', item_id:'3', code:'OCR_PAGE_FAILED', message:'<script>泄露</script>'}},
          {{stage:'ocr', item_id:'18', code:'OCR_VISUAL_PAGE_LIMIT'}},
          {{stage:'ocr', item_id:'19', code:'OCR_TIMEOUT_SKIPPED'}},
          {{stage:'ocr', item_id:'20', code:'OCR_LOW_CONFIDENCE'}},
          {{stage:'ocr', item_id:'<img>', code:'OCR_PAGE_FAILED'}}
        ], sections: [], quick: {{conclusions: []}}}};
        const html = workflow.renderProgressiveAnalysis(state);
        const done = workflow.renderProgressiveAnalysis({{stage:'completed', errors:[], sections:[]}});
        console.log(JSON.stringify({{html, done}}));
        """
    )
    assert "部分完成" in result["html"]
    assert "第 3、12、18、19、20 页" in result["html"]
    assert "未完成识别" in result["html"]
    assert "秘密路径" not in result["html"] and "<img>" not in result["html"]
    assert "部分完成" not in result["done"]


def test_structured_evidence_is_visible_with_source_and_period_basis():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          stage:'completed', quick: {{conclusions: [{{claim:'单季度收入100元', evidence_ids:['e1','e2']}}]}},
          evidence_catalog: {{
            e1: {{source_type:'structured', period:'2025-12-31', period_basis:'single_quarter', source_locator:{{provider:'tushare',section:'income',record_id:'income:600900.SH:20251231:2'}}}},
            e2: {{source_type:'structured', period:'2025-12-31', source_locator:{{provider:'akshare'}}}}
          }}, sections:[]
        }});
        console.log(JSON.stringify({{html}}));
        """
    )
    assert "Tushare" in result["html"] and "单季度" in result["html"]
    assert "AKShare" in result["html"] and "期间待核" in result["html"]


def test_legacy_source_without_validated_period_metadata_is_not_guessed():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'completed',sections:[],
        quick:{{conclusions:[{{claim:'收入',evidence_ids:['e']}}]}},
        evidence_catalog:{{e:{{source_type:'structured',period:'2025-12-31',
          source_locator:{{provider:'tushare',section:'income',record_id:'income:600519.SH:20251231:2'}}}}}}}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "期间待核" in result["html"] and "单季度" not in result["html"]


def test_reconstructed_ocr_evidence_shows_escaped_source_fragments():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'completed',sections:[],
        quick:{{conclusions:[{{claim:'本期营业总收入100元',evidence_ids:['row']}}]}},
        evidence_catalog:{{
          row:{{source_type:'ocr_table',fact_name:'revenue',origin_evidence_ids:['title','value','unit'],source_locator:{{page:2}}}},
          title:{{source_type:'ocr_text',excerpt:'合并利润表',source_locator:{{page:2}}}},
          value:{{source_type:'ocr_table',excerpt:'<script>100</script>',source_locator:{{page:2}}}}
        }}
      }});
      console.log(JSON.stringify({{html}}));
    """)
    assert 'data-evidence-page="2"' in result["html"] and "OCR 第 2 页" in result["html"]
    assert "合并利润表" in result["html"]
    assert "&lt;script&gt;100&lt;/script&gt;" in result["html"] and "<script>" not in result["html"]


def test_partial_report_explains_missing_local_ocr():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{stage:'partial', sections:[],
          errors:[{{stage:'ocr',code:'OCR_UNAVAILABLE',item_id:'60'}}]}});
        console.log(JSON.stringify({{html}}));
        """
    )
    assert "OCR 未安装或不可用" in result["html"]
    assert "第 60 页未完成识别" in result["html"]


def test_partial_report_explains_structured_source_failure():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial', sections:[],
        errors:[{{stage:'structured',code:'STRUCTURED_SOURCE_FAILED',item_id:'other',message:'私密错误'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "结构化财务数据部分不可用" in result["html"]
    assert "私密错误" not in result["html"]


def test_pdf_extraction_failure_is_visible_with_structured_results():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial',sections:[],
        errors:[{{stage:'pdf',code:'PDF_EXTRACTION_FAILED'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "PDF 内容未能读取" in result["html"]


def test_old_historical_report_explains_need_for_financial_recheck():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'completed',sections:[],needs_financial_recheck:true}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "历史报告未应用最新财务核验规则" in result["html"]
    assert "重新分析" in result["html"]


def test_fast_result_shows_source_failure_while_details_continue():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const state = workflow.applyAnalysisEvent({{stage:'fast_processing'}}, {{id:1,type:'quick.ready',
        payload:{{quick:{{conclusions:[]}},errors:[{{stage:'structured',code:'STRUCTURED_SOURCE_FAILED'}}]}}}});
      const html = workflow.renderProgressiveAnalysis(state);
      console.log(JSON.stringify({{html, errors:state.errors}}));
    """)
    assert result["errors"][0]["code"] == "STRUCTURED_SOURCE_FAILED"
    assert "结构化财务数据部分不可用" in result["html"]
    assert "分析进行中" in result["html"]


def test_partial_report_distinguishes_empty_structured_data_from_failure():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial', sections:[],
        errors:[{{stage:'structured',code:'STRUCTURED_NO_DATA'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "未取得结构化财务数据" in result["html"]
    assert "结构化财务数据部分不可用" not in result["html"]


def test_partial_report_explains_evidence_conflicts():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial', sections:[],
        errors:[{{stage:'evidence',code:'EVIDENCE_CONFLICT'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "部分数据来源存在冲突" in result["html"]


def test_partial_report_explains_incomplete_detailed_analysis():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial', sections:[],
        errors:[{{stage:'deep_processing',code:'theme_planning_failed'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "详细分析未完成" in result["html"]


def test_theme_planning_failure_is_visible_while_ocr_continues():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const state = workflow.applyAnalysisEvent({{stage:'deep_processing'}}, {{id:1,type:'job.stage_changed',
        payload:{{stage:'deep_processing',errors:[{{stage:'deep_processing',code:'theme_planning_failed'}}]}}}});
      console.log(JSON.stringify({{html:workflow.renderProgressiveAnalysis(state)}}));
    """)
    assert "详细分析未完成" in result["html"]
    assert "分析进行中" in result["html"]


def test_updated_section_applies_new_evidence_catalog_immediately():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const state = workflow.applyAnalysisEvent({{stage:'deep_processing',sections:[],evidence_catalog:{{}}}},
        {{id:1,type:'section.updated',payload:{{section:{{section_id:'income',findings:[]}},
        evidence_catalog:{{e1:{{source_type:'ocr_table',period:'2025-12-31'}}}}}}}});
      console.log(JSON.stringify({{state}}));
    """)
    assert result["state"]["evidence_catalog"]["e1"]["source_type"] == "ocr_table"


def test_pdf_support_event_enables_original_page_link_for_structured_fact():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const state = workflow.applyAnalysisEvent({{stage:'deep_processing',quick:{{conclusions:[{{claim:'总资产100元',evidence_ids:['a']}}]}}}},
        {{id:1,type:'evidence.updated',payload:{{evidence_catalog:{{
          a:{{source_type:'structured',pdf_support_ids:['p'],source_locator:{{provider:'tushare'}}}},
          p:{{source_type:'pdf_text',source_locator:{{page:81}}}}
        }}}}}});
      console.log(JSON.stringify({{html:workflow.renderProgressiveAnalysis(state)}}));
    """)
    assert 'data-evidence-page="81"' in result["html"] and "PDF 第 81 页（对照）" in result["html"]


def test_stream_controller_receives_evidence_update_event():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      let source, seen = [];
      class FakeSource {{ constructor() {{ this.listeners={{}}; source=this; }}
        addEventListener(type, fn) {{ this.listeners[type]=fn; }} close() {{}} }}
      const controller = workflow.createAnalysisStreamController({{EventSourceClass:FakeSource,
        onEvent:(_task,event)=>seen.push(event), fetchSnapshot:()=>Promise.resolve({{}})}});
      controller.connect({{taskId:'t',eventUrl:'/events'}});
      if (source.listeners['evidence.updated']) source.listeners['evidence.updated']({{lastEventId:'1',data:'{{"evidence_catalog":{{}}}}'}});
      console.log(JSON.stringify({{types:seen.map(x=>x.type)}}));
    """)
    assert result["types"] == ["evidence.updated"]


def test_visualization_failure_is_explained_without_losing_text():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial',sections:[],
        errors:[{{stage:'deep_processing',code:'visualization_failed'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "财务结构图未完成" in result["html"]


def test_failed_ocr_topic_update_explains_original_section_is_preserved():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'partial',sections:[],
        errors:[{{stage:'ocr',code:'ocr_theme_failed'}}]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert "补充证据更新未完成，已保留原分析" in result["html"]


def test_structured_source_uses_persisted_period_metadata_for_other_providers():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{stage:'completed', sections:[],
          quick: {{conclusions:[{{claim:'第四季度收入', evidence_ids:['e1']}}]}},
          evidence_catalog: {{e1:{{source_type:'structured',period_basis:'single_quarter',
            period_start:'2025-10-01',source_locator:{{provider:'other'}}}}}}
        }});
        console.log(JSON.stringify({{html}}));
        """
    )
    assert "结构化数据 · 单季度" in result["html"]


def test_analysis_picker_uses_interest_language_for_first_and_repeat_runs():
    markup = INDEX.read_text(encoding="utf-8")
    assert "选择关注方向" in markup
    assert 'id="analysis-interest-open"' in markup
    assert "选择分析维度" not in markup


def test_stream_controller_deduplicates_connection_and_falls_back_with_backoff():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const sources = [];
        const delays = [];
        class FakeSource {{
          constructor(url) {{ this.url = url; this.listeners = {{}}; sources.push(this); }}
          addEventListener(type, fn) {{ this.listeners[type] = fn; }}
          close() {{ this.closed = true; }}
        }}
        const controller = workflow.createAnalysisStreamController({{
          EventSourceClass: FakeSource,
          setTimeoutFn: (fn, delay) => {{ delays.push(delay); return delays.length; }},
          clearTimeoutFn: () => {{}},
          fetchSnapshot: async () => ({{ status: 'running', result: {{ stage: 'deep_processing' }} }}),
          onEvent: () => {{}}, onSnapshot: () => {{}}
        }});
        const task = {{ taskId: 't1', eventUrl: '/events', statusUrl: '/status', lastEventId: 7 }};
        controller.connect(task);
        controller.connect(task);
        sources[0].onerror();
        console.log(JSON.stringify({{ count: sources.length, url: sources[0].url, delays }}));
        """
    )

    assert result == {"count": 1, "url": "/events?after=7", "delays": [1000]}


def test_progressive_renderer_uses_inline_citations_not_folded_evidence():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'deep_processing',
          quick: {{ conclusions: [{{
            id: 'q1', text: '营收增长但现金流承压', style: 'verified_risk',
            highlight_spans: ['现金流承压', '营收增长', '第三处'], evidence_ids: ['e1']
          }}] }},
          evidence_catalog: {{ e1: {{
            label: '年报第 12 页', excerpt: '经营现金流下降',
            source_type: 'pdf_text', source_locator: {{ page: 12 }}
          }} }},
          sections: [{{ section_id: 'empty', title: '空主题', findings: [] }}]
        }});
        console.log(JSON.stringify({{
          hasDetails: html.includes('<details'),
          hasRisk: html.includes('analysis-tone-risk'),
          citation: html.includes('PDF 第 12 页'),
          highlights: (html.match(/<mark/g) || []).length,
          emptyTopic: html.includes('空主题')
        }}));
        """
    )

    assert result == {
        "hasDetails": False,
        "hasRisk": True,
        "citation": True,
        "highlights": 2,
        "emptyTopic": False,
    }


def test_progressive_renderer_uses_report_layout_and_deduplicates_evidence():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [
            {{ id: 'q1', text: '现金流承压', style: 'verified_risk',
               evidence_ids: ['pdf-12', 'structured-1', 'ocr-text-13', 'ocr-table-14', 'chart-15'] }},
            {{ id: 'q2', text: '资本保持充足', evidence_ids: ['pdf-12'] }}
          ] }},
          sections: [{{
            section_id: 'cash', title: '现金流', findings: [
              {{ claim: '经营现金流下降', evidence_ids: ['pdf-12'] }},
              {{ claim: '融资成本上升', evidence_ids: ['pdf-12', 'structured-1', 'ocr-text-13'] }}
            ]
          }}],
          evidence_catalog: {{
            'pdf-12': {{ label: '合并现金流量表', excerpt: '经营现金流下降',
                         source_type: 'pdf_text', source_locator: {{ page: 12 }} }},
            'structured-1': {{ label: '营业收入', value: '100', unit: '亿元', period: '2025-12-31',
                               source_type: 'structured', source_locator: {{ page: 16 }} }},
            'ocr-text-13': {{ label: 'OCR 文字页', source_type: 'ocr_text', source_locator: {{ page: 13 }} }},
            'ocr-table-14': {{ label: 'OCR 表格页', source_type: 'ocr_table', source_locator: {{ page: 14 }} }},
            'chart-15': {{ label: 'OCR 图表页', source_type: 'chart', source_locator: {{ page: 15 }} }}
          }}
        }});
        console.log(JSON.stringify({{
          summary: html.includes('analysis-report-summary'),
          summaryCount: html.includes('本期要点（2）'),
          reportBody: html.includes('analysis-report-body'),
          legacyCards: html.includes('class="analysis-finding"'),
          riskLabel: html.includes('>风险<'),
          quickTabCount: html.includes('01 快速结论（2）'),
          sectionTabCount: html.includes('02 现金流（2）'),
          evidenceHeading: html.includes('证据与出处（5）'),
          pdfButtonOnce: (html.match(/data-evidence-page="12"/g) || []).length === 2,
          ocrPages: [13, 14, 15].some(page => html.includes('data-evidence-page="' + page + '"')),
          pdfPage: html.includes('PDF 第 12 页'),
          structuredHasButton: html.includes('data-evidence-page="16"'),
          bodyHasDetails: html.includes('<details')
        }}));
        """
    )

    assert result == {
        "summary": False,
        "summaryCount": False,
        "reportBody": True,
        "legacyCards": False,
        "riskLabel": True,
        "quickTabCount": True,
        "sectionTabCount": True,
        "evidenceHeading": False,
        "pdfButtonOnce": True,
        "ocrPages": False,
        "pdfPage": True,
        "structuredHasButton": False,
        "bodyHasDetails": False,
    }


def test_readable_duplicate_key_data_keeps_quick_conclusion_compact():
    """可读但重复的 key_data 不能把一句结论拆成卡片或重复同一批数字。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{
            claim: '2026年上半年，公司营业收入为4108.71亿元，净利润为1480.62亿元。',
            key_data: '营业收入4108.71亿元，净利润1480.62亿元',
            significance: 'high', highlight_spans: ['4108.71亿元'],
            evidence_ids: ['pdf']
          }}] }},
          evidence_catalog: {{ pdf: {{ source_type: 'pdf_text',
            source_locator: {{ page: 8 }} }} }}
        }});
        console.log(JSON.stringify({{
          compact: html.includes('analysis-compact-finding'),
          card: html.includes('analysis-report-finding'),
          label: html.includes('analysis-finding-label'),
          keyDataLine: html.includes('analysis-key-data'),
          highlight: html.includes('<mark>4108.71亿元</mark>'),
          numberRepeats: html.split('1480.62亿元').length - 1,
          pdf: html.includes('data-evidence-page="8"')
        }}));
        """
    )

    assert result == {
        "compact": True,
        "card": False,
        "label": False,
        "keyDataLine": False,
        "highlight": True,
        "numberRepeats": 1,
        "pdf": True,
    }


def test_compact_conclusion_never_injects_key_data():
    """紧凑段落只保留结论本身：无法可靠判断 key_data 是重述还是新数据。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const state = (claim, keyData) => ({{ activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{ claim: claim, key_data: keyData }}] }} }});
        const render = s => workflow.renderProgressiveAnalysis(s);
        const cases = {{
          verbatim: render(state('营业收入为100亿元，同比增长10%。', '营业收入为100亿元')),
          paraphrased: render(state('经营活动现金流净额为2876.12亿元。', '经营现金流2876.12亿元')),
          sameValueOtherMetric: render(state('营业收入为100亿元。', '营业成本为100亿元')),
          plainText: render(state('旧缓存结论', '待复核'))
        }};
        const out = {{}};
        Object.keys(cases).forEach(function (name) {{
          out[name] = {{
            compact: cases[name].includes('analysis-compact-finding'),
            supplement: cases[name].includes('analysis-key-data-inline'),
            card: cases[name].includes('analysis-report-finding')
          }};
        }});
        console.log(JSON.stringify(out));
        """
    )

    assert result == {
        "verbatim": {"compact": True, "supplement": False, "card": False},
        "paraphrased": {"compact": True, "supplement": False, "card": False},
        "sameValueOtherMetric": {"compact": True, "supplement": False, "card": False},
        "plainText": {"compact": True, "supplement": False, "card": False},
    }


def test_layered_finding_still_shows_key_data():
    """分层卡片（长结论/带标题）仍要展示 key_data，避免信息丢失。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'risk', stage: 'completed', sections: [{{
            section_id: 'risk', title: '信用风险',
            findings: [{{ title: '资产质量', claim: '不良率与拨备覆盖率双降。',
                         key_data: '不良贷款率 1.05 1.13' }}]
          }}]
        }});
        console.log(JSON.stringify({{
          card: html.includes('analysis-report-finding'),
          keyData: html.includes('不良贷款率 1.05 1.13')
        }}));
        """
    )

    assert result == {"card": True, "keyData": True}


def test_risk_finding_keeps_its_layered_risk_label():
    """风险类结论必须保留红色标签，不能被压平成普通段落。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'risk', stage: 'completed', sections: [{{
            section_id: 'risk', title: '信用风险',
            findings: [{{ claim: '不良率上升，需关注资产质量。', risk_state: 'verified_risk' }}]
          }}]
        }});
        console.log(JSON.stringify({{
          compact: html.includes('analysis-compact-finding'),
          tone: html.includes('analysis-tone-risk'),
          label: html.includes('>风险<')
        }}));
        """
    )

    assert result == {"compact": False, "tone": True, "label": True}


def test_progressive_renderer_keeps_short_quick_conclusions_in_one_compact_flow():
    """短结论不应被重复摘要、标签和卡片层级拆散。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{ text: '经营现金流同比下降 10%', evidence_ids: ['e1'] }}] }},
          evidence_catalog: {{ e1: {{ label: '现金流量表', source_type: 'pdf_text',
            source_locator: {{ page: 12 }} }} }}
        }}, {{ evidenceAnchor: 'analysis-evidence-main' }});
        console.log(JSON.stringify({{
          summary: html.includes('analysis-report-summary'),
          label: html.includes('analysis-finding-label'),
          finding: html.includes('analysis-report-finding'),
          citationTarget: html.includes('data-evidence-page="12"'),
          evidenceTarget: html.includes('analysis-evidence-item'),
          collapsedEvidence: html.includes('<details class="analysis-evidence-section"')
        }}));
        """
    )

    assert result == {
        "summary": False,
        "label": False,
        "finding": False,
        "citationTarget": True,
        "evidenceTarget": False,
        "collapsedEvidence": False,
    }


def test_progressive_renderer_keeps_machine_metadata_out_of_short_conclusions():
    """对象数据和 high/medium 等内部等级不能把一句结论拆成卡片。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{
            text: '营业收入同比增长 10.5%。',
            key_data: "{{'revenue': 206255000000}}", significance: 'high', evidence_ids: ['e1']
          }}] }},
          evidence_catalog: {{ e1: {{ label: '利润表', source_type: 'pdf_text',
            source_locator: {{ page: 8 }} }} }}
        }});
        console.log(JSON.stringify({{
          compact: html.includes('analysis-compact-finding'),
          card: html.includes('analysis-report-finding'),
          machineObject: html.includes('206255000000'),
          machineLevel: html.includes('>high<')
        }}));
        """
    )

    assert result == {
        "compact": True,
        "card": False,
        "machineObject": False,
        "machineLevel": False,
    }


def test_progressive_renderer_keeps_internal_sentiment_findings_compact_and_renders_summary():
    """内部等级不拆卡片；主题正文必须显示非空摘要。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'cash', stage: 'completed', sections: [{{
            section_id: 'cash', title: '现金流量与流动性分析', summary: '现金流摘要',
            findings: [{{ claim: '经营活动现金流净额为正。', significance: 'positive' }},
                       {{ claim: '投资活动现金净流出。', significance: 'negative' }}]
          }}]
        }});
        console.log(JSON.stringify({{
          compact: (html.match(/analysis-compact-finding/g) || []).length,
          cards: html.includes('analysis-report-finding'),
          summary: html.includes('现金流摘要')
        }}));
        """
    )

    assert result == {"compact": 2, "cards": False, "summary": True}


def test_progressive_renderer_keeps_only_direct_pdf_and_web_evidence_links():
    """结构化/OCR 记录不能占用结论区；仅 PDF 页码与网页 URL 可作为证据入口。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{ text: '现金流保持充足。', evidence_ids: ['pdf', 'web', 'structured', 'ocr'] }}] }},
          evidence_catalog: {{
            pdf: {{ source_type: 'pdf_text', source_locator: {{ page: 15 }} }},
            web: {{ source_type: 'web', url: 'https://example.com/source' }},
            structured: {{ source_type: 'structured', source_locator: {{ page: 3 }} }},
            ocr: {{ source_type: 'ocr_text', source_locator: {{ page: 16 }} }}
          }}
        }});
        console.log(JSON.stringify({{
          pdf: html.includes('data-evidence-page="15"'),
          web: html.includes('href="https://example.com/source"'),
          structured: html.includes('data-evidence-page="3"'),
          ocr: html.includes('data-evidence-page="16"'),
          bottomCatalog: html.includes('证据与出处'),
          sectionHeading: html.includes('analysis-section-summary')
        }}));
        """
    )

    assert result == {
        "pdf": True,
        "web": True,
        "structured": False,
        "ocr": False,
        "bottomCatalog": False,
        "sectionHeading": False,
    }


def test_progressive_renderer_uses_real_document_catalog_display_metadata():
    """渲染器必须消费真实 AnalysisDocument.to_dict() 中的可读证据元数据。"""
    document = AnalysisDocument(
        schema_version=3,
        analysis_id="analysis-1",
        report_id="601288:2025-12-31:annual",
        interests=[],
        stage="completed",
        quick=QuickResult(conclusions=[QuickConclusion(
            conclusion_id="q1",
            claim="经营现金流下降",
            key_data="",
            significance="",
            evidence_ids=("pdf-12",),
            verification_state=VerificationState.SINGLE_SOURCE,
        )]),
        sections=[],
        observations=[],
        filtered_topics=[],
        evidence_catalog={"pdf-12": EvidenceReference(
            EntityScope.CONSOLIDATED,
            "2025-12-31",
            None,
            None,
            SourceType.PDF_TEXT,
            SourceLocator(provider="pdf", page=12, record_id="page-12"),
            VerificationState.SINGLE_SOURCE,
            fact_name="pdf_page_12",
            label="PDF · 第 12 页",
            excerpt="经营现金流下降 10%",
        )},
        evidence_summary=EvidenceSummary(total=1, single_source=1),
        errors=[],
        created_at="2026-09-08T00:00:00Z",
        updated_at="2026-09-08T00:00:00Z",
    ).to_dict()
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({json.dumps(document, ensure_ascii=False)});
        console.log(JSON.stringify({{
          label: html.includes('PDF 第 12 页'),
          excerpt: html.includes('经营现金流下降 10%'),
          opaqueId: html.includes('pdf-12')
        }}));
        """
    )

    assert result == {"label": True, "excerpt": False, "opaqueId": False}


def test_progressive_renderer_uses_unique_evidence_anchors_and_compact_conclusions():
    """同时渲染主/历史详情时，引用必须命中各自证据区，普通结论不再挂标签或重复数据。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const state = {{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{ text: '旧缓存结论', key_data: '待复核', evidence_ids: ['pdf-12'] }}] }},
          evidence_catalog: {{
            'pdf-12': {{ fact_name: 'pdf_page_12', label: 'PDF · 第 12 页',
                         excerpt: '经营现金流下降', source_type: 'pdf_text',
                         source_locator: {{ page: 12 }} }}
          }}
        }};
        const main = workflow.renderProgressiveAnalysis(
          state, {{ evidenceAnchor: 'analysis-evidence-main' }}
        );
        const history = workflow.renderProgressiveAnalysis(
          state, {{ evidenceAnchor: 'analysis-evidence-history', pdfEvidenceLinks: false }}
        );
        console.log(JSON.stringify({{
          mainTarget: main.includes('data-evidence-page="12"'),
          historyTarget: history.includes('data-evidence-page="12"'),
          duplicateAnchor: (main + history).match(/data-evidence-page="12"/g)?.length || 0,
          pendingTone: main.includes('analysis-tone-pending'),
          pendingLabel: main.includes('>待核验<'),
          compact: main.includes('analysis-compact-finding'),
          repeatedKeyData: main.includes('analysis-key-data-inline')
        }}));
        """
    )

    assert result == {
        "mainTarget": True,
        "historyTarget": True,
        "duplicateAnchor": 2,
        "pendingTone": False,
        "pendingLabel": False,
        "compact": True,
        "repeatedKeyData": False,
    }


def test_progressive_renderer_can_disable_pdf_evidence_links_for_history_detail():
    """历史详情不支持主预览跳页时，应保留页码文字但不能渲染无效按钮。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const state = {{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{ text: '现金流承压', evidence_ids: ['pdf-12'] }}] }},
          evidence_catalog: {{
            'pdf-12': {{ label: '合并现金流量表', source_type: 'pdf_text',
                         source_locator: {{ page: 12 }} }}
          }}
        }};
        const primary = workflow.renderProgressiveAnalysis(state);
        const history = workflow.renderProgressiveAnalysis(state, {{ pdfEvidenceLinks: false }});
        console.log(JSON.stringify({{
          primaryButton: primary.includes('data-evidence-page="12"'),
          historyButton: history.includes('data-evidence-page="12"'),
          historyPageLabel: history.includes('PDF · 第 12 页')
        }}));
        """
    )

    assert result == {
        "primaryButton": True,
        "historyButton": True,
        "historyPageLabel": False,
    }


def test_progressive_renderer_shows_observations_after_completed_empty_quick_result():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed', quick: {{ conclusions: [] }},
          observations: [{{ title: '现金流观察', summary: '经营现金流下降', evidence_ids: ['e1'] }}],
          evidence_catalog: {{ e1: {{ label: 'PDF 第 12 页' }} }}
        }});
        console.log(JSON.stringify({{
          observation: html.includes('现金流观察'),
          pending: html.includes('快速结论生成中'),
          referenceLabel: html.includes('参考观察'),
          disclaimer: html.includes('未达到详细分析标准'),
          staleCopy: html.includes('证据尚待结构化核验'),
          hint: html.includes('未生成可核验的快速结论')
        }}));
        """
    )

    assert result == {
        "observation": True,
        "pending": False,
        "referenceLabel": True,
        "disclaimer": True,
        "staleCopy": False,
        "hint": False,
    }


def test_progressive_renderer_distinguishes_no_quick_and_no_observations():
    """完成但既无快速结论也无观察时，只显示可核验结论缺失的说明。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed', quick: {{ conclusions: [] }},
          observations: [], evidence_catalog: {{}}
        }});
        console.log(JSON.stringify({{
          hint: html.includes('未生成可核验的快速结论'),
          reference: html.includes('参考观察')
        }}));
        """
    )

    assert result == {"hint": True, "reference": False}


def test_table_cleanup_drops_missing_rows_and_the_whole_empty_table():
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        console.log(JSON.stringify({{
          mixed: workflow.cleanTableRows([
            ['营业收入', '100 亿元'], ['净利润', '未披露'], ['现金流', '-']
          ]),
          empty: workflow.cleanTableRows([['净利润', '未披露'], ['现金流', '暂无数据']])
        }}));
        """
    )

    assert result == {"mixed": [["营业收入", "100 亿元"]], "empty": []}


def test_progressive_renderer_places_visualization_slot_before_topic_findings():
    result = _run_node(
        f"""
        global.AnalysisVisualizations = require({json.dumps(str(ROOT / 'webapp' / 'static' / 'analysis_visualizations.js'))});
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'cash', stage: 'completed',
          sections: [{{ section_id: 'cash', title: '现金流', findings: [{{ claim: '正文结论' }}] }}],
          visualizations: {{ version: 1, cards: [{{
            id: 'cash_flow_structure', topic_id: 'cash', title: '现金流结构', kind: 'cash_flow', status: 'partial',
            rows: [{{ metric_id: 'operating_cash_flow', label: '经营现金流', value: 1, unit: '亿元', direction: 'inflow', evidence_ids: ['pdf'] }},
                   {{ metric_id: 'investing_cash_flow', label: '投资现金流', value: -1, unit: '亿元', direction: 'outflow', evidence_ids: ['pdf'] }}]
          }}] }},
          evidence_catalog: {{ pdf: {{ source_type: 'pdf_text', source_locator: {{ page: 9 }} }} }}
        }});
        console.log(JSON.stringify({{
          slotBeforeFinding: html.indexOf('analysis-visualization-slot') < html.indexOf('正文结论'),
          pdfPage: html.includes('data-evidence-page="9"')
        }}));
        """
    )
    assert result == {"slotBeforeFinding": True, "pdfPage": True}


def test_conclusion_card_without_tone_verdict_renders_without_any_label():
    """没有重点/风险/观察判定时，结论卡片不显示标签（含旧的待核验兜底）。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 'quick', stage: 'completed',
          quick: {{ conclusions: [{{
            claim: '客户存款是主要资金来源，贷款与金融投资构成主要资产。',
            key_data: '资产负债率约93.5%',
            significance: '资本充足率与流动性覆盖率显示资本与流动性缓冲尚可，需持续关注负债成本变化。',
            evidence_ids: ['pdf-1']
          }}] }},
          evidence_catalog: {{ 'pdf-1': {{ label: '合并资产负债表', source_type: 'pdf_text',
            source_locator: {{ page: 20 }} }} }}
        }});
        console.log(JSON.stringify({{
          label: html.includes('analysis-finding-label'),
          pendingTone: html.includes('analysis-tone-pending'),
          card: html.includes('analysis-report-finding'),
          claim: html.includes('客户存款是主要资金来源'),
          keyData: html.includes('analysis-key-data'),
          significance: html.includes('资本充足率与流动性覆盖率'),
          citation: html.includes('data-evidence-page="20"')
        }}));
        """
    )

    assert result == {
        "label": False,
        "pendingTone": False,
        "card": True,
        "claim": True,
        "keyData": True,
        "significance": True,
        "citation": True,
    }


def test_tone_labels_render_only_for_risk_observation_and_highlight():
    """只有明确的风险/观察/重点判定才显示标签，其余按一般结论呈现。"""
    result = _run_node(
        f"""
        const workflow = require({json.dumps(str(WORKFLOW_JS))});
        const section = {{
          section_id: 's1', title: '盈利质量',
          findings: [
            {{ claim: '减值计提大幅上升。', significance: '需关注资产质量。',
               evidence_ids: ['e1'], risk_state: 'verified_risk' }},
            {{ claim: '利息净收入保持稳定。', significance: '收入结构未变。',
               evidence_ids: ['e1'], risk_state: 'neutral' }},
            {{ claim: '同业负债占比偏高。', significance: '证据不足，仅作观察。',
               evidence_ids: ['e1'], style: 'observation' }},
            {{ claim: '管理层未披露分红计划。', significance: '披露缺失。',
               evidence_ids: ['e1'] }}
          ]
        }};
        const html = workflow.renderProgressiveAnalysis({{
          activeTab: 's1', stage: 'completed', sections: [section],
          evidence_catalog: {{ e1: {{ label: '利润表', source_type: 'pdf_text',
            source_locator: {{ page: 9 }} }} }}
        }});
        const labels = Array.from(html.matchAll(/analysis-finding-label">([^<]+)</g)).map(function (m) {{ return m[1]; }});
        console.log(JSON.stringify({{
          labels: labels,
          pending: html.includes('待核验')
        }}));
        """
    )

    assert result == {"labels": ["风险", "重点", "观察"], "pending": False}


def test_closed_inflight_poll_cannot_deliver_or_restart_after_reconnect():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      (async () => {{
        let timers = [], pending = [], delivered = [];
        const controller = workflow.createAnalysisStreamController({{
          setTimeoutFn: fn => {{ timers.push(fn); return timers.length; }},
          clearTimeoutFn: () => {{}},
          fetchSnapshot: () => new Promise((resolve, reject) => pending.push({{resolve, reject}})),
          onSnapshot: (_task, snapshot) => delivered.push(snapshot.value)
        }});
        const task = {{taskId: 'same-task'}};
        controller.connect(task);
        timers.shift()();
        await Promise.resolve();
        controller.close(task.taskId);
        controller.connect(task);
        timers.shift()();
        await Promise.resolve();
        pending[0].resolve({{status:'running', value:'old'}});
        await new Promise(resolve => setImmediate(resolve));
        const afterOld = timers.length;
        pending[1].resolve({{status:'done', value:'new'}});
        await new Promise(resolve => setImmediate(resolve));
        console.log(JSON.stringify({{delivered, afterOld, afterDone:timers.length}}));
      }})();
    """)
    assert result == {"delivered": ["new"], "afterOld": 0, "afterDone": 0}


def test_closed_inflight_poll_failure_does_not_schedule_retry():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      (async () => {{
        let timers = [], fail;
        const controller = workflow.createAnalysisStreamController({{
          setTimeoutFn: fn => {{timers.push(fn); return timers.length;}}, clearTimeoutFn: () => {{}},
          fetchSnapshot: () => new Promise((_resolve, reject) => {{fail = reject;}})
        }});
        controller.connect({{taskId:'t'}});
        timers.shift()();
        await Promise.resolve();
        controller.closeAll();
        fail(new Error('offline'));
        await new Promise(resolve => setImmediate(resolve));
        console.log(JSON.stringify({{retries: timers.length}}));
      }})();
    """)
    assert result == {"retries": 0}


def test_close_before_poll_microtask_does_not_start_request():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      (async () => {{
        let timers = [], calls = 0;
        const controller = workflow.createAnalysisStreamController({{
          setTimeoutFn: fn => {{timers.push(fn); return timers.length;}}, clearTimeoutFn: () => {{}},
          fetchSnapshot: () => {{ calls++; return {{status:'running'}}; }}
        }});
        controller.connect({{taskId:'t'}});
        timers.shift()();
        controller.close('t');
        await new Promise(resolve => setImmediate(resolve));
        console.log(JSON.stringify({{calls}}));
      }})();
    """)
    assert result == {"calls": 0}


def test_analysis_explains_source_verification_does_not_verify_claim():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const state = {{stage:'completed',quick:{{conclusions:[{{claim:'营收100亿元',
        verification_state:'verified', evidence_ids:['e1']}}]}},
        evidence_catalog:{{e1:{{source_type:'structured', verification_state:'verified',
          source_locator:{{provider:'tushare'}}}}}}, sections:[]}};
      console.log(JSON.stringify({{html:workflow.renderProgressiveAnalysis(state)}}));
    """)
    assert '结论待核' in result['html']
    assert '来源核验不代表结论或计算已核验' in result['html']
    assert '营收100亿元' in result['html']


def test_insufficient_ratio_inputs_show_specific_pending_notice():
    result = _run_node(f"""
      const workflow = require({json.dumps(str(WORKFLOW_JS))});
      const html = workflow.renderProgressiveAnalysis({{stage:'completed', quick:{{conclusions:[
        {{claim:'净利率为20%', claim_verification:'unverified', claim_verification_reason:'insufficient_inputs'}}
      ]}},sections:[]}});
      console.log(JSON.stringify({{html}}));
    """)
    assert '计算依据不完整，待核对' in result['html']
    assert '净利率为20%' in result['html']
