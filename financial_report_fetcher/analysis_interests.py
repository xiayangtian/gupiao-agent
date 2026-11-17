"""关注方向的检索用语与评分身份，不定义固定分析主题。"""

INTEREST_SEARCH_TERMS = {
    "financial_overview": ("财务", "资产"),
    "cash_flow": ("现金流",),
    "risks": ("风险", "减值"),
    "earnings_quality": ("盈利", "利润"),
    "business": ("经营", "业务"),
    "governance": ("治理", "关联交易"),
    "industry_position": ("行业", "竞争"),
}

_DISPLAY_NAMES = {
    "财务概览": "financial_overview",
    "现金流": "cash_flow",
    "风险": "risks",
    "盈利质量": "earnings_quality",
    "经营变化": "business",
    "治理": "governance",
    "行业位置": "industry_position",
}


def canonical_interest(value: str) -> str:
    stripped = value.strip()
    return _DISPLAY_NAMES.get(stripped, stripped)
