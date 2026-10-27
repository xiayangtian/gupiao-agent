from datetime import date, datetime
import importlib
from zoneinfo import ZoneInfo

import pytest

try:
    chat_time = importlib.import_module("webapp.chat_time")
except ModuleNotFoundError:
    chat_time = None


def _api():
    assert chat_time is not None, "webapp.chat_time must be implemented before date windows can be resolved"
    return chat_time


SH = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 10, 5, 10, 0, tzinfo=SH)


@pytest.mark.parametrize("period", ["最近0交易日", "最近零天", "最近0个月"])
def test_zero_duration_never_falls_back_to_recent_window(period):
    api = _api()
    question = f"分析600001的股价走势，{period}"
    assert api.has_market_period_expression(question)
    assert api.resolve_market_window(question, NOW) is None


@pytest.mark.parametrize("timestamp", [
    "2026-10-04T18:00:00+00:00",
    "2026-10-04T18:00:00Z",
    "2026-10-06T01:00:00+10:00",
])
def test_timestamp_strings_select_same_shanghai_day_as_datetimes(timestamp):
    api = _api()
    window = api.resolve_market_window("今日股价", NOW)
    string_result = api.select_market_bars([{"datetime": timestamp, "close": 10}], window)
    datetime_result = api.select_market_bars(
        [{"datetime": datetime.fromisoformat(timestamp), "close": 10}], window,
    )

    assert datetime_result.covered_dates == ("2026-10-05",)
    assert string_result.covered_dates == datetime_result.covered_dates
    assert string_result.status == datetime_result.status


@pytest.mark.parametrize("expression", ["近21年", "近30年", "近三十年"])
def test_financial_rolling_period_never_silently_truncates(expression):
    assert _api().resolve_financial_period_range(expression, NOW) is None


def test_financial_rolling_period_preserves_limit_and_leap_day():
    resolve = _api().resolve_financial_period_range
    assert resolve("近20年", NOW) == (date(2006, 10, 5), date(2026, 10, 5))
    assert resolve("近一年", datetime(2024, 2, 29, tzinfo=SH)) == (
        date(2023, 2, 28), date(2024, 2, 29),
    )


def test_financial_rolling_period_rejects_calendar_underflow():
    assert _api().resolve_financial_period_range(
        "近20年", datetime(10, 1, 1, tzinfo=SH),
    ) is None


@pytest.mark.parametrize("title", ["2025年半年报", "2025年中报", "2025年半年度报告"])
def test_half_year_report_period_does_not_expand_to_full_year(title):
    api = _api()
    period = api.resolve_financial_period(f"分析600001的{title}营业收入")
    assert api.resolve_financial_period_range(period, NOW) == (
        date(2025, 1, 1), date(2025, 6, 30),
    )


@pytest.mark.parametrize("expression", [
    "2025-01-01至2025-06-30", "2025-1-1到2025-6-30",
    "2025-01-01 ~ 2025-06-30",
])
def test_explicit_financial_date_range_is_canonicalized(expression):
    api = _api()
    period = api.resolve_financial_period(f"分析600001的{expression}营业收入变化")
    assert period == "2025-01-01至2025-06-30"
    assert api.resolve_financial_period_range(period, NOW) == (
        date(2025, 1, 1), date(2025, 6, 30),
    )


@pytest.mark.parametrize("expression", [
    "2025-02-30至2025-06-30", "2025-07-01至2025-06-30",
])
def test_invalid_explicit_financial_date_range_is_not_a_period(expression):
    assert _api().resolve_financial_period(f"{expression}营业收入") is None


def test_last_week_is_previous_calendar_week_in_shanghai():
    api = _api()
    window = api.resolve_market_window("A股上周复盘", NOW)

    assert window == api.MarketWindow(
        label="上周", kind="calendar_week", start_date=date(2026, 9, 28),
        end_date=date(2026, 10, 4), trading_days=None,
    )


def test_this_week_ends_at_request_date_and_excludes_future_days():
    window = _api().resolve_market_window("本周股价走势", NOW)

    assert window.kind == "calendar_week"
    assert window.start_date == date(2026, 10, 5)
    assert window.end_date == date(2026, 10, 5)


def test_today_is_a_point_in_time_window():
    window = _api().resolve_market_window("今日复盘", NOW)

    assert window is not None
    assert window.kind == "explicit"
    assert window.start_date == date(2026, 10, 5)
    assert window.end_date == date(2026, 10, 5)


