from datetime import date, datetime
from unittest.mock import MagicMock

import pytest
import requests
from fastapi import HTTPException

from financial_report_fetcher.datasource import CNINFODatasource, _AnnouncementEntry
from financial_report_fetcher.exceptions import ReportSourceError
from financial_report_fetcher.models import ReportMeta, ReportType


def source_with(entries):
    source = CNINFODatasource()
    source._stock_map = {"600519": ("org", "测试公司")}
    source._query_announcements = lambda **kwargs: entries
    return source


def announcement(title):
    return _AnnouncementEntry("600519", "org", title, datetime(2025, 4, 1), "a.pdf", "PDF")


def test_report_period_filters_extended_disclosure_window():
    source = source_with([announcement("2024年年度报告"), announcement("2025年年度报告")])
    results = source.fetch_reports("600519", [ReportType.ANNUAL], date(2024, 1, 1), date(2024, 12, 31))
    assert [r.period for r in results] == [date(2024, 12, 31)]


@pytest.mark.parametrize("title", ["年度报告", "2023年和2024年年度报告", "2024年报告", "2024年半年报", "2024年第一季度报告"])
def test_ambiguous_or_mismatched_annual_titles_are_skipped(title):
    source = source_with([announcement(title)])
    assert source.fetch_reports("600519", [ReportType.ANNUAL], date(2023, 1, 1), date(2025, 12, 31)) == []


def test_quarterly_periods_and_leap_day_end():
    source = source_with([announcement("2024年第一季度报告"), announcement("2024年第三季度报告")])
    results = source.fetch_reports("600519", [ReportType.QUARTERLY], date(2024, 1, 1), date(2024, 12, 31))
    assert set(r.period for r in results) == {date(2024, 3, 31), date(2024, 9, 30)}
    assert source.fetch_reports("600519", [ReportType.ANNUAL], date(2024, 1, 1), date(2024, 2, 29)) == []


def test_stock_map_failure_is_reported_as_source_error():
    source = CNINFODatasource()
    source._ensure_stock_map = MagicMock(side_effect=ValueError("invalid upstream json"))
    with pytest.raises(ReportSourceError):
        source.fetch_reports("600519", [ReportType.ANNUAL], date(2024, 1, 1), date(2024, 12, 31))


def test_any_source_failure_is_not_an_empty_or_complete_result():
    source = source_with([])
    def query(**kwargs):
        if kwargs["category"] == "category_sjdbg_szsh":
            raise requests.Timeout("sensitive upstream details")
        return [announcement("2024年第一季度报告")]
    source._query_announcements = query
    with pytest.raises(ReportSourceError):
        source.fetch_reports("600519", [ReportType.QUARTERLY], date(2024, 1, 1), date(2024, 12, 31))


def test_single_report_lookup_never_uses_nearest_other_period(monkeypatch):
    import webapp.server as server
    report = ReportMeta(company_id="600519", company_name="测试公司", report_type=ReportType.ANNUAL,
                        period=date(2025, 12, 31), download_url="http://example.invalid/a.pdf", title="2025年年度报告")
    monkeypatch.setattr(server, "datasource", MagicMock(fetch_reports=lambda **kwargs: [report]))
    with pytest.raises(HTTPException) as exc:
        server._find_report_meta("600519", date(2024, 12, 31))
    assert exc.value.status_code == 404


@pytest.mark.parametrize("wrong_field", ["company_id", "report_type"])
def test_single_report_rejects_wrong_company_or_type(monkeypatch, wrong_field):
    import webapp.server as server
    fields = dict(company_id="600519", company_name="测试公司", report_type=ReportType.ANNUAL,
                  period=date(2024, 12, 31), download_url="http://example.invalid/a.pdf", title="2024年度报告")
    fields[wrong_field] = "000001" if wrong_field == "company_id" else ReportType.SEMI_ANNUAL
    monkeypatch.setattr(server, "datasource", MagicMock(fetch_reports=lambda **kwargs: [ReportMeta(**fields)]))
    with pytest.raises(HTTPException) as exc:
        server._find_report_meta("600519", date(2024, 12, 31))
    assert exc.value.status_code == 404


def test_invalid_period_and_source_error_are_distinct(monkeypatch):
    import webapp.server as server
    with pytest.raises(HTTPException) as exc:
        server._find_report_meta("600519", date(2024, 12, 30))
    assert exc.value.status_code == 400
    monkeypatch.setattr(server, "datasource", MagicMock(fetch_reports=MagicMock(side_effect=ReportSourceError("secret"))))
    with pytest.raises(HTTPException) as exc:
        server._find_report_meta("600519", date(2024, 12, 31))
    assert exc.value.status_code == 503 and "secret" not in str(exc.value.detail)


def test_report_list_distinguishes_source_error_from_empty(monkeypatch):
    import webapp.server as server
    index = MagicMock()
    index.wait_ready.return_value = True
    index.is_valid_code.return_value = True
    monkeypatch.setattr(server, "stock_index", index)
    fake = MagicMock()
    fake.fetch_reports.side_effect = ReportSourceError("secret")
    monkeypatch.setattr(server, "datasource", fake)
    with pytest.raises(HTTPException) as exc:
        server.list_reports("600519", start="2024-01-01", end="2024-12-31")
    assert exc.value.status_code == 503 and "secret" not in str(exc.value.detail)
    fake.fetch_reports.side_effect = None
    fake.fetch_reports.return_value = []
    assert server.list_reports("600519", start="2024-01-01", end="2024-12-31")["reports"] == []
