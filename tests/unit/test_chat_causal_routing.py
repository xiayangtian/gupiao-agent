"""Synthetic causal routing regressions; no sessions or providers."""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_policy import QuestionRouter
from webapp.chat_request_resolution import ResolvedRequest, resolve_chat_request
from webapp.chat_scope import ScopeRequest


@pytest.mark.parametrize("question", [
    "今天A股指数显著上涨的原因是什么？",
    "大盘为什么上涨？",
    "为何两市下跌？",
    "是什么驱动了今天指数上涨？",
    "是什么导致今天大盘大涨？",
    "港股为什么上涨？",
    "美股下跌的原因是什么？",
    "恒生为何下跌？",
    "是什么驱动了纳指上涨？",
    "创业板为何走强？",
    "上证综指走弱的原因是什么？",
    "深证成指为什么回落？",
    "沪深300为何走强？",
    "中证500走弱的原因是什么？",
    "科创50为什么回落？",
    "创业板指数为何走强？",
])
def test_explicit_market_causes_use_web_even_if_analysis_says_recap(question):
    result = resolve_chat_request(
        question, ScopeRequest.auto(), None,
        datetime(2026, 10, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai")),
        analysis=ChatIntentAnalysis(
            "market_analysis", "broad_market", "A股", "", "recap", "今日", False, "",
        ),
    )
    assert isinstance(result, ResolvedRequest)
    assert result.route.intent == "general_web"
    assert result.allowed_source_kinds == frozenset({"web_search"})
    assert not result.context_only_followup
    assert QuestionRouter().classify(question).intent == "general_web"


@pytest.mark.parametrize("question", ["今天A股指数涨跌如何？", "复盘今日大盘行情", "指数近五日走势"])
def test_descriptive_market_questions_still_use_recap(question):
    assert QuestionRouter().classify(question).intent == "market_recap"


@pytest.mark.parametrize("question", ["港股涨跌如何？", "美股走势", "恒生表现", "纳指收盘总结"])
def test_named_market_without_causal_request_does_not_force_attribution(question):
    assert not QuestionRouter.is_market_attribution(question)
    assert QuestionRouter().classify(question).intent != "general_web"
