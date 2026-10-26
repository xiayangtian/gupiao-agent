"""Synthetic mainland-index fixtures; no conversation or provider data."""
import pytest

from financial_report_fetcher.rag.qa import RagQA
from webapp.chat_policy import QuestionRouter
from webapp.source_runtime import AnswerContext


@pytest.mark.parametrize("question, intent", [
    ("创业板表现如何？", "general_knowledge"),
    ("上证综指表现如何？", "general_knowledge"),
    ("深证成指表现如何？", "general_knowledge"),
    ("沪深300表现如何？", "general_knowledge"),
    ("中证500表现如何？", "general_knowledge"),
    ("科创50表现如何？", "general_knowledge"),
    ("创业板指数表现如何？", "market_recap"),
])
def test_descriptive_named_indices_keep_existing_route(question, intent):
    assert not QuestionRouter.is_market_attribution(question)
    assert QuestionRouter().classify(question).intent == intent


def test_named_index_cause_without_evidence_is_not_published():
    question = "创业板为何走强？"
    assert QuestionRouter().classify(question).intent == "general_web"

    class UnsafeAI:
        def chat_stream(self, *args, **kwargs):
            pytest.fail("Missing event evidence must prevent model generation")
            yield {"type": "delta", "text": "合成但未经核实的归因。"}

    events = list(RagQA(object(), UnsafeAI()).answer_from_context(
        question, context=AnswerContext(), market_analysis=True,
    ))
    assert [event["type"] for event in events] == ["done"]
    assert "不能确认归因" in events[0]["answer"]
    assert events[0]["citations"] == []
    assert events[0]["web_sources"] == []
