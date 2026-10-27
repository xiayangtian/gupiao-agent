from pathlib import Path

import webapp.server as server


ROOT = Path(__file__).resolve().parents[2]


def test_index_has_investment_news_route_and_separate_actions():
    html = server._render_index().body.decode("utf-8")

    assert 'href="#/investment-news"' in html
    assert 'id="investment-news-page"' in html
    assert 'id="news-collect"' in html
    assert 'id="news-generate-digest"' in html
    assert 'id="news-digest-day"' in html
    assert 'id="news-sort"' not in html
    assert '<label for="news-page-number">跳至</label>' in html
    assert 'class="news-page-input-group"' in html
    assert 'id="news-page-number" class="news-page-number"' in html
    assert 'class="news-page-jump-suffix" aria-hidden="true">页</span>' in html
    assert '>确定</button>' in html
    assert 'id="news-digest-day-help"' not in html
    assert 'id="news-market-day-controls"' in html
    assert 'data-news-window="market-today"' in html
    assert 'data-news-window="market-yesterday"' in html
    assert 'data-news-window="watchlist-today"' in html
    assert 'id="news-symbol-filter-label"' in html
    assert '股票筛选（市场资讯不可用）' in html
    assert 'id="news-symbol-filter-help"' in html
    assert 'aria-describedby="news-symbol-filter-help"' in html
    assert 'id="news-symbol-filter" aria-label="股票筛选，仅自选股资讯可用" aria-describedby="news-symbol-filter-help" disabled' in html
    assert html.index("investment_news_polling.js") < html.index("investment_news.js")
    assert "/static/investment_news.js?v=" in html


def test_investment_news_controls_have_consistent_accessible_visual_states():
    css = (ROOT / "webapp/static/style.css").read_text(encoding="utf-8")

    assert ".investment-news-actions .btn, .news-watchlist-add-row .btn { min-height: 44px; }" in css
    assert ".news-kind-button.active" in css
    assert ".news-date-shortcuts .btn[aria-pressed=\"true\"]" in css
    assert ".news-digest-controls .badge { align-self: end; margin-bottom: 7px; }" in css
    assert ".news-page-input-group .news-page-jump-suffix { flex: none; order: 0; min-width: 0;" in css
    assert ".news-digest-section-market-themes { grid-template-columns: 1fr;" in css
    assert ".news-digest-section-market-themes { grid-template-columns: repeat(2, minmax(0, 1fr));" not in css
    assert ".news-secondary-control-row { display: grid; grid-template-columns: minmax(0, 360px);" in css
    assert "@media (prefers-reduced-motion: reduce)" in css


def test_news_renderer_uses_text_content_instead_of_api_html():
    script = (ROOT / "webapp/static/investment_news.js").read_text(encoding="utf-8")

    assert ".textContent" in script
    assert ".innerHTML" not in script
    assert "市场主线" in script
    assert "news-digest-section-market-themes" in script
    assert "sort: 'latest'," in script
    assert "sort: state.sort" not in script
    assert "byId('news-sort')" not in script
    assert "正在读取资讯…" not in script
    assert "window.alert('读取资讯失败：'" in script
    assert "setStatus('news-list-status', '读取资讯失败：" not in script
    assert "读取资讯失败：" in script
    css = (ROOT / "webapp/static/style.css").read_text(encoding="utf-8")
    assert ".news-list-status:empty { display: none; }" in css


def test_digest_picker_limits_dates_to_recent_month_and_hides_meta_description():
    script = (ROOT / "webapp/static/investment_news.js").read_text(encoding="utf-8")

    assert "shiftDay(shanghaiToday(), -29)" in script
    assert "day >= firstVisibleDay && day <= shanghaiToday()" in script
    assert "setStatus(statusId, stateText" in script
    assert "!isCollection && run.status === 'succeeded'" in script
    assert "meta.textContent = '';" in script
    assert "noopener noreferrer" in script
