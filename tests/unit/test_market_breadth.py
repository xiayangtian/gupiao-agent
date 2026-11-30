from webapp.market_breadth import (
    MarketSnapshotCache, get_market_snapshot, load_a_share_index_kline, load_market_snapshot,
    summarize_market_snapshot,
)


def test_summarize_market_snapshot_uses_volume_weighted_stock_ratio_and_counts_breadth():
    result = summarize_market_snapshot(
        [
            {"代码": "600001", "涨跌幅": 2.0, "成交量": 100, "成交额": 1000, "量比": 2.0},
            {"代码": "000001", "涨跌幅": -1.0, "成交量": 300, "成交额": 3000, "量比": 1.5},
            {"代码": "430001", "涨跌幅": 0.0, "成交量": 50, "成交额": 400, "量比": 1.0},
        ],
        trade_date="2026-10-15",
        as_of="2026-10-15T15:05:00+08:00",
        limit_up_rows=[{"代码": "600001"}, {"代码": "000001"}],
        limit_down_rows=[{"代码": "430001"}],
        limit_up_date="2026-10-15",
        limit_down_date="2026-10-15",
    )

    assert result["status"] == "success"
    assert result["trade_date"] == "2026-10-15"
    assert result["universe_rows"] == 3
    assert result["classified_rows"] == 3
    assert (result["advancing_count"], result["declining_count"], result["unchanged_count"]) == (1, 1, 1)
    assert result["total_volume"] == 450
    assert result["total_turnover"] == 4400
    assert result["volume_ratio"] == 450 / (100 / 2 + 300 / 1.5 + 50 / 1)
    assert result["volume_ratio_sample_count"] == 3
    assert result["limit_up_count"] == 2
    assert result["limit_down_count"] == 1


def test_invalid_ratio_and_missing_change_are_not_fabricated_as_zero():
    result = summarize_market_snapshot(
        [
            {"代码": "600001", "涨跌幅": 1.0, "成交量": 100, "成交额": 1000, "量比": 0},
            {"代码": "000001", "成交量": 20, "成交额": 200, "量比": 1.0},
        ],
        trade_date="2026-10-15",
        as_of="2026-10-15T15:05:00+08:00",
        limit_up_rows=None,
        limit_down_rows=None,
        limit_up_date=None,
        limit_down_date=None,
    )

    assert result["status"] == "partial"
    assert result["classified_rows"] == 1
    assert result["advancing_count"] is None
    assert result["declining_count"] is None
    assert result["unchanged_count"] is None
    assert result["volume_ratio"] is None
    assert result["limit_up_count"] is None
    assert result["limit_down_count"] is None


