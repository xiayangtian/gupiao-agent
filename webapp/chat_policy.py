"""Fail-closed intent routing and external-tool policy for trusted chat M2."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Literal

from financial_report_fetcher.rag.mcp_tools import (
    WEB_SEARCH_TOOL_FAMILY,
    REALTIME_QUOTE_TOOL_FAMILY,
    is_realtime_quote_tool,
    is_web_search_tool,
)
from webapp.chat_models import IntentDecision, Scope, SourcePolicy, ToolPolicy
from webapp.chat_time import has_market_period_expression, is_fuzzy_market_horizon, is_orphan_market_horizon


@dataclass(frozen=True)
class ToolAvailability:
    """Only currently usable, non-circuit-open provider tool names."""
    names: frozenset[str] = field(default_factory=frozenset)

    @classmethod
    def available(cls, *names: str) -> "ToolAvailability":
        return cls(frozenset(name for name in names if isinstance(name, str) and name))

    def permits(self, name: str) -> bool:
        return name in self.names


@dataclass(frozen=True)
class QuestionRoute:
    intent: Literal["report_fact", "financial_trend", "market_quote", "market_trend", "market_recap", "general_knowledge", "general_web", "clarification"]
    requires_company: bool
    requires_time_window: bool


class QuestionRouter:
    """Deterministic question intent routing, separate from tool authorization."""

    _RECAP = ("复盘", "行情回顾", "收盘总结", "大盘总结", "市场回顾")
    _BROAD_MARKET = ("大盘", "指数", "两市", "A股", "全市场", "市场整体")
    _FINANCIAL = ("营收", "营业收入", "净利润", "净利", "利润", "ROE", "毛利率", "资产负债", "现金流", "财报", "年报", "半年报", "季报")
    _FINANCIAL_TREND = ("趋势", "同比", "环比", "历年", "多年", "增长率", "变化趋势")
    _MARKET = ("股价", "股票", "个股", "K线", "涨跌", "行情", "价格", "报价", "现价", "收盘价", "成交量", "涨跌幅")
    _MARKET_TREND = ("走势", "趋势", "近", "最近", "近期", "上周", "本周", "历史", "过去", "变化")
    _CURRENT = ("当前", "现在", "今日", "今天", "最新", "近期", "公告", "新闻", "政策", "最近")
    _DEFINITION = ("什么是", "如何理解", "怎么理解", "解释", "定义", "含义")
    _CONCEPTS = ("市盈率", "市净率", "市销率", "毛利率", "净利润", "现金流", "资产负债率", "ROE")

    @classmethod
    def is_market_attribution(cls, question: str) -> bool:
        """Explicit market-cause questions need event evidence, not a price recap."""
        text = question or ""
        return (
            any(term.casefold() in text.casefold() for term in (
                *cls._BROAD_MARKET, *cls._MARKET, "股市", "港股", "美股", "恒生", "纳指",
                "创业板", "上证综指", "深证成指", "沪深300", "中证500", "科创50",
            ))
            and any(term in text for term in ("原因", "为何", "为什么", "驱动", "是什么导致"))
        )

    @classmethod
    def is_knowledge_question(cls, question: str) -> bool:
        """Only stand-alone stable concept definitions may skip retrieval and numeric fact checks."""
        terms = "|".join(re.escape(term) for term in cls._CONCEPTS)
        starts = "|".join(re.escape(term) for term in cls._DEFINITION)
        return bool(re.fullmatch(rf"(?:{starts})\s*(?:{terms})\s*[？?。]?", (question or "").strip(), re.IGNORECASE))

    def classify(self, question: str) -> QuestionRoute:
        text = question or ""
        if self.is_market_attribution(text):
            return QuestionRoute("general_web", False, False)
        broad_market = any(word in text for word in self._BROAD_MARKET) or bool(
            re.fullmatch(r"\s*(?:(?:分析|看看|查看|复盘)\s*)?(?:(?:今日|今天|近期|最近|近五交易日|近5日)\s*)?(?:股票|股市)?行情\s*[？?。]?", text)
        )
        if is_orphan_market_horizon(text):
            return QuestionRoute("market_recap", False, True)
        if re.fullmatch(
            r"\s*(?:(?:帮我|请)?\s*)?(?:(?:分析|看看|查看|了解)(?:一下)?\s*)?(?:(?:A股|股市|股票)\s*)?(?:行情|走势|表现|涨跌)(?:怎么样|如何)?\s*[？?。]?",
            text,
        ):
            return QuestionRoute("market_recap", False, True)
        if broad_market and any(word in text for word in ("A股", "大盘", "市场", "行情", "指数", "两市")):
            return QuestionRoute("market_recap", False, True)
        if any(word in text for word in self._RECAP) and any(word in text for word in ("A股", "大盘", "市场", "行情", "指数", "复盘")):
            return QuestionRoute("market_recap", False, True)
        if any(word in text for word in self._DEFINITION) and any(word in text for word in self._CONCEPTS):
            if self.is_knowledge_question(text):
                return QuestionRoute("general_knowledge", False, False)
            return QuestionRoute("clarification", False, False)
        financial = any(word.lower() in text.lower() for word in self._FINANCIAL)
        market = any(word in text for word in self._MARKET) or (
            not financial and (has_market_period_expression(text) or is_fuzzy_market_horizon(text))
            and any(word in text for word in ("走势", "趋势", "表现"))
        )
        if market:
            if (any(word in text for word in self._MARKET_TREND)
                    or has_market_period_expression(text) or is_fuzzy_market_horizon(text)):
                return QuestionRoute("market_trend", True, True)
            return QuestionRoute("market_quote", True, False)
        if financial and any(word in text for word in self._FINANCIAL_TREND):
            return QuestionRoute("financial_trend", True, True)
        if financial:
            return QuestionRoute("report_fact", True, False)
        if any(word in text for word in ("行业", "同业", "竞争", "对比", "排名")):
            # Preserve the local-evidence scope; IntentRouter resolves this as an industry benchmark later.
            return QuestionRoute("report_fact", True, False)
        if (text.strip() in {"趋势", "分析趋势", "看趋势", "近五交易日", "近5日", "最近五日"}
                or ("趋势" in text and not market and not financial)):
            return QuestionRoute("clarification", False, False)
        if any(word in text for word in self._CURRENT):
            return QuestionRoute("general_web", False, False)
        return QuestionRoute("general_knowledge", False, False)


class IntentRouter:
    _REALTIME = ("今天", "最新", "近期", "实时", "涨跌")
    _EVENT = ("新闻", "公告", "异动", "原因")
    _INDUSTRY = ("行业", "同业", "竞争", "排名", "对比")
    _RESEARCH = ("研究计划", "研究任务", "分步骤", "调研", "研究一下")
    _TREND = ("同比", "环比", "多年", "历年", "变化", "趋势", "近三年", "近两年")

    def classify(self, question: str, scope: Scope) -> IntentDecision:
        # Scope is deliberately accepted now: classifiers must not be reusable as a
        # bypass around scope resolution. It is not a privilege source.
        del scope
        text = question or ""
        if any(word in text for word in self._REALTIME):
            return IntentDecision("realtime_market", "high", True, True, True)
        if any(word in text for word in self._EVENT):
            return IntentDecision("event_attribution", "high", True, True, True)
        if any(word in text for word in self._INDUSTRY):
            return IntentDecision("industry_benchmark", "high", True)
        if any(word in text for word in self._RESEARCH):
            return IntentDecision("research_task", "high", True)
        if any(word in text for word in self._TREND):
            return IntentDecision("company_trend", "medium", True)
        return IntentDecision("report_fact", "medium", True)


class ToolPolicyResolver:
    """按意图把可允许的工具家族解析为实际可调用的 provider 工具名。

    允许集不是写死的工具名，而是「家族 × 当前可用工具名」的交集，两者都与
    provider 定义同源，因此新增加/改名行情工具后策略仍能授权，也不会授权未列出的
    家族（如财务指标、报表工具）。
    """

    # 家族谓词：以 provider 工具名定义为准（mcp_tools）
    _FAMILIES: dict[str, Callable[[str], bool]] = {
        REALTIME_QUOTE_TOOL_FAMILY: is_realtime_quote_tool,
        WEB_SEARCH_TOOL_FAMILY: is_web_search_tool,
    }

    # 意图 → 允许的工具家族（顺序即允许集顺序，对提示与展示都确定）
    _INTENT_FAMILIES: dict[str, tuple[str, ...]] = {
        "realtime_market": (REALTIME_QUOTE_TOOL_FAMILY, WEB_SEARCH_TOOL_FAMILY),
        "event_attribution": (WEB_SEARCH_TOOL_FAMILY, REALTIME_QUOTE_TOOL_FAMILY),
        "company_trend": (WEB_SEARCH_TOOL_FAMILY,),
        "industry_benchmark": (WEB_SEARCH_TOOL_FAMILY,),
        "research_task": (WEB_SEARCH_TOOL_FAMILY,),
    }

    def __init__(self, timeout_seconds: int = 30) -> None:
        self.timeout_seconds = min(30, max(1, int(timeout_seconds)))

    @classmethod
    def _names_in_families(cls, availability: ToolAvailability, families: tuple[str, ...]) -> tuple[str, ...]:
        names: list[str] = []
        for family in families:
            matches = cls._FAMILIES.get(family)
            if matches is None:
                continue
            for name in sorted(availability.names):
                if name not in names and matches(name):
                    names.append(name)
        return tuple(names)

    def resolve(self, decision: IntentDecision, scope: Scope, availability: ToolAvailability) -> ToolPolicy:
        del scope
        fallback = "请基于本地可核验财报披露回答。"
        if decision.intent == "realtime_market":
            fallback = "行情来源暂不可用，无法核实该行情；本轮不以财报替代行情数据。"
        elif decision.intent == "event_attribution":
            fallback = "外部事件来源暂不可用；不能确认归因。"
        elif decision.intent == "research_task":
            fallback = "研究将严格按当前范围与工具策略执行；无可用来源时会明确说明限制。"

        names = self._names_in_families(
            availability, self._INTENT_FAMILIES.get(decision.intent, ()),
        )
        market_data = any(is_realtime_quote_tool(name) for name in names)
        web = any(is_web_search_tool(name) for name in names)
        external = bool(names)
        return ToolPolicy(
            intent=decision.intent,
            allowed_tools=names,
            max_calls=3 if external else 0,
            max_rounds=2 if external else 0,
            timeout_seconds=self.timeout_seconds,
            source_policy=SourcePolicy(
                local_pdf=decision.intent != "realtime_market",
                historical_analysis=decision.intent != "realtime_market",
                market_data=market_data, web=web,
            ),
            fallback_message=fallback,
        )
