"""Deterministic answer-depth routing and shared answer-contract instructions."""

from __future__ import annotations

import re

_DEPTHS = frozenset({"direct", "analytical", "research"})
_BRIEF_PHRASES = ("简要", "简短", "简单说", "一句话", "只要结论", "简答", "简洁回答")
_RESEARCH_TASKS = frozenset({"research", "research_task"})
_ANALYTICAL_TASKS = frozenset({
    "trend", "report_trend", "financial_trend", "comparison", "compare",
    "industry_benchmark", "analysis", "attribution", "event_attribution", "scenario", "recap",
})
_RESEARCH_RE = re.compile(r"深入研究|研究(?:一下|分析|报告|结论|原因|趋势|经营|公司|企業)?")
_ANALYTICAL_RES = (
    re.compile(r"趋势|走势|如何变化|变化趋势|同比|环比|历年|近\s*[二两三四五六七八九十\d]+\s*年"),
    re.compile(r"比较|对比|相较|相比|同业|同行|孰优|谁更"),
    re.compile(r"为什么|原因|驱动因素|导致|归因|背离|影响机制|影响分析"),
    re.compile(r"如果|假设|情景|敏感性|压力测试|上升\s*\d+|下降\s*\d+"),
    re.compile(r"分析|拆解|评估|判断|展望"),
)


def is_brief_answer_requested(question: str) -> bool:
    """Detect explicit short-answer requests without changing task depth."""
    text = re.sub(r"\s+", "", (question or "").casefold())
    if any(negation + phrase in text for negation in ("不要", "无需", "不必") for phrase in _BRIEF_PHRASES):
        return False
    return any(phrase in text for phrase in _BRIEF_PHRASES)


def resolve_answer_depth(question: str, *, task_kind: str = "", category: str = "") -> str:
    """Choose a bounded output depth from the request and validated task metadata."""
    text = re.sub(r"\s+", "", (question or "").casefold())
    normalized_task = (task_kind or "").strip().casefold()
    normalized_category = (category or "").strip().casefold()
    if normalized_task in _RESEARCH_TASKS or normalized_category == "research":
        return "research"
    if _RESEARCH_RE.search(text):
        return "research"
    if normalized_task in _ANALYTICAL_TASKS or any(pattern.search(text) for pattern in _ANALYTICAL_RES):
        return "analytical"
    return "direct"


def answer_depth_instruction(depth: str, *, brief_requested: bool = False) -> str:
    """Build the shared response contract; never requests private reasoning."""
    if depth not in _DEPTHS:
        raise ValueError(f"unsupported answer depth: {depth!r}")

    safety = (
        "区分 verified_fact（有来源核验的事实）、deterministic_calculation（可复算计算）、"
        "evidence_based_inference（由证据支持的推断）、scenario_assumption（在数值前明确标注的情景假设）"
        "与 unknown_or_unverified（未知或未核实）。不得把推断或假设写成事实；不得提出 unsupported 主张。"
        "说明关键口径、来源和限制；不得请求或输出模型私有 chain-of-thought，只给可复核的结论与依据。"
    )
    if brief_requested:
        return f"答案深度：{depth}。回答要求：按用户指定保持简洁，只保留直接结论、必要证据/计算及关键限制；省略不适用内容。" + safety
    if depth == "direct":
        return f"答案深度：{depth}。回答要求：直接、简洁地回答问题；只补充理解结论所必需的依据、口径和限制，不套用分析模板。" + safety
    if depth == "analytical":
        return (
            f"答案深度：{depth}。回答要求：按适用性组织分析，可使用以下结构，不得为凑章节编造内容：核心判断；"
            "关键数据、期间/口径与可复算计算；支持证据的解释；反向信号或替代解释；限制与未解事项。"
            "证据不足时明确写未知并省略无关章节。" + safety
        )
    return (
        f"答案深度：{depth}。回答要求：采用有界研究结构，说明研究范围与问题、可回答的子问题、逐项证据/事实及期间口径、"
        "可复算计算、综合结论、反向信号和限制/未解事项。只使用已授权且实际取得的来源；未完成项明确标为未知，"
        "不扩展工具权限或无限调查。" + safety
    )