def test_loader_uses_only_fixed_date_bounded_read_only_akshare_calls():
    from datetime import datetime
    from zoneinfo import ZoneInfo

    class Frame(list):
        def to_dict(self, orient=None):
            assert orient == "records"
            return list(self)

    class FakeAkShare:
        def __init__(self):
            self.calls = []

        def stock_zh_a_spot_em(self):
            self.calls.append(("spot",))
            return Frame([
                {"代码": "600001", "涨跌幅": 1, "成交量": 100, "成交额": 1000, "量比": 2},
                {"代码": "000001", "涨跌幅": -1, "成交量": 100, "成交额": 2000, "量比": 1},
            ])

        def stock_zt_pool_em(self, day):
            self.calls.append(("up", day))
            return Frame([{"代码": "600001"}])

        def stock_zt_pool_dtgc_em(self, day):
            self.calls.append(("down", day))
            return Frame([{"代码": "000001"}])

    akshare = FakeAkShare()
    result = load_market_snapshot(
        "2026-10-15", akshare_module=akshare,
        now=lambda: datetime(2026, 10, 15, 15, 5, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    assert result["status"] == "partial"
    assert result["trade_date"] == "2026-10-15"
    assert result["limit_up_sample_count"] == 1 and result["limit_down_sample_count"] == 1
    assert akshare.calls == [("up", "20261015"), ("down", "20261015")]


def test_load_a_share_index_kline_normalizes_only_fixed_daily_symbol_and_window():
    class Frame(list):
        def to_dict(self, orient=None):
            assert orient == "records"
            return list(self)

    class FakeAkShare:
        def __init__(self):
            self.calls = []

        def index_zh_a_hist(self, **kwargs):
            self.calls.append(kwargs)
            return Frame([
                {"日期": "2026-10-15", "收盘": 3707.48, "成交量": 390000000},
                {"日期": "2026-10-16", "收盘": 3692.45, "成交量": 394000000},
            ])

    akshare = FakeAkShare()
    result = load_a_share_index_kline(
        "sh000001", start_date="2026-10-06", end_date="2026-10-16", akshare_module=akshare,
    )

    assert result["as_of"] == "2026-10-16"
    assert result["bars"] == [
        {"date": "2026-10-15", "close": 3707.48,
         "symbol": "sh000001", "kline_period": "day"},
        {"date": "2026-10-16", "close": 3692.45,
         "symbol": "sh000001", "kline_period": "day"},
    ]
    assert akshare.calls == [{
        "symbol": "000001", "period": "daily", "start_date": "20261006", "end_date": "20261016",
    }]


def test_load_a_share_index_kline_rejects_unapproved_symbols_and_wide_windows():
    class UnusedAkShare:
        def index_zh_a_hist(self, **_kwargs):
            raise AssertionError("invalid call must be rejected before provider access")

    for symbol, start, end in (
        ("600000", "2026-10-06", "2026-10-16"),
        ("sh000001", "2026-09-01", "2026-10-16"),
        ("sh000001", "2026-10-17", "2026-10-16"),
    ):
        try:
            load_a_share_index_kline(symbol, start_date=start, end_date=end, akshare_module=UnusedAkShare())
        except ValueError:
            pass
        else:
            raise AssertionError("invalid index request must fail closed")


def test_cache_single_flights_by_date_and_does_not_reuse_prior_trading_day():
    now = [100.0]
    calls = []

    def fetch(day):
        calls.append(day)
        return {"trade_date": day, "as_of": f"{day}T15:00:00+08:00"}

    cache = MarketSnapshotCache(fetch, ttl_seconds=60, clock=lambda: now[0])
    first = cache.get("2026-10-15")
    now[0] += 20
    second = cache.get("2026-10-15")
    third = cache.get("2026-10-16")

    assert first == second
    assert third["trade_date"] == "2026-10-16"
    assert calls == ["2026-10-15", "2026-10-16"]


def test_snapshot_wait_is_bounded_and_a_slow_provider_is_reported_as_timeout():
    from concurrent.futures import TimeoutError as FutureTimeoutError

    class PendingFuture:
        def result(self, timeout):
            assert timeout == 80
            raise FutureTimeoutError()

    class PendingExecutor:
        def submit(self, function, trade_date):
            assert callable(function)
            assert trade_date == "2026-10-15"
            return PendingFuture()

    class UnusedCache:
        def get(self, _trade_date):
            raise AssertionError("wait timeout must not run this synchronously")

    result = get_market_snapshot("2026-10-15", cache=UnusedCache(), executor=PendingExecutor())
    assert result["status"] == "unavailable"
    assert "80 秒" in result["limitations"]


def test_cache_single_flights_concurrent_requests_for_the_same_date():
    import threading
    import time

    calls = []

    def fetch(day):
        calls.append(day)
        time.sleep(0.02)
        return {"trade_date": day, "as_of": day + "T15:00:00+08:00"}

    cache = MarketSnapshotCache(fetch)
    results = []
    threads = [threading.Thread(target=lambda: results.append(cache.get("2026-10-15"))) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(calls) == 1
    assert len(results) == 4
    assert all(item["trade_date"] == "2026-10-15" for item in results)


def test_cache_does_not_store_failed_or_mismatched_snapshots():
    calls = []

    def fetch(day):
        calls.append(day)
        if len(calls) == 1:
            raise RuntimeError("provider unavailable")
        return {"trade_date": "2026-10-14"}

    cache = MarketSnapshotCache(fetch, ttl_seconds=60)
    try:
        cache.get("2026-10-15")
    except RuntimeError:
        pass
    else:
        raise AssertionError("provider exception should propagate")
    try:
        cache.get("2026-10-15")
    except ValueError as error:
        assert "date mismatch" in str(error)
    else:
        raise AssertionError("mismatched data date should not be cached")
    assert calls == ["2026-10-15", "2026-10-15"]


def test_mismatched_pool_dates_and_duplicate_or_invalid_rows_do_not_claim_full_coverage():
    result = summarize_market_snapshot(
        [
            {"代码": "600001", "涨跌幅": 1.0, "成交量": 100, "成交额": 1000, "量比": 2.0},
            {"代码": "600001", "涨跌幅": 1.0, "成交量": 100, "成交额": 1000, "量比": 2.0},
            {"代码": "000001", "涨跌幅": float("nan"), "成交量": -1, "成交额": 200, "量比": 1.0},
        ],
        trade_date="2026-10-15",
        as_of="2026-10-15T15:05:00+08:00",
        limit_up_rows=[{"代码": "600001"}],
        limit_down_rows=[{"代码": "000001"}],
        limit_up_date="2026-10-14",
        limit_down_date="2026-10-15",
    )

    assert result["status"] == "partial"
    assert result["universe_rows"] == 3
    assert result["unique_security_rows"] == 2
    assert result["limit_up_count"] is None
    assert result["limit_down_count"] == 1


def test_live_snapshot_does_not_claim_to_represent_an_older_trade_date():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pytest
    class FakeAkShare:
        calls = 0
        def stock_zh_a_spot_em(self):
            self.calls += 1
            return [{'代码':'600001','涨跌幅':1,'成交量':100,'成交额':1000,'量比':1}]
    source = FakeAkShare()
    with pytest.raises(ValueError, match='snapshot_date_unverifiable'):
        load_market_snapshot('2026-10-14', akshare_module=source,
                             now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert source.calls == 0


def test_live_snapshot_reports_that_provider_date_is_not_verified():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class FakeAkShare:
        def stock_zh_a_spot_em(self):
            return [{'代码':'600001','涨跌幅':1,'成交量':100,'成交额':1000,'量比':1}]
        def stock_zt_pool_em(self, day): return [{'代码':'600001'}]
        def stock_zt_pool_dtgc_em(self, day): return [{'代码':'600002'}]
    result = load_market_snapshot('2026-10-15', akshare_module=FakeAkShare(),
                                  now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert result['status'] == 'partial'
    assert result['snapshot_date_verified'] is False
    assert '未提供快照交易日期' in result['limitations']
    assert result['advancing_count'] is None and result['total_turnover'] is None
    assert result['limit_up_sample_count'] == 1 and result['limit_down_sample_count'] == 1


def test_live_snapshot_rejects_date_change_while_fetching():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    import pytest
    times = iter([datetime(2026,10,15,23,59,tzinfo=ZoneInfo('Asia/Shanghai')),
                  datetime(2026,10,16,0,0,tzinfo=ZoneInfo('Asia/Shanghai'))])
    class FakeAkShare:
        def stock_zh_a_spot_em(self): return [{'代码':'600001'}]
    with pytest.raises(ValueError, match='snapshot_date_unverifiable'):
        load_market_snapshot('2026-10-15', akshare_module=FakeAkShare(), now=lambda: next(times))


def test_unknown_date_spot_snapshot_is_not_fetched_only_dated_pools():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class FakeAkShare:
        def __init__(self): self.calls = []
        def stock_zh_a_spot_em(self):
            self.calls.append('spot')
            raise AssertionError('不应请求无法核实交易日期的实时快照')
        def stock_zt_pool_em(self, day):
            self.calls.append(('up', day)); return [{'代码':'600001'}]
        def stock_zt_pool_dtgc_em(self, day):
            self.calls.append(('down', day)); return [{'代码':'600002'}]
    source = FakeAkShare()
    result = load_market_snapshot('2026-10-15', akshare_module=source,
                                  now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert source.calls == [('up','20261015'),('down','20261015')]
    assert result['status'] == 'partial'
    assert result['limit_up_sample_count'] == 1 and result['limit_down_sample_count'] == 1
    assert result['advancing_count'] is None


def test_dated_limit_pool_with_invalid_row_is_not_counted_as_complete():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class FakeAkShare:
        def stock_zt_pool_em(self, day): return [{'代码':'600001'}, None]
        def stock_zt_pool_dtgc_em(self, day): return [{'代码':'600002'}]
    result = load_market_snapshot('2026-10-15', akshare_module=FakeAkShare(),
                                  now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert result['limit_up_count'] is None
    assert result['limit_down_sample_count'] == 1
    assert '涨停池' in result['limitations']


def test_dated_limit_pool_with_malformed_security_code_is_not_counted():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class FakeAkShare:
        def stock_zt_pool_em(self, day): return [{'代码':'not-a-code'}]
        def stock_zt_pool_dtgc_em(self, day): return [{'代码':'600002'}]
    result = load_market_snapshot('2026-10-15', akshare_module=FakeAkShare(),
                                  now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert result['limit_up_count'] is None
    assert result['limit_down_sample_count'] == 1


def test_dated_limit_pool_without_provider_total_is_only_a_sample():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class FakeAkShare:
        def stock_zt_pool_em(self, day): return [{'代码':'600001'}]
        def stock_zt_pool_dtgc_em(self, day): return [{'代码':'600002'}]
    result = load_market_snapshot('2026-10-15', akshare_module=FakeAkShare(),
                                  now=lambda: datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert result['limit_up_sample_count'] == 1 and result['limit_down_sample_count'] == 1
    assert result['limit_up_count'] is None and result['limit_down_count'] is None
    assert '不能代表全市场总数' in result['limitations']


def test_raw_limit_pool_confirms_date_total_and_complete_unique_rows():
    from webapp.market_breadth import _fetch_eastmoney_limit_pool
    class Response:
        def raise_for_status(self): pass
        def json(self): return {'data': {'qdate':20261015,'tc':2,'pool':[{'c':'600001'},{'c':'000002'}]}}
    calls=[]
    def get(url, *, params, timeout):
        calls.append((url,params,timeout)); return Response()
    assert _fetch_eastmoney_limit_pool('2026-10-15','up',http_get=get) == (2,2)
    assert calls[0][1]['date'] == '20261015'
    assert calls[0][2] > 0


def test_raw_limit_pool_rejects_wrong_date_and_never_promotes_partial_total():
    from webapp.market_breadth import _fetch_eastmoney_limit_pool
    class Response:
        def __init__(self, data): self.data=data
        def raise_for_status(self): pass
        def json(self): return {'data':self.data}
    def check(data): return _fetch_eastmoney_limit_pool('2026-10-15','up',http_get=lambda *a,**k:Response(data))
    assert check({'qdate':20261014,'tc':1,'pool':[{'c':'600001'}]}) == (None,None)
    assert check({'qdate':20261015,'tc':2,'pool':[{'c':'600001'}]}) == (1,None)
    assert check({'qdate':20261015,'tc':0,'pool':[{'c':'600001'}]}) == (None,None)
    assert check({'qdate':20261015,'tc':2,'pool':[{'c':'600001'},{'c':'600001'}]}) == (None,None)
    assert check({'qdate':20261015,'tc':0,'pool':[]}) == (0,0)


def test_production_pool_uses_verified_eastmoney_metadata():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class Response:
        def __init__(self, direction): self.direction = direction
        def raise_for_status(self): pass
        def json(self):
            return {'data': {'qdate':20261015,'tc':1,'pool':[{'c':'600001' if self.direction=='up' else '600002'}]}}
    calls=[]
    def get(url, *, params, timeout):
        direction = 'up' if 'ZTPool' in url else 'down'; calls.append(direction); return Response(direction)
    result=load_market_snapshot('2026-10-15', http_get=get,
                                now=lambda:datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert calls == ['up','down']
    assert result['pool_totals_verified'] is True
    assert result['limit_up_count'] == result['limit_down_count'] == 1
    assert result['snapshot_date_verified'] is False and result['advancing_count'] is None
    assert '涨停池缺失' not in result['limitations'] and '跌停池缺失' not in result['limitations']


def test_production_pool_can_verify_one_side_without_promoting_truncated_other():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    class Response:
        def __init__(self, up): self.up=up
        def raise_for_status(self): pass
        def json(self): return {'data':{'qdate':20261015,'tc':1 if self.up else 3,'pool':[{'c':'600001'}]}}
    result=load_market_snapshot('2026-10-15', http_get=lambda url,**kw:Response('ZTPool' in url),
                                now=lambda:datetime(2026,10,15,15,5,tzinfo=ZoneInfo('Asia/Shanghai')))
    assert result['pool_up_total_verified'] is True and result['limit_up_count'] == 1
    assert result['pool_down_total_verified'] is False and result['limit_down_count'] is None
    assert result['limit_down_sample_count'] == 1
    assert '不能代表全市场总数' in result['limitations']


def test_index_provider_wait_is_bounded_and_worker_recovers():
    import threading
    from concurrent.futures import TimeoutError
    import pytest
    from webapp.market_breadth import bounded_index_fetch

    released = threading.Event()
    try:
        with pytest.raises(TimeoutError):
            bounded_index_fetch(lambda: released.wait(1), timeout=0.01)
        assert bounded_index_fetch(lambda: {"bars": []}, timeout=1) == {"bars": []}
    finally:
        released.set()
