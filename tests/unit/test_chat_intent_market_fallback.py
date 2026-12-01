"""Conservative intent fallback must not guess ambiguous subjects or topics."""
import pytest

from webapp.chat_intent_analyzer import ChatIntentAnalyzer, ChatIntentAnalysisError


@pytest.mark.parametrize('question', ['行情是什么', '黄金行情如何', '股票是什么', '天气怎样', '怎么样', '25年'])
@pytest.mark.parametrize('response', ['bad json', RuntimeError('synthetic failure')])
def test_ambiguous_or_non_financial_model_failure_does_not_guess(question, response):
    def call(*_):
        if isinstance(response, Exception):
            raise response
        return response
    with pytest.raises(ChatIntentAnalysisError):
        ChatIntentAnalyzer(call).analyze(question)

@pytest.mark.parametrize('category,task', [('non_financial', 'none'), ('financial_knowledge', 'explain')])
@pytest.mark.parametrize('question', ['黄金行情如何', '今日黄金行情如何', '贵州茅台今日行情如何', '今日600519行情如何', '大盘行情是什么', '股票行情是什么', '天气怎样', '今天怎么样', '贵州茅台财报如何', '解释大盘指数', '请问黄金行情如何'])
def test_valid_model_classification_is_not_overridden_for_other_subjects(question, category, task):
    payload = dict(category=category, subject_kind='none', subject_name='', stock_code='',
                   task_kind=task, time_expression='', needs_clarification=False, clarification_question='')
    assert ChatIntentAnalyzer(lambda *_: payload).analyze(question).category == category

@pytest.mark.parametrize('question', ['行情', '请问今天股市行情怎么样？', '帮我看看大盘', '今日指数如何', '大盘行情'])
@pytest.mark.parametrize('response', ['bad json', RuntimeError('synthetic failure'),
    dict(category='non_financial', subject_kind='none', subject_name='', stock_code='', task_kind='none', time_expression='', needs_clarification=False, clarification_question='')])
def test_clear_broad_market_recovers_from_bad_model(question, response):
    def call(*_):
        if isinstance(response, Exception):
            raise response
        return response
    result = ChatIntentAnalyzer(call).analyze(question)
    assert (result.category, result.subject_kind, result.task_kind) == ('market_analysis', 'broad_market', 'recap')

@pytest.mark.parametrize('question', ['大盘新闻', '大盘为什么上涨', '黄金行情', '贵州茅台行情', '指数是什么'])
def test_new_topics_not_overridden(question):
    payload = dict(category='non_financial', subject_kind='none', subject_name='', stock_code='', task_kind='none', time_expression='', needs_clarification=False, clarification_question='')
    assert ChatIntentAnalyzer(lambda *_: payload).analyze(question, context='上一轮是大盘行情').category == 'non_financial'

@pytest.mark.parametrize('context', ['', '接下来解释数学术语，我会逐个发送词语'])
def test_bare_index_keeps_valid_model_classification(context):
    payload = dict(category='non_financial', subject_kind='none', subject_name='', stock_code='', task_kind='none', time_expression='', needs_clarification=False, clarification_question='')
    assert ChatIntentAnalyzer(lambda *_: payload).analyze('指数', context).category == 'non_financial'


def test_bare_index_model_failure_does_not_guess_market():
    with pytest.raises(ChatIntentAnalysisError):
        ChatIntentAnalyzer(lambda *_: 'bad json').analyze('指数')


def test_financial_followup_keeps_model_market_classification():
    payload = dict(category='market_analysis', subject_kind='broad_market', subject_name='', stock_code='', task_kind='recap', time_expression='', needs_clarification=False, clarification_question='')
    assert ChatIntentAnalyzer(lambda *_: payload).analyze('指数', '上一轮讨论大盘行情').category == 'market_analysis'


def test_evidence_followup_does_not_capture_new_asset_or_definition():
    from webapp.chat_intent_analyzer import is_market_evidence_followup
    assert is_market_evidence_followup("你刚才说成长更弱，具体哪些数据支持？")
    for question in ("什么是刚才说的证据？", "刚才的判断换成美股，有什么数据支持？",
                     "刚才的判断用600519数据支持吗？", "分析今日行情"):
        assert not is_market_evidence_followup(question)
