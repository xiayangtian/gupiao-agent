"""Investment-news status feedback browser regression using local fake sources/AI only."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from tests.browser.test_chat_source_runtime import AGENT_BROWSER, _browser

ROOT = Path(__file__).resolve().parents[2]
LAUNCHER = Path(__file__).with_name("investment_news_test_app.py")
pytestmark = pytest.mark.skipif(not Path(AGENT_BROWSER).is_file(), reason="agent-browser CLI unavailable")


@pytest.fixture(scope="module")
def app_url():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen([sys.executable, str(LAUNCHER), str(port)], cwd=ROOT,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    url = f"http://127.0.0.1:{port}"
    try:
        import urllib.request
        for _ in range(100):
            if process.poll() is not None:
                pytest.fail("investment-news fixture exited before becoming healthy")
            try:
                with urllib.request.urlopen(url + "/api/health", timeout=1):
                    break
            except OSError:
                time.sleep(.2)
        else:
            pytest.fail("investment-news fixture did not become healthy")
        yield url
    finally:
        process.terminate()
        try:
            process.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


def test_digest_help_explains_manual_generation_does_not_collect(app_url):
    session = "investment-news-collection-help-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        help_text = _browser(session, "eval", "document.querySelector('#news-digest-input-help')?.textContent || ''")
        assert "只读取已入库资讯" in help_text["data"]["result"]
        assert "不会自动采集" in help_text["data"]["result"]
        assert "周末" not in help_text["data"]["result"]
        assert "周一" not in help_text["data"]["result"]
    finally:
        _browser(session, "close", allow_failure=True)


def test_digest_selector_lists_dates_and_hides_legacy_multiday_summary(app_url):
    session = "investment-news-digest-days-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        result = _browser(session, "eval", "JSON.stringify({tag:document.querySelector('#news-digest-day')?.tagName,"
                  "title:document.querySelector('#news-digest-title')?.textContent,"
                  "badge:document.querySelector('#news-digest-badge')?.textContent,"
                  "options:[...document.querySelector('#news-digest-day')?.options||[]].map(option=>option.value),"
                  "meta:document.querySelector('#news-digest-meta')?.textContent,"
                  "summary:document.querySelector('#news-digest')?.textContent})")
        state = json.loads(result["data"]["result"])
        available = _browser(session, "eval", "fetch('/api/investment-news/digest/days').then(r=>r.json())")
        assert state["tag"] == "SELECT"
        assert state["options"] == available["data"]["result"]["days"]
        assert state["title"] == "今日 AI 综述"
        assert state["badge"] == "已生成"
        assert "该综述覆盖多日资讯" in state["summary"]
        assert "记录仍保留" in state["summary"]
        assert "旧版跨日输入范围" not in state["meta"]
        coverage = _browser(session, "eval", "fetch('/api/investment-news/digest').then(r=>r.json()).then(d=>"
                         "JSON.stringify({start:d.digest.payload.coverage_start_day,end:d.digest.payload.coverage_end_day}))")
        coverage_state = json.loads(coverage["data"]["result"])
        assert coverage_state["start"] + " 至 " + coverage_state["end"] in state["summary"]
        assert "不应展示的旧版跨日摘要" not in state["summary"]
        assert "周末重点回顾" not in state["summary"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_today_shortcuts_are_single_day_on_monday(app_url):
    session = "investment-news-monday-window-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "eval", "(()=>{const RealDate=window.Date;window.Date=new Proxy(RealDate,{"
                  "construct(target,args){return Reflect.construct(target,args.length?args:['2026-10-19T04:00:00Z']);}});"
                  "const realFetch=window.fetch.bind(window);window.__newsRequest='';window.fetch=(url,options)=>{"
                  "if(String(url).includes('/api/investment-news?'))window.__newsRequest=String(url);return realFetch(url,options);};"
                  "document.querySelector('[data-news-window=\\\"market-today\\\"]').click();})()")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        request = _browser(session, "eval", "(()=>{const url=new URL(window.__newsRequest,location.origin);"
                  "return JSON.stringify({start:url.searchParams.get('start_day'),end:url.searchParams.get('end_day'),"
                  "day:url.searchParams.get('day'),label:document.querySelector('[data-news-window=\\\"market-today\\\"]').textContent});})()")
        state = json.loads(request["data"]["result"])
        assert state["start"] is None
        assert state["end"] is None
        assert state["day"] == "2026-10-19"
        assert state["label"] == "今天"

        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "click", '[data-news-window="watchlist-today"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        watchlist_request = _browser(session, "eval", "(()=>{const url=new URL(window.__newsRequest,location.origin);"
                  "return JSON.stringify({kind:url.searchParams.get('kind'),day:url.searchParams.get('day'),"
                  "start:url.searchParams.get('start_day'),end:url.searchParams.get('end_day')});})()")
        watchlist_state = json.loads(watchlist_request["data"]["result"])
        assert watchlist_state == {"kind": "watchlist", "day": "2026-10-19", "start": None, "end": None}
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_collection_selects_the_latest_available_market_day(app_url):
    session = "investment-news-latest-day-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "click", '[data-news-window="market-yesterday"]')
        _browser(session, "click", "#news-collect")
        _browser(session, "wait", "#news-collection-status.success")
        selected_day = _browser(session, "eval", "(async()=>{const status=await fetch('/api/investment-news/status').then(r=>r.json());"
                  "return JSON.stringify({selected:document.querySelector('[data-news-window^=\\\"market-\\\"][aria-pressed=\\\"true\\\"]')?.dataset.newsWindow,"
                  "latest:status.latest_news_day,today:new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai'}).format(new Date())});})()")
        selected = json.loads(selected_day["data"]["result"])
        assert selected["selected"] == ("market-today" if selected["latest"] == selected["today"] else "market-yesterday")
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_watchlist_date_shortcuts_and_historical_digest_browsing(app_url):
    session = "investment-news-date-window-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "click", '[data-news-window="watchlist-7"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        seven_days = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        assert "长江电力三十天内资讯" not in seven_days["data"]["result"]

        _browser(session, "click", '[data-news-window="watchlist-30"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        thirty_days = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        assert "长江电力七天内资讯" in thirty_days["data"]["result"]

        _browser(session, "click", '[data-news-window="watchlist-today"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        today_watchlist = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        assert "长江电力测试资讯" in today_watchlist["data"]["result"]
        assert "长江电力七天内资讯" not in today_watchlist["data"]["result"]

        _browser(session, "eval", "(()=>{const input=document.querySelector('#news-digest-day');input.value=input.options[1].value;"
                  "input.dispatchEvent(new Event('change',{bubbles:true}));})()")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        historical = _browser(session, "eval", "JSON.stringify({day:document.querySelector('#news-digest-day')?.value,"
                    "title:document.querySelector('#news-digest-title')?.textContent,"
                    "summary:document.querySelector('#news-digest')?.textContent})")
        historical_dom = json.loads(historical["data"]["result"])
        assert historical_dom["title"] == historical_dom["day"] + " AI 综述"
        assert "历史日期综述 fixture" in historical_dom["summary"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_summary_date_and_news_day_shortcuts_are_separate(app_url):
    session = "news-controls-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        top_date = _browser(session, "eval", "Boolean(document.querySelector('#news-digest-day')?.closest('.news-digest-card'))")
        assert top_date["data"]["result"] is True

        _browser(session, "click", '[data-news-window="market-yesterday"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        yesterday_news = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        assert "昨日市场资讯 fixture" in yesterday_news["data"]["result"]
        _browser(session, "click", '[data-news-window="market-today"]')
        _browser(session, "eval", "(()=>{const input=document.querySelector('#news-digest-day');input.value=input.options[1].value;"
                  "input.dispatchEvent(new Event('change',{bubbles:true}));})()")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        state = _browser(session, "eval", "JSON.stringify({summary:document.querySelector('#news-digest')?.textContent,"
                  "news:document.querySelector('#news-list')?.textContent,todayPressed:document.querySelector('[data-news-window=\\\"market-today\\\"]')?.getAttribute('aria-pressed')})")
        current = json.loads(state["data"]["result"])
        assert "历史日期综述 fixture" in current["summary"]
        assert "昨日市场资讯 fixture" not in current["news"]
        assert current["todayPressed"] == "true"

        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "click", '[data-news-window="watchlist-today"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        today_watchlist = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        assert "长江电力测试资讯" in today_watchlist["data"]["result"]
        assert "长江电力七天内资讯" not in today_watchlist["data"]["result"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_scheduled_digest_switches_the_open_page_to_the_new_summary_date(app_url):
    session = "news-scheduled-digest-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        dates = _browser(session, "eval", "(()=>{const input=document.querySelector('#news-digest-day');"
               "const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai'}).format(new Date()).split('-').map(Number);"
               "const today=parts.map((n,i)=>String(n).padStart(i===0?4:2,'0')).join('-');"
               "input.value=input.options[1].value;input.dispatchEvent(new Event('change',{bubbles:true}));"
               "return JSON.stringify({today,selected:input.value});})()")
        selected = json.loads(dates["data"]["result"])
        assert selected["today"] != selected["selected"]
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 250))")

        scheduled = _browser(session, "eval", "fetch('/__test__/scheduled-digest',{method:'POST'}).then(r=>r.json())")
        assert scheduled["data"]["result"]["status"] == "succeeded"
        assert scheduled["data"]["result"]["result"]["day"] == selected["today"]
        _browser(session, "eval", "document.dispatchEvent(new Event('visibilitychange'))")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 500))")
        refreshed = _browser(session, "eval", "JSON.stringify({day:document.querySelector('#news-digest-day')?.value,"
                   "title:document.querySelector('#news-digest-title')?.textContent,"
                   "summary:document.querySelector('#news-digest')?.textContent})")
        result = json.loads(refreshed["data"]["result"])
        assert result["day"] == selected["today"]
        assert result["title"].startswith("今日 AI 综述")
        assert "仅由本地 fixture 生成的综述" in result["summary"]
        status = _browser(session, "eval", "document.querySelector('#news-digest-run-status')?.textContent")
        assert "定时综述已更新并切换至" in status["data"]["result"]
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 5200))")
        cleared_status = _browser(session, "eval", "document.querySelector('#news-digest-run-status')?.textContent")
        assert cleared_status["data"]["result"] == ""
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_scheduled_collection_refreshes_the_open_page_on_visibility_check(app_url):
    session = "news-scheduled-refresh-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        before = _browser(session, "eval", "document.querySelector('#news-list')?.textContent")
        scheduled = _browser(session, "eval", "fetch('/__test__/scheduled-collection',{method:'POST'}).then(r=>r.json())")
        title = scheduled["data"]["result"]["title"]
        assert title not in before["data"]["result"]
        _browser(session, "eval", "document.dispatchEvent(new Event('visibilitychange'))")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 500))")
        after = _browser(session, "eval", "JSON.stringify({list:document.querySelector('#news-list')?.textContent,"
                  "time:document.querySelector('#news-last-collection-success')?.textContent})")
        result = json.loads(after["data"]["result"])
        assert title in result["list"]
        assert result["time"] != "暂无成功记录"
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_symbol_filter_availability_is_explained_for_each_news_kind(app_url):
    session = "news-filter-availability-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 300))")
        market = _browser(session, "eval", "JSON.stringify({disabled:document.querySelector('#news-symbol-filter').disabled,"
                            "label:document.querySelector('#news-symbol-filter-label').textContent,"
                            "help:document.querySelector('#news-symbol-filter-help').textContent})")
        market_state = json.loads(market["data"]["result"])
        assert market_state["disabled"] is True
        assert "不可用" in market_state["label"]
        assert "市场资讯没有个股关联" in market_state["help"]
        assert "自选股资讯" in market_state["help"]

        _browser(session, "click", '[data-news-kind="watchlist"]')
        watchlist = _browser(session, "eval", "JSON.stringify({disabled:document.querySelector('#news-symbol-filter').disabled,"
                               "label:document.querySelector('#news-symbol-filter-label').textContent,"
                               "help:document.querySelector('#news-symbol-filter-help').textContent})")
        watchlist_state = json.loads(watchlist["data"]["result"])
        assert watchlist_state["disabled"] is False
        assert watchlist_state["label"] == "股票筛选"
        assert "当前共享自选股" in watchlist_state["help"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_watchlist_news_cards_show_names_but_filter_by_codes(app_url):
    session = "news-stock-name-labels-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 350))")
        card = _browser(session, "eval", "(()=>{const item=[...document.querySelectorAll('#news-list .news-item')].find(node=>node.textContent.includes('长江电力测试资讯'));"
                            "const select=document.querySelector('#news-symbol-filter');const relation=item?.querySelector('.news-item-related-stocks');"
                            "return JSON.stringify({metadata:relation?.textContent,hasRedundantLabel:!!relation?.querySelector('.news-item-related-label'),"
                            "optionValue:[...select.options].find(option=>option.textContent.includes('长江电力'))?.value});})()")
        current = json.loads(card["data"]["result"])
        assert current["metadata"] == "长江电力"
        assert current["hasRedundantLabel"] is False
        assert "600900" not in current["metadata"]
        assert current["optionValue"] == "600900"

        _browser(session, "eval", "(()=>{const select=document.querySelector('#news-symbol-filter');window.__newsRequest='';"
                  "const realFetch=window.fetch.bind(window);window.fetch=(url,options)=>{"
                  "if(String(url).includes('/api/investment-news?'))window.__newsRequest=String(url);return realFetch(url,options);};"
                  "select.value='600900';select.dispatchEvent(new Event('change',{bubbles:true}));})()")
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 350))")
        filtered = _browser(session, "eval", "(()=>{const item=[...document.querySelectorAll('#news-list .news-item')].find(node=>node.textContent.includes('长江电力测试资讯'));"
                        "const url=new URL(window.__newsRequest,location.origin);return JSON.stringify({value:document.querySelector('#news-symbol-filter').value,"
                        "querySymbol:url.searchParams.get('symbol'),metadata:item?.querySelector('.news-item-related-stocks')?.textContent,"
                        "hasRedundantLabel:!!item?.querySelector('.news-item-related-label')});})()")
        result = json.loads(filtered["data"]["result"])
        assert result["value"] == "600900"
        assert result["querySymbol"] == "600900"
        assert result["metadata"] == "长江电力"
        assert result["hasRedundantLabel"] is False
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_watchlist_news_cards_fall_back_to_code_without_current_name(app_url):
    session = "news-stock-name-fallback-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "eval", "fetch('/__test__/add-unlisted-stock-news',{method:'POST'}).then(r=>r.json())")
        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 350))")
        card = _browser(session, "eval", "(()=>{const item=[...document.querySelectorAll('#news-list .news-item')].find(node=>node.textContent.includes('未在自选列表中的关联股票资讯'));"
                            "const relation=item?.querySelector('.news-item-related-stocks');return JSON.stringify({metadata:relation?.textContent,"
                            "hasRedundantLabel:!!relation?.querySelector('.news-item-related-label')});})()")
        result = json.loads(card["data"]["result"])
        assert "000001" in result["metadata"]
        assert "测试股票000001" not in result["metadata"]
        assert result["hasRedundantLabel"] is False
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_watchlist_filter_remains_without_sort_control(app_url):
    session = "news-sort-layout-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    _browser(session, "set", "viewport", "1280", "900")
    try:
        _browser(session, "click", '[data-news-kind="watchlist"]')
        layout = _browser(session, "eval", "(()=>{const rect=s=>{const r=document.querySelector(s).getBoundingClientRect();return {x:r.x,y:r.y,width:r.width,height:r.height}};"
                  "return JSON.stringify({primary:rect('.news-primary-control-row'),secondary:rect('.news-secondary-control-row'),"
                  "symbol:rect('#news-symbol-filter'),sort:!!document.querySelector('#news-sort')})})()")
        metrics = json.loads(layout["data"]["result"])
        assert metrics["primary"]["y"] < metrics["secondary"]["y"]
        assert metrics["symbol"]["width"] <= 360
        assert metrics["sort"] is False
        _browser(session, "set", "viewport", "390", "844")
        mobile = _browser(session, "eval", "JSON.stringify({viewport:innerWidth,document:document.documentElement.scrollWidth})")
        mobile_width = json.loads(mobile["data"]["result"])
        assert mobile_width["document"] == mobile_width["viewport"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_news_pagination_supports_first_last_jump_and_scrolls_to_new_page(app_url):
    session = "news-pagination-navigation-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")

    def wait_for_first_item_at_top():
        result = _browser(session, "eval", "new Promise(resolve=>{const started=Date.now();const check=()=>{"
                        "const item=document.querySelector('#news-list > .news-item');const top=item?.getBoundingClientRect().top;"
                        "if(item&&document.activeElement===item&&top>=0&&top<60)resolve(true);else if(Date.now()-started>2500)resolve(false);"
                        "else setTimeout(check,40);};check();})")
        assert result["data"]["result"] is True

    try:
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 250))")
        initial = _browser(session, "eval", "JSON.stringify({page:document.querySelector('#news-page-number')?.value||null,"
                  "label:document.querySelector('#news-page-label')?.textContent,"
                  "firstDisabled:document.querySelector('#news-page-first')?.disabled,"
                  "lastDisabled:document.querySelector('#news-page-last')?.disabled,"
                  "max:document.querySelector('#news-page-number')?.max,total:document.querySelector('#news-page-number')?.getAttribute('aria-label')})")
        initial_state = json.loads(initial["data"]["result"])
        assert initial_state["page"] == "1"
        assert initial_state["label"].startswith("第 1 / 4 页 · 共 ")
        assert initial_state["label"].endswith(" 条")
        assert initial_state["firstDisabled"] is True
        assert initial_state["lastDisabled"] is False
        assert initial_state["max"] == "4"
        assert initial_state["total"] == "跳转到第几页"

        _browser(session, "eval", "(()=>{const realFetch=window.fetch.bind(window);window.__newsPageRequests=[];window.fetch=(url,options)=>{"
                  "if(String(url).includes('/api/investment-news?'))window.__newsPageRequests.push(String(url));"
                  "return realFetch(url,options);};})()")

        _browser(session, "click", "#news-page-next")
        wait_for_first_item_at_top()
        second_page = _browser(session, "eval", "(()=>{const first=document.querySelector('#news-list > .news-item');"
                  "const request=new URL(window.__newsPageRequests.at(-1),location.origin);return JSON.stringify({"
                  "page:document.querySelector('#news-page-number').value,offset:request.searchParams.get('offset'),"
                  "top:first?.getBoundingClientRect().top,firstDisabled:document.querySelector('#news-page-first').disabled})})()")
        second_state = json.loads(second_page["data"]["result"])
        assert second_state["page"] == "2"
        assert second_state["offset"] == "20"
        assert second_state["top"] is not None and 0 <= second_state["top"] < 60
        assert second_state["firstDisabled"] is False

        _browser(session, "fill", "#news-page-number", "3")
        _browser(session, "click", "#news-page-jump")
        wait_for_first_item_at_top()
        third_page = _browser(session, "eval", "(()=>{const first=document.querySelector('#news-list > .news-item');"
                  "const request=new URL(window.__newsPageRequests.at(-1),location.origin);return JSON.stringify({"
                  "page:document.querySelector('#news-page-number').value,offset:request.searchParams.get('offset'),"
                  "top:first?.getBoundingClientRect().top})})()")
        third_state = json.loads(third_page["data"]["result"])
        assert third_state["page"] == "3"
        assert third_state["offset"] == "40"
        assert third_state["top"] is not None and 0 <= third_state["top"] < 60

        _browser(session, "fill", "#news-page-number", "2")
        _browser(session, "press", "Enter")
        wait_for_first_item_at_top()
        enter_page = _browser(session, "eval", "(()=>{const first=document.querySelector('#news-list > .news-item');"
                  "const request=new URL(window.__newsPageRequests.at(-1),location.origin);return JSON.stringify({"
                  "page:document.querySelector('#news-page-number').value,offset:request.searchParams.get('offset'),"
                  "top:first?.getBoundingClientRect().top})})()")
        enter_state = json.loads(enter_page["data"]["result"])
        assert enter_state["page"] == "2"
        assert enter_state["offset"] == "20"
        assert enter_state["top"] is not None and 0 <= enter_state["top"] < 60

        _browser(session, "click", "#news-page-last")
        wait_for_first_item_at_top()
        last_page = _browser(session, "eval", "(()=>{const first=document.querySelector('#news-list > .news-item');"
                  "const request=new URL(window.__newsPageRequests.at(-1),location.origin);return JSON.stringify({"
                  "page:document.querySelector('#news-page-number').value,offset:request.searchParams.get('offset'),"
                  "top:first?.getBoundingClientRect().top,nextDisabled:document.querySelector('#news-page-next').disabled,"
                  "lastDisabled:document.querySelector('#news-page-last').disabled})})()")
        last_state = json.loads(last_page["data"]["result"])
        assert last_state["page"] == "4"
        assert last_state["offset"] == "60"
        assert last_state["top"] is not None and 0 <= last_state["top"] < 60
        assert last_state["nextDisabled"] is True
        assert last_state["lastDisabled"] is True

        _browser(session, "click", "#news-page-first")
        wait_for_first_item_at_top()
        first_page = _browser(session, "eval", "(()=>{const first=document.querySelector('#news-list > .news-item');"
                  "const request=new URL(window.__newsPageRequests.at(-1),location.origin);return JSON.stringify({"
                  "page:document.querySelector('#news-page-number').value,offset:request.searchParams.get('offset'),"
                  "top:first?.getBoundingClientRect().top,firstDisabled:document.querySelector('#news-page-first').disabled})})()")
        first_state = json.loads(first_page["data"]["result"])
        assert first_state["page"] == "1"
        assert first_state["offset"] == "0"
        assert first_state["top"] is not None and 0 <= first_state["top"] < 60
        assert first_state["firstDisabled"] is True

        _browser(session, "fill", "#news-page-number", "5")
        _browser(session, "click", "#news-page-jump")
        invalid_page = _browser(session, "eval", "JSON.stringify({page:document.querySelector('#news-page-number').value,"
                      "invalid:document.querySelector('#news-page-number').getAttribute('aria-invalid'),"
                      "status:document.querySelector('#news-list-status').textContent,"
                      "requests:window.__newsPageRequests.length})")
        invalid_state = json.loads(invalid_page["data"]["result"])
        assert invalid_state["page"] == "5"
        assert invalid_state["invalid"] == "true"
        assert "1 到 4" in invalid_state["status"]
        assert invalid_state["requests"] == 5
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_persisted_digest_failure_is_transient_but_missing_summary_keeps_inline_error(app_url):
    session = "news-persisted-digest-failure-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url)
    try:
        _browser(session, "eval", "fetch('/__test__/make-digest-unavailable',{method:'POST'}).then(r=>r.json())")
        seeded = _browser(session, "eval", "fetch('/__test__/failed-digest',{method:'POST'}).then(r=>r.json())")
        assert seeded["data"]["result"]["run_id"]
        _browser(session, "open", app_url + "/#/investment-news")
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,350))")
        status = _browser(session, "eval", "JSON.stringify({text:document.querySelector('#news-digest-run-status')?.textContent,"
                        "className:document.querySelector('#news-digest-run-status')?.className,"
                        "digest:document.querySelector('#news-digest')?.textContent})")
        visible = json.loads(status["data"]["result"])
        assert "最近一次定时综述失败" in visible["text"]
        assert "fixture DeepSeek Read timed out" in visible["text"]
        assert "error" in visible["className"]
        assert "当天综述生成失败" in visible["digest"]
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,5200))")
        cleared = _browser(session, "eval", "JSON.stringify({status:document.querySelector('#news-digest-run-status')?.textContent,"
                        "digest:document.querySelector('#news-digest')?.textContent})")
        after_timeout = json.loads(cleared["data"]["result"])
        assert after_timeout["status"] == ""
        assert "当天综述生成失败" in after_timeout["digest"]
        assert "fixture DeepSeek Read timed out" in after_timeout["digest"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_newer_successful_digest_suppresses_historical_failure_on_page_reopen(app_url):
    session = "news-success-suppresses-digest-failure-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url)
    try:
        seeded = _browser(session, "eval", "fetch('/__test__/failed-digest-with-later-success',{method:'POST'}).then(r=>r.json())")
        assert seeded["data"]["result"]["run_id"]
        _browser(session, "open", app_url + "/#/investment-news")
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,350))")
        status = _browser(session, "eval", "JSON.stringify({text:document.querySelector('#news-digest-run-status')?.textContent,"
                        "className:document.querySelector('#news-digest-run-status')?.className,"
                        "digest:document.querySelector('#news-digest')?.textContent})")
        visible = json.loads(status["data"]["result"])
        assert "综述失败" not in visible["text"]
        assert "error" not in visible["className"]
        assert "可用的今日综述 fixture" in visible["digest"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_failure_newer_than_available_digest_only_shows_transient_banner(app_url):
    session = "news-failure-after-available-digest-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url)
    try:
        seeded = _browser(session, "eval", "fetch('/__test__/failed-digest-after-available-summary',{method:'POST'}).then(r=>r.json())")
        assert seeded["data"]["result"]["run_id"]
        _browser(session, "open", app_url + "/#/investment-news")
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,350))")
        state = _browser(session, "eval", "JSON.stringify({status:document.querySelector('#news-digest-run-status')?.textContent,"
                      "digest:document.querySelector('#news-digest')?.textContent})")
        visible = json.loads(state["data"]["result"])
        assert "最近一次定时综述失败" in visible["status"]
        assert "fixture DeepSeek Read timed out" in visible["status"]
        assert "可用的今日综述 fixture" in visible["digest"]
        assert "当天综述生成失败" not in visible["digest"]
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,5200))")
        after_timeout = _browser(session, "eval", "JSON.stringify({status:document.querySelector('#news-digest-run-status')?.textContent,"
                              "digest:document.querySelector('#news-digest')?.textContent})")
        cleared = json.loads(after_timeout["data"]["result"])
        assert cleared["status"] == ""
        assert "可用的今日综述 fixture" in cleared["digest"]
        assert "当天综述生成失败" not in cleared["digest"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_manual_digest_failure_banner_expires_but_inline_error_persists(app_url):
    session = "news-manual-digest-failure-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "eval", "fetch('/__test__/available-digest-only',{method:'POST'}).then(r=>r.json())")
        _browser(session, "eval", "fetch('/__test__/fail-next-digest',{method:'POST'}).then(r=>r.json())")
        _browser(session, "click", "#news-generate-digest")
        _browser(session, "wait", "#news-digest-run-status.error")
        initial = _browser(session, "eval", "document.querySelector('#news-digest-run-status')?.textContent")
        assert "fixture DeepSeek Read timed out" in initial["data"]["result"]
        _browser(session, "eval", "new Promise(resolve=>setTimeout(resolve,5200))")
        after_timeout = _browser(session, "eval", "JSON.stringify({status:document.querySelector('#news-digest-run-status')?.textContent,"
                              "digest:document.querySelector('#news-digest')?.textContent})")
        cleared = json.loads(after_timeout["data"]["result"])
        assert cleared["status"] == ""
        assert "可用的今日综述 fixture" in cleared["digest"]
        assert "当天综述生成失败" not in cleared["digest"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_success_times_stay_visible_while_operation_notices_auto_hide(app_url):
    session = "investment-news-status-" + uuid.uuid4().hex
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "click", "#news-collect")
        _browser(session, "wait", "#news-collection-status.success")
        collect_time = _browser(session, "eval", "document.querySelector('#news-last-collection-success')?.textContent")
        assert collect_time["data"]["result"] != "暂无成功记录"
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 5200))")
        hidden = _browser(session, "eval", "JSON.stringify({notice:document.querySelector('#news-collection-status')?.textContent,"
                  "time:document.querySelector('#news-last-collection-success')?.textContent})")
        hidden_dom = json.loads(hidden["data"]["result"])
        assert hidden_dom["notice"] == ""
        assert hidden_dom["time"] == collect_time["data"]["result"]

        _browser(session, "click", "#news-generate-digest")
        _browser(session, "wait", "#news-digest-run-status.success")
        digest_time = _browser(session, "eval", "document.querySelector('#news-last-digest-success')?.textContent")
        assert digest_time["data"]["result"] != "暂无成功记录"

        _browser(session, "eval", "window.__realFetch=window.fetch.bind(window);window.fetch=(url,options)=>"
                  "String(url).endsWith('/api/investment-news/collect')?Promise.reject(new Error('fixture failure')):window.__realFetch(url,options)")
        _browser(session, "click", "#news-collect")
        _browser(session, "wait", "#news-collection-status.error")
        failure = _browser(session, "eval", "document.querySelector('#news-collection-status')?.textContent")
        assert "fixture failure" in failure["data"]["result"]
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 5200))")
        cleared = _browser(session, "eval", "document.querySelector('#news-collection-status')?.textContent")
        assert cleared["data"]["result"] == ""
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)


def test_watchlist_related_stock_badge_is_separate_below_card_metadata(app_url):
    session = "news-stock-badge-" + uuid.uuid4().hex[:12]
    _browser(session, "open", app_url + "/#/investment-news")
    try:
        _browser(session, "click", '[data-news-kind="watchlist"]')
        _browser(session, "eval", "new Promise(resolve => setTimeout(resolve, 350))")
        result = _browser(session, "eval", "(()=>{const item=[...document.querySelectorAll('#news-list .news-item')].find(node=>node.textContent.includes('长江电力测试资讯'));"
                  "const meta=item?.querySelector('.news-item-meta');const relation=item?.querySelector('.news-item-related-stocks');"
                  "return JSON.stringify({metadata:meta?.textContent||'',related:relation?.textContent||'',"
                  "below:Boolean(meta&&relation&&(meta.compareDocumentPosition(relation)&Node.DOCUMENT_POSITION_FOLLOWING)),"
                  "duplicateTag:[...item?.querySelectorAll('.news-item-tags .news-tag')||[]].some(tag=>tag.textContent==='自选股关联'),"
                  "classes:relation?.className||''});})()")
        card = json.loads(result["data"]["result"])
        assert card["related"] == "自选股关联长江电力"
        assert card["below"] is True
        assert card["duplicateTag"] is False
        assert "关联股票" not in card["metadata"]
        assert "news-item-related-stocks" in card["classes"]
        assert _browser(session, "errors")["data"].get("errors", []) == []
    finally:
        _browser(session, "close", allow_failure=True)
