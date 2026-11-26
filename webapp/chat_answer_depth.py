"""Deterministic answer-depth routing and shared answer-contract instructions."""

from __future__ import annotations

import re

_DEPTHS = frozenset({"direct", "analytical", "research"})
_BRIEF_PHRASES = ("简要", "简短", "简单说", "一句话", "只要结论", "简答", "简洁回答")
_NO_WEB_SEARCH_PHRASES = (
    "不要联网", "不联网", "不要搜索", "无需搜索", "不要查网络", "不要查网页",
    "仅基于本地", "只基于本地", "只基于我提供", "只根据我提供", "仅根据我提供", "只用我提供",
    "仅使用本地材料", "仅使用当前材料", "不使用外部资料",
)
_RESEARCH_TASKS = frozenset({"research", "research_task"})
_TASK_LABELS = {
    "quote": "行情报价", "trend": "走势", "report_disclosure": "财报披露日期",
    "business": "公司业务", "financials": "财务状况", "valuation": "估值",
    "industry": "行业与同业", "event": "事件及其影响", "risk": "风险",
    "breadth": "市场广度", "fund_flow": "资金流向",
}
_ANALYTICAL_TASKS = frozenset({
    "trend", "report_trend", "financial_trend", "comparison", "compare",
    "industry_benchmark", "analysis", "attribution", "event_attribution", "scenario", "recap",
})
_RESEARCH_RE = re.compile(r"深入研究|研究(?:一下|分析|报告|结论|原因|趋势|经营|公司|企業)?")
_ANALYTICAL_RES = (
    # An evaluative question can be short and need no explicit “分析”.
    re.compile(r"(?:能否|能不能|是否|还会|还在).{0,6}(?:延续|持续|反转)|(?:延续|持续|反转)(?:吗|么)"),
    re.compile(r"(?:盈利|增长|利润|资产|现金流)质量(?:如何|怎样|好不好)|(?:是否|是不是|算不算).{0,8}(?:改善|变差|恶化|见底|高估|低估)"),
    re.compile(r"(?:算|已经|可能|真的).{0,4}见底|(?:更|就|算).{0,4}(?:便宜|昂贵)(?:了)?[吗么]|(?:会|是否|能否).{0,4}利[好空]"),
    re.compile(r"(?:下(?:一)?期|接下来|后续).{0,6}(?:看什么|观察什么|注意什么|关注什么)"),
    re.compile(r"趋势|走势|如何变化|变化趋势|同比|环比|历年|近\s*[二两三四五六七八九十\d]+\s*年"),
    re.compile(r"比较|对比|相较|相比|同业|同行|孰优|谁更"),
    re.compile(r"怎么看|意味着什么|说明什么|能否持续|能持续吗|处于什么阶段|到了哪个阶段|为什么|原因|驱动因素|导致|归因|背离|影响机制|影响分析"),
    re.compile(r"如果|假设|情景|敏感性|压力测试|上升\s*\d+|下降\s*\d+"),
    re.compile(r"分析|拆解|评估|判断|展望|怎么样|如何评价|经营情况|财报解读|基本面分析|公司情况"),
)


def external_sources_are_explicitly_disabled(question: str) -> bool:
    """Recognize explicit local-only requests, not merely search opt-outs."""
    text = re.sub(r"\s+", "", (question or "").casefold())
    local_only = any(
        not text[:match.start()].endswith(('不', '并非', '不是', '不仅'))
        for match in re.finditer(r"仅本地|只使用本地资料", text)
    )
    return local_only or any(phrase in text for phrase in (
        "不要联网", "不联网", "仅基于本地", "只基于本地", "只基于我提供",
        "只根据我提供", "仅根据我提供", "只用我提供", "仅使用本地材料",
        "仅使用当前材料", "不使用外部资料",
    ))


def search_is_explicitly_disabled(question: str) -> bool:
    """Respect a user request to analyze only local/provided material."""
    text = re.sub(r"\s+", "", (question or "").casefold())
    return any(phrase in text for phrase in _NO_WEB_SEARCH_PHRASES)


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


