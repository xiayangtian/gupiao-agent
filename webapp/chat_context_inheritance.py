"""Validate model-suggested follow-up slots against the current session's prior run."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import re

from webapp.chat_followups import PreviousTurnContext
from webapp.chat_intent import ChatIntentAnalysis
from webapp.chat_request_resolution import _restore_window
from webapp.chat_time import MarketWindow, has_market_period_expression, resolve_financial_period


@dataclass(frozen=True)
class ContextInheritance:
    question: str
    market_window: MarketWindow | None = None
    inherited_fields: tuple[str, ...] = ()
    subject_kind: str = ""


def inherit_context(question: str, analysis: ChatIntentAnalysis, previous: PreviousTurnContext | None,
                    now: datetime) -> ContextInheritance:
    """Treat suggestions as slots only; never turn historical output into new evidence."""
    if (analysis.context_relation != 'follow_up' or previous is None
            or previous.status not in {'completed', 'partial'}
            or analysis.category not in {'market_analysis', 'financial_report'}):
        return ContextInheritance(question)
    if re.search(r'(?:换|另|其他|其它|不同)(?:一|个|家|只|支|个别|一个|一家|一只|一支){0,2}(?:公司|股票|标的|行业|市场)', question):
        return ContextInheritance(question)
    explicit_codes = re.findall(r'(?<!\d)\d{6}(?!\d)', question)
    broad = (not previous.companies and previous.source_mode == 'market_recap'
             and analysis.category == 'market_analysis')
    if broad:
        name, code, subject_kind = 'A股大盘', '', 'broad_market'
        if (explicit_codes or analysis.stock_code or analysis.subject_kind not in {'none', 'broad_market'}
                or (analysis.subject_name
                    and analysis.subject_name not in {'A股', '大盘', 'A股大盘', '市场'})):
            return ContextInheritance(question)
    elif len(previous.companies) == 1:
        company = previous.companies[0]
        name, code, subject_kind = company.get('name', ''), company.get('code', ''), 'equity'
        if not re.fullmatch(r'\d{6}', code) or not re.fullmatch(r'[\w\u4e00-\u9fff·（）()\-]{1,80}', name):
            return ContextInheritance(question)
        if (any(item != code for item in explicit_codes)
                or (analysis.stock_code and analysis.stock_code != code)
                or (analysis.subject_name
                    and analysis.subject_name not in {name, code})
                or analysis.subject_kind in {'industry', 'commodity', 'overseas_market', 'broad_market', 'other'}):
            return ContextInheritance(question)
    elif 2 <= len(previous.companies) <= 8:
        # Carry a confirmed comparison as a set; never silently collapse it to
        # the first company, nor override an explicit subset/new subject.
        companies = previous.companies
        names = [company.get('name', '') for company in companies]
        codes = [company.get('code', '') for company in companies]
        if (len(set(codes)) != len(codes)
                or any(not re.fullmatch(r'\d{6}', item) for item in codes)
                or any(not re.fullmatch(r'[\w\u4e00-\u9fff·（）()\-]{1,80}', item) for item in names)
                or explicit_codes or analysis.stock_code
                or analysis.subject_kind not in {'none', 'equity'}
                or any(item in question for item in names)
                or re.search(r'(?<!它)它(?!们)|这家公司|该公司|这只', question)):
            return ContextInheritance(question)
        mentioned = analysis.subject_name
        for item in sorted(names + codes, key=len, reverse=True):
            mentioned = mentioned.replace(item, '')
        if re.sub(r'[\s、，,和与及对比比较（）()&/]|vs', '', mentioned, flags=re.I):
            return ContextInheritance(question)
        name = '、'.join(f'{company["name"]} ({company["code"]})' for company in companies)
        code, subject_kind = '', 'equity'
    else:
        return ContextInheritance(question)

    inherited: list[str] = []
    effective = question
    already_named = name in question or (bool(code) and code in explicit_codes)
    if 'subject' in analysis.inherit_fields and not already_named:
        effective = f'{name} ({code}) {effective}' if code else f'{name} {effective}'
        inherited.append('subject')
    if not already_named and 'subject' not in inherited:
        return ContextInheritance(question)

    window = None
    if (analysis.category == 'market_analysis' and 'market_window' in analysis.inherit_fields
            and not has_market_period_expression(question)):
        window = _restore_window(previous.market_window)
        if window is not None:
            effective = f'{effective} {window.label}'
            inherited.append('market_window')
    if (analysis.category == 'financial_report' and 'financial_period' in analysis.inherit_fields
            and not resolve_financial_period(question)
            and not re.search(r'(?<!\d)(?:19|20)\d{2}(?!\d)', question)):
        period = previous.financial_period
        if period and re.fullmatch(r'\d{4}年(?:至\d{4}年)?', period):
            effective = f'{effective} {period}'
            inherited.append('financial_period')
    return ContextInheritance(effective, window, tuple(inherited), subject_kind)