def test_recent_five_trading_days_requires_actual_returned_bars():
    window = _api().resolve_market_window("近五交易日", NOW)

    assert window.kind == "rolling_trading_days"
    assert window.trading_days == 5
    assert window.end_date == date(2026, 10, 5)


@pytest.mark.parametrize("phrase", ["近7自然日", "近7个自然日"])
def test_natural_days_do_not_become_years(phrase):
    window = _api().resolve_market_window(f"000001股价走势{phrase}", NOW)

    assert window is not None
    assert window.kind == "explicit"
    assert window.start_date == date(2026, 9, 29)
    assert window.end_date == date(2026, 10, 5)
    assert window.trading_days is None


@pytest.mark.parametrize("phrase", ["近24801自然日", "近24801个自然日"])
def test_natural_days_share_the_calendar_day_limit(phrase):
    assert _api().market_window_error(phrase) == "market_window_too_long"
    assert _api().resolve_market_window(f"000001股价走势{phrase}", NOW) is None


@pytest.mark.parametrize("expression", [
    "2026-9-29至2026-10-2", "2026-09-29至2026-10-02",
])
def test_explicit_date_range_accepts_unpadded_month_and_day(expression):
    window = _api().resolve_market_window(f"600001股价走势{expression}", NOW)

    assert window is not None
    assert window.start_date == date(2026, 9, 29)
    assert window.end_date == date(2026, 10, 2)


@pytest.mark.parametrize("expression", ["2026-9-2", "2026-09-02"])
def test_explicit_single_date_accepts_unpadded_month_and_day(expression):
    window = _api().resolve_market_window(f"600001股价{expression}", NOW)

    assert window is not None
    assert window.start_date == window.end_date == date(2026, 9, 2)


@pytest.mark.parametrize("expression", [
    "2026-2-30", "2026-13-1", "2026-10-6", "2026-10-2至2026-9-29",
])
def test_unpadded_dates_preserve_calendar_and_future_validation(expression):
    assert _api().resolve_market_window(f"600001股价走势{expression}", NOW) is None


def test_explicit_date_range_is_inclusive():
    window = _api().resolve_market_window("2026-09-29至2026-10-02股价", NOW)

    assert window.kind == "explicit"
    assert window.start_date == date(2026, 9, 29)
    assert window.end_date == date(2026, 10, 2)


@pytest.mark.parametrize("phrase", ["近期", "近5日", "最近五日", "近五交易日", "近5个交易日"])
def test_recent_market_expressions_default_to_five_actual_trading_days(phrase):
    window = _api().resolve_market_window(f"福耀玻璃{phrase}行情", NOW)

    assert window is not None
    assert window.kind == "rolling_trading_days"
    assert window.trading_days == 5
    assert window.end_date == NOW.date()


@pytest.mark.parametrize(("query", "start", "kind", "trading_days"), [
    ("福耀玻璃近五天行情", date(2026, 10, 1), "explicit", None),
    ("福耀玻璃过去十个自然日行情", date(2026, 9, 26), "explicit", None),
    ("福耀玻璃近两周走势", date(2026, 9, 22), "explicit", None),
    ("福耀玻璃过去12个交易日行情", None, "rolling_trading_days", 12),
])
def test_generic_market_durations_keep_natural_and_trading_units_distinct(query, start, kind, trading_days):
    window = _api().resolve_market_window(query, NOW)

    assert window is not None
    assert window.kind == kind
    assert window.start_date == start
    assert window.trading_days == trading_days
    if kind == "explicit":
        assert window.end_date == NOW.date()


def test_month_subtraction_clamps_to_calendar_end_and_preserves_leap_day_safely():
    api = _api()
    end = datetime(2024, 2, 29, 10, tzinfo=SH)
    window = api.resolve_market_window("福耀玻璃近1年行情", end)

    assert window is not None
    assert window.start_date == date(2023, 2, 28)
    assert window.end_date == date(2024, 2, 29)


def test_market_window_rejects_explicit_date_ranges_beyond_safe_history_limit():
    api = _api()
    query = "福耀玻璃1900-01-01至2026-10-01股价走势"

    assert api.resolve_market_window(query, NOW) is None
    assert api.market_window_error(query) == "market_window_too_long"


def test_market_time_default_does_not_apply_to_financial_questions():
    assert _api().resolve_market_window("农业银行近期营收趋势", NOW) is None


