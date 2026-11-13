"""Local prompt-contract fixtures; no application lifespan or provider calls."""
import pytest

from financial_report_fetcher.rag.qa import RagQA
from webapp.source_runtime import AnswerContext, SourceCall, SourceResult
from webapp.source_adapters import normalize_source
from webapp.chat_policy import QuestionRouter


@pytest.fixture
def recording_ai():
    class RecordingAI:
        calls = 0
        system = ""

        def chat_stream(self, messages, *, system=None, **kwargs):
            self.calls += 1
            self.system = system
            yield {"type": "done", "answer": "合成回答。", "model": "offline"}

    return RecordingAI()


def test_causal_knowledge_fallback_prevents_model_attribution(recording_ai):
    events = list(RagQA(object(), recording_ai).answer_from_context(
        "今天A股指数显著上涨的原因是什么？",
        context=AnswerContext(), knowledge_mode=True, market_analysis=True,
        knowledge_notice="本轮没有接入可核验的该市场行情来源。",
    ))

    assert events[-1]["type"] == "done"
    assert recording_ai.calls == 0
    assert "不能确认归因" in events[-1]["answer"]
    assert "价格序列不能单独证明原因" in events[-1]["answer"]


@pytest.mark.parametrize("sources", [
    (),
    (SourceResult("w", "web", "web_search", "web", "failed"),),
    (SourceResult("w", "web", "web_search", "web", "unavailable"),),
    (SourceResult("w", "web", "web_search", "web", "partial",
                  content="无来源的模型解释：政策利好推动上涨。"),),
    (normalize_source(SourceCall("web", "web_search", "web"), [
        {"url": "https://example.test/event", "title": "只有链接，没有事件正文"},
    ]),),
    (SourceResult("m", "tencent", "quote", "market", "success",
                  content="指数上涨", payload=({"close": 3000},)),),
])
def test_general_web_causal_no_event_evidence_never_calls_or_streams_model(sources):
    question = "今天A股指数显著上涨的原因是什么？"
    assert QuestionRouter().classify(question).intent == "general_web"

    class UnsafeAI:
        def chat_stream(self, **kwargs):
            pytest.fail("No-evidence causal requests must not invoke generation")
            yield {"type": "delta", "text": "政策利好推动上涨。"}

    events = list(RagQA(object(), UnsafeAI()).answer_from_context(
        question, context=AnswerContext(sources=sources), market_analysis=True,
    ))
    assert [event["type"] for event in events] == ["done"]
    assert "不能确认归因" in events[0]["answer"]
    assert "政策利好" not in events[0]["answer"]
    assert events[0]["citations"] == []
    assert events[0]["web_sources"] == []


def test_causal_missing_news_keeps_supported_index_judgment_without_model(recording_ai):
    from webapp.chat_models import Fact, Scope

    sources = []
    for code, old, new in (("sh000001", 4000, 3960), ("sz399006", 2500, 2425),
                           ("sh000688", 1000, 1010)):
        facts = tuple(Fact("index_close", value, "点", day, "daily", "index", code,
                           "tool", (f"{code}:{day}",), "reference", day,
                           source_category="market")
                      for day, value in (("2026-11-11", old), ("2026-11-12", new)))
        sources.append(SourceResult(code, "tencent", "kline", "market", "success", facts=facts))
    events = list(RagQA(object(), recording_ai).answer_from_context(
        "今天A股指数显著下跌的原因是什么？", context=AnswerContext(sources=tuple(sources)),
        scope=Scope.whole_corpus(), market_analysis=True,
    ))
    assert recording_ai.calls == 0
    assert "分化" in events[-1]["answer"] and "创业板指" in events[-1]["answer"]
    assert "不能确认归因" in events[-1]["answer"]
    assert "政策" not in events[-1]["answer"]


@pytest.mark.parametrize("question", [
    "今天A股指数显著上涨的原因是什么？",
    "创业板为何走强？",
])
def test_citable_web_events_still_reach_synthesis(recording_ai, question):
    source = normalize_source(SourceCall("web", "web_search", "web"), [
        {"url": "https://example.test/event", "title": "合成公告",
         "snippet": "合成事件：交易所发布公告。"},
    ])
    events = list(RagQA(object(), recording_ai).answer_from_context(
        question,
        context=AnswerContext(sources=(source,)), market_analysis=True,
    ))
    assert recording_ai.calls == 1
    assert events[-1]["answer"] == "合成回答。"


def test_non_market_knowledge_prompt_does_not_add_market_attribution_rules(recording_ai):
    list(RagQA(object(), recording_ai).answer_from_context(
        "什么是市盈率？", context=AnswerContext(), knowledge_mode=True,
    ))

    assert recording_ai.calls == 1
    assert "本次涨跌" not in recording_ai.system
    assert "不得声称已检索或核实" in recording_ai.system