def analysis_task_instruction(tasks: tuple[str, ...]) -> str:
    """提示逐项回答模型识别的目标；它不是来源授权或完成度证明。"""
    labels = list(dict.fromkeys(_TASK_LABELS[item] for item in tasks if isinstance(item, str) and item in _TASK_LABELS))
    if not labels:
        return ""
    disclosure = ("财报披露日期应区分预计和实际，不能将财报报告期当作披露日期。"
                  if "report_disclosure" in tasks else "")
    return ("本轮待回应的分析目标：" + "、".join(labels) + "。" + disclosure +
            "分别判断实际证据能否支持回答；来源不足时明确该目标未知，不得编造，"
            "也不要因某一目标缺失而丢弃其他已有依据的结论。不得因此增加未经授权的来源。")


def should_proactively_search(question: str, *, depth: str, category: str, available: bool,
                              requested_tasks: tuple[str, ...] = (), scope_mode: str = "whole_corpus") -> bool:
    """只有已有搜索能力且用户未禁用时，才为分析或明确的披露日期补充搜索。"""
    if (not available or scope_mode != "whole_corpus" or category not in {"market_analysis", "financial_report", "financial_knowledge"}
            or search_is_explicitly_disabled(question)):
        return False
    if depth in {"analytical", "research"}:
        return True
    return ("report_disclosure" in requested_tasks
            and bool(re.search(r"披露|发布|公告", question))
            and bool(re.search(r"时间|日期|何时|何日|哪天|什么时候", question)))


def answer_depth_instruction(
    depth: str, *, brief_requested: bool = False, web_search_available: bool = False,
) -> str:
    """Build the shared response contract; never requests private reasoning."""
    if depth not in _DEPTHS:
        raise ValueError(f"unsupported answer depth: {depth!r}")

    search_guidance = (
        "分析前主动调用一次已授权的 WebSearch，补充相关公告、新闻、行业或政策背景；"
        "即使结构化证据已足够，也可用它交叉核对与扩展上下文。搜索失败时仍须基于已取得证据作答，"
        "明确资讯缺失；引用搜索内容时说明来源与日期，不把摘要当连续数据或确定因果。"
        if web_search_available and depth in {"analytical", "research"} else ""
    )
    safety = (
        "区分 verified_fact（有来源核验的事实）、deterministic_calculation（可复算计算）、"
        "evidence_based_inference（由证据支持的推断）、scenario_assumption（在数值前明确标注的情景假设）"
        "与 unknown_or_unverified（未知或未核实）。不得把推断或假设写成事实；不得提出 unsupported 主张。"
        "说明关键口径、来源和限制；不得请求或输出模型私有 chain-of-thought，只给可复核的结论与依据。"
    )
    if brief_requested:
        return f"答案深度：{depth}。回答要求：按用户指定保持简洁，只保留直接结论、必要证据/计算及关键限制；省略不适用内容。" + search_guidance + safety
    if depth == "direct":
        return f"答案深度：{depth}。回答要求：直接、简洁地回答问题；只补充理解结论所必需的依据、口径和限制，不套用分析模板。" + search_guidance + safety
    if depth == "analytical":
        return (
            f"答案深度：{depth}。围绕用户此刻想弄清的问题自然展开，先给明确主判断。"
            "挑出真正改变核心判断的关键数据，交代比较基准，解释它为何重要、对用户的问题意味着什么。"
            "追问时从上一轮仍成立的判断往下讲。支持证据不足时说清还能判断到哪一步；风险提示不能替代判断。"
            "只有存在会改变结论的竞争解释时才按证据支持程度排序；有具体反向信号时解释判断的失效条件。"
            "这些是分析取舍，不是固定标题。只写影响本题的限制，不能编造事实。" + search_guidance + safety
        )
    return (
        f"答案深度：{depth}。回答要求：采用有界研究结构，说明研究范围与问题、可回答的子问题、逐项证据/事实及期间口径、"
        "可复算计算、综合结论、反向信号和限制/未解事项。只使用已授权且实际取得的来源；未完成项明确标为未知，"
        "不扩展工具权限或无限调查。" + search_guidance + safety
    )