@pytest.mark.parametrize("report_period", [
    "第三季度报告披露日期", "三季度财报公告时间",
    "2026年第三季度报告披露日期", "2026年第3季度报告披露日期",
])
def test_report_period_does_not_become_a_rolling_market_window(report_period):
    api = _api()
    question = f"分析600001股价走势及{report_period}"

    assert api.resolve_market_window(question, NOW) is None
    assert not api.has_market_period_expression(question)


@pytest.mark.parametrize("report_period", [
    "2025年年报", "2025年报", "2025年度报告", "2025年半年报", "2025年半年度报告",
])
def test_report_period_does_not_override_market_window(report_period):
    api = _api()
    question = f"分析600001的{report_period}披露日期及近五交易日股价走势"

    assert api.market_window_error(question) is None
    window = api.resolve_market_window(question, NOW)
    assert window is not None
    assert window.trading_days == 5
    expected_financial_period = (
        "2025-01-01至2025-06-30" if report_period in {"2025年半年报", "2025年半年度报告"} else "2025年"
    )
    assert api.resolve_financial_period(question) == expected_financial_period

    no_horizon = f"分析600001股价走势及{report_period}披露日期"
    assert not api.has_market_period_expression(no_horizon)
    assert api.resolve_market_window(no_horizon, NOW) is None


@pytest.mark.parametrize("report_period", ["半年报", "半年度报告"])
def test_unqualified_half_year_report_does_not_set_market_horizon(report_period):
    api = _api()
    question = f"分析600001股价走势及{report_period}披露日期"

    assert api.resolve_market_window(question, NOW) is None
    assert not api.has_market_period_expression(question)
    explicit = api.resolve_market_window(f"{question}，行情只看近五交易日", NOW)
    assert explicit is not None
    assert explicit.trading_days == 5


def test_explicit_rolling_quarter_window_survives_nearby_report_period():
    api = _api()
    question = "分析600001近三季度走势及第三季度报告披露日期"

    window = api.resolve_market_window(question, NOW)

    assert window is not None
    assert window.label == "近3季度"
    assert window.trading_days is None


def test_explicit_trading_window_survives_report_period_before_it():
    api = _api()
    question = "分析600001第三季度报告披露日期及近五交易日走势"

    window = api.resolve_market_window(question, NOW)

    assert window is not None
    assert window.trading_days == 5


def test_financial_period_parser_accepts_two_year_chinese_number():
    api = _api()
    assert api.resolve_financial_period("农业银行近两年营收趋势？") == "近两年"


def test_market_bar_selection_sorts_deduplicates_and_ignores_outside_dates():
    api = _api()
    window = api.resolve_market_window("上周", NOW)
    rows = [
        {"date": "2026-10-02", "close": 5},
        {"date": "2026-09-28", "close": 1},
        {"date": "2026-09-30", "close": 3},
        {"date": "2026-10-01", "close": 4},
        {"date": "2026-09-29", "close": 2},
        {"date": "2026-10-02", "close": 5},
        {"date": "2026-10-05", "close": 6},
    ]

    selected = api.select_market_bars(rows, window)

    assert selected.status == "complete"
    assert selected.covered_dates == (
        "2026-09-28", "2026-09-29", "2026-09-30", "2026-10-01", "2026-10-02",
    )
    assert len(selected.bars) == 5
    assert selected.bars[-1]["close"] == 5


@pytest.mark.parametrize("reverse", [False, True])
def test_market_bar_selection_excludes_conflicting_dates_independent_of_order(reverse):
    api = _api()
    window = api.resolve_market_window("近2交易日", NOW)
    rows = [
        {"date": "2026-10-01", "close": 10},
        {"date": "2026-10-02", "close": 11},
        {"date": "2026-10-02", "close": 99},
        {"date": "2026-10-02", "close": 11},
    ]
    selected = api.select_market_bars(rows[::-1] if reverse else rows, window)

    assert selected.status == "partial"
    assert selected.covered_dates == ("2026-10-01",)
    assert selected.bars == ({"date": "2026-10-01", "close": 10},)


def test_market_bar_selection_all_conflicting_dates_are_unavailable():
    api = _api()
    window = api.resolve_market_window("今日", NOW)
    selected = api.select_market_bars([
        {"date": "2026-10-05", "close": 10},
        {"date": "2026-10-05", "close": 99},
    ], window)

    assert selected.status == "unavailable"
    assert selected.bars == ()


