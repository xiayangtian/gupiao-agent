"""Local prompt-contract fixtures; no application lifespan or provider calls."""
import pytest

from financial_report_fetcher.rag.qa import RagQA
from webapp.source_runtime import AnswerContext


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


def test_causal_knowledge_fallback_requires_explicit_attribution_uncertainty(recording_ai):
    events = list(RagQA(object(), recording_ai).answer_from_context(
        "今天A股指数显著上涨的原因是什么？",
        context=AnswerContext(), knowledge_mode=True, market_analysis=True,
        knowledge_notice="本轮没有接入可核验的该市场行情来源。",
    ))

    assert events[-1]["type"] == "done"
    assert recording_ai.calls == 1
    assert "不能确认归因" in recording_ai.system
    assert "一般分析框架不代表本次涨跌的实际原因" in recording_ai.system
    assert "价格序列不能单独证明原因" in recording_ai.system


def test_non_market_knowledge_prompt_does_not_add_market_attribution_rules(recording_ai):
    list(RagQA(object(), recording_ai).answer_from_context(
        "什么是市盈率？", context=AnswerContext(), knowledge_mode=True,
    ))

    assert recording_ai.calls == 1
    assert "本次涨跌" not in recording_ai.system
    assert "不得声称已检索或核实" in recording_ai.system