@pytest.mark.parametrize("last_date, expected", [
    ("2025-10-02", "partial"),  # Enough samples, but a year out of date.
    ("2026-09-27", "partial"),  # Outside the existing seven-day daily tolerance.
    ("2026-09-28", "complete"),
    ("2026-10-02", "complete"),  # Weekend/holiday gaps need not imply failure.
])
def test_rolling_market_bars_require_recent_end_coverage(last_date, expected):
    from datetime import timedelta

    api = _api()
    window = api.resolve_market_window("近20交易日", NOW)
    last = date.fromisoformat(last_date)
    rows = [
        {"date": (last - timedelta(days=offset)).isoformat(), "close": 10}
        for offset in range(20)
    ]

    selected = api.select_market_bars(rows, window)

    assert len(selected.bars) == 20
    assert selected.covered_dates[-1] == last_date
    assert selected.status == expected


def test_market_bar_selection_marks_short_or_invalid_coverage_partial():
    api = _api()
    window = api.resolve_market_window("近五交易日", NOW)

    selected = api.select_market_bars([
        {"date": "2026-10-02", "close": 5},
        {"date": "2026-09-30", "close": 3},
        {"date": "not-a-date", "close": 8},
        {"date": "2026-10-06", "close": 9},
    ], window)

    assert selected.status == "partial"
    assert selected.covered_dates == ("2026-09-30", "2026-10-02")


def test_financial_period_requires_explicit_period_or_range():
    api = _api()
    assert api.resolve_financial_period("2025年营收趋势") == "2025年"
    assert api.resolve_financial_period("近三年净利润趋势") == "近三年"
    assert api.resolve_financial_period("2024年至2025年营收同比") == "2024年至2025年"
    assert api.resolve_financial_period("营收趋势") is None


def test_financial_period_range_resolves_rolling_years_and_quarters_with_fixed_clock():
    api = _api()
    assert api.resolve_financial_period_range("近三年", NOW) == (date(2023, 10, 5), date(2026, 10, 5))
    assert api.resolve_financial_period_range("2025年第1季度", NOW) == (date(2025, 1, 1), date(2025, 3, 31))
    assert api.resolve_financial_period_range("2025年至2026年", NOW) == (date(2025, 1, 1), date(2026, 12, 31))


@pytest.mark.parametrize("chinese, numeric, years", [
    ("十一", "11", 11),
    ("十二", "12", 12),
    ("十九", "19", 19),
    ("二十", "20", 20),
    ("二十一", "21", None),  # Over-limit periods fail rather than truncate.
])
def test_financial_rolling_years_chinese_and_numeric_periods_agree(chinese, numeric, years):
    api = _api()
    expected = (date(2026 - years, 10, 5), date(2026, 10, 5)) if years is not None else None
    expression = api.resolve_financial_period(f"近{chinese}年净利润趋势")
    assert expression == f"近{chinese}年"
    assert api.resolve_financial_period_range(expression, NOW) == expected
    assert api.resolve_financial_period_range(f"近{numeric}年", NOW) == expected


@pytest.mark.parametrize("expression", [
    "0000年", "0000年至2025年", "0000年至0000年",
    "0000年第1季度", "0000年第4季度",
])
def test_financial_period_range_rejects_unrepresentable_years(expression):
    assert _api().resolve_financial_period_range(expression, NOW) is None


@pytest.mark.parametrize("expression, expected", [
    ("0001年", (date(1, 1, 1), date(1, 12, 31))),
    ("9999年", (date(9999, 1, 1), date(9999, 12, 31))),
    ("0001年至9999年", (date(1, 1, 1), date(9999, 12, 31))),
    ("9999年第4季度", (date(9999, 10, 1), date(9999, 12, 31))),
    ("2026年至2025年", None),
    ("2025年至0000年", None),
])
def test_financial_period_range_preserves_year_boundaries_and_order(expression, expected):
    assert _api().resolve_financial_period_range(expression, NOW) == expected


@pytest.mark.parametrize("expression", ["近0年", "近00年", "近000年"])
def test_financial_period_range_rejects_zero_rolling_years(expression):
    assert _api().resolve_financial_period_range(expression, NOW) is None


def test_naive_now_is_interpreted_in_shanghai_timezone():
    window = _api().resolve_market_window("上周", datetime(2026, 10, 5, 10, 0))

    assert window.start_date == date(2026, 9, 28)
    assert window.end_date == date(2026, 10, 4)
    assert window.timezone == "Asia/Shanghai"
