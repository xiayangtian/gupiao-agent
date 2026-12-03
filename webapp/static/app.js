/* ═══════════ 财报分析工具 — 前端逻辑（原生 JS） ═══════════ */

// ═══════════════════════════════════════════════════════════════
// SECTION 0: 工具函数
// ═══════════════════════════════════════════════════════════════

const $ = (sel, ctx) => (ctx || document).querySelector(sel);
const $$ = (sel, ctx) => [...(ctx || document).querySelectorAll(sel)];

function escapeHtml(s) {
  return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;')
    .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function showError(msg) {
  const b = $('#error-banner');
  if (b) { b.textContent = `⚠ ${msg}`; b.classList.remove('hidden'); }
}

function clearError() {
  const b = $('#error-banner');
  if (b) b.classList.add('hidden');
}

// ═══════════════════════════════════════════════════════════════
// SECTION 1: 全局状态
// ═══════════════════════════════════════════════════════════════

const STATE = {
  currentPage: 'home',

  // AI / Health
  aiConfigured: false,

  // Analysis page
  pendingSearch: null,      // 首页快捷搜索 → 分析页自动查询
  selected: null,
  selectedReport: null,
  analysisCache: {},        // 两个页面共享："code:period" -> { status, taskId?, data?, error?, dims? }
  analysisPolls: {},        // taskId -> true，防止恢复/切页时重复轮询
  analysisRestoreStarted: false,
  analysisDimensions: [],   // GET /api/analysis/interests 返回的可选关注方向
  currentReports: [],
  downloading: {},          // "code:period" -> true（财报下载中，按钮转圈）

  // History page
  historyItems: [],
  historyCollapsed: {},      // code -> true（历史记录公司分组收起）
  historySelected: null,
  pendingHistoryReport: null, // 财报页跳转历史页后待自动选中的 {code, period}
  historyAnalysisByReport: {}, // "code:period" -> 上次关注方向，用于重新分析默认勾选
  historyView: 'analysis',       // 历史详情当前 Tab
  chatFocusReport: null,        // {code, period, company} 历史记录跳转：聚焦该报告（提升 RAG 权重）

  // Chart instances
  charts: { revenue: null, ratio: null, visualizations: null },

  // Request dedup
  reqIds: { reports: 0, analyze: 0, qa: 0, suggestions: 0 },
};

var analysisTaskRegistry = window.AnalysisWorkflow.createAnalysisTaskRegistry(window.localStorage);

window.addEventListener('storage', function (event) {
  if (!analysisTaskRegistry.applyStorageEvent(event)) return;
  analysisTaskRegistry.active().forEach(function (task) {
    var key = analysisKey(task.code, task.period);
    if (!STATE.analysisCache[key]) {
      STATE.analysisCache[key] = {
        status: 'running', taskId: task.taskId,
        data: { stage: 'pending', activeTab: 'quick', sections: [], lastEventId: 0 },
      };
      task = Object.assign({}, task, { lastEventId: 0 });
    }
    analysisStreamController.connect(analysisTaskUrls(task));
    refreshAnalysisViews(task.code, task.period);
  });
});

var pdfViewer = window.PdfViewer ? window.PdfViewer.createController(document) : null;

const TYPE_LABEL = { annual: '年报', semi_annual: '半年报', quarterly: '季报' };

// ═══════════════════════════════════════════════════════════════
// SECTION 2: 路由器
// ═══════════════════════════════════════════════════════════════

function initRouter() {
  window.addEventListener('hashchange', handleRoute);
  handleRoute();
}

function handleRoute() {
  if (pdfViewer) pdfViewer.exit(false);
  const hash = window.location.hash || '#/home';
  const page = hash.replace('#/', '') || 'home';

  // Hide all pages
  $$('.page').forEach(function (p) { p.classList.add('hidden'); });

  // Show target
  var target = document.getElementById('page-' + page);
  if (target) {
    target.classList.remove('hidden');
    STATE.currentPage = page;
  }

  // Nav active
  $$('.nav-link').forEach(function (link) {
    link.classList.toggle('active', link.getAttribute('href') === hash);
  });

  // 图表实例挂在页面容器内，离开前先回收，返回时由页面初始化重新渲染并挂载。
  destroyAllCharts();

  // Page init
  if (page === 'home') initHomePage();
  if (page === 'analysis') initAnalysisPage();
  if (page === 'history') initHistoryPage();
  if (page === 'rag') initRagPage();
  if (page === 'chat') initChatPage();
  if (page === 'investment-news' && typeof window.initInvestmentNewsPage === 'function') {
    window.initInvestmentNewsPage();
  }
}

// ═══════════════════════════════════════════════════════════════
// SECTION 2.1: 全局健康检查
// ═══════════════════════════════════════════════════════════════

async function loadHealth() {
  try {
    var res = await fetch('/api/health');
    var h = await res.json();
    STATE.aiConfigured = h.ai_key_configured;
    var badge = $('#ai-status');
    if (badge) {
      badge.textContent = h.ai_key_configured ? 'AI 已连接' : 'AI 未配置';
      badge.className = 'badge ' + (h.ai_key_configured ? 'badge-ok' : 'badge-warn');
    }
    return h;
  } catch (_) { return null; }
}

// ═══════════════════════════════════════════════════════════════
// SECTION 3: 首页
// ═══════════════════════════════════════════════════════════════

async function initHomePage() {
  var h = await loadHealth();
  // 本地报告 / 已完成分析
  try {
    var res = await fetch('/api/history');
    var data = await res.json();
    var items = data.items || [];
    $('#stat-reports').textContent = items.length;
    $('#stat-analyzed').textContent = items.filter(function (i) { return i.has_analysis; }).length;
  } catch (_) {
    $('#stat-reports').textContent = '—';
    $('#stat-analyzed').textContent = '—';
  }
  // RAG 知识库状态（启用时显示片段总数）
  try {
    var ragRes = await fetch('/api/rag/status');
    var rag = await ragRes.json();
    $('#stat-rag').textContent = rag.enabled === false ? '未启用' : (rag.ready ? (rag.total_chunks || 0) : '待准备');
  } catch (_) {
    $('#stat-rag').textContent = '—';
  }
  // 问答会话数
  try {
    var sessRes = await fetch('/api/chat/sessions');
    var sess = await sessRes.json();
    $('#stat-sessions').textContent = (sess.sessions || []).length;
  } catch (_) {
    $('#stat-sessions').textContent = '—';
  }
  $('#stat-ai').textContent = (h && h.ai_key_configured) ? '已连接' : '未配置';
}

// 首页快捷搜索：跳转分析页并自动查询
var homeStockInput = $('#home-stock-input');
var homeStockBtn = $('#home-stock-btn');
if (homeStockInput) {
  homeStockInput.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') goHomeSearch();
  });
}
if (homeStockBtn) {
  homeStockBtn.addEventListener('click', function () { goHomeSearch(); });
}
function goHomeSearch() {
  var val = homeStockInput ? homeStockInput.value.trim() : '';
  if (!val) return;
  STATE.pendingSearch = val;
  window.location.hash = '#/analysis';
}

// ═══════════════════════════════════════════════════════════════
// SECTION 4: 分析页
// ═══════════════════════════════════════════════════════════════

// ── 自动补全 ──

var debounceTimer = null;
var stockInput = $('#stock-input');
if (stockInput) {
  stockInput.addEventListener('input', function (e) {
    clearTimeout(debounceTimer);
    var q = e.target.value.trim();
    if (!q) { $('#suggestions').classList.add('hidden'); return; }
    debounceTimer = setTimeout(function () {
      fetch('/api/companies?q=' + encodeURIComponent(q))
        .then(function (r) { return r.json(); })
        .then(function (data) { renderSuggestions(data.results || []); })
        .catch(function () {});
    }, 300);
  });
}

function renderSuggestions(list) {
  var box = $('#suggestions');
  if (!list.length) { box.classList.add('hidden'); return; }
  box.innerHTML = list.map(function (s) {
    return '<div class="suggestion" data-code="' + s.code + '" data-name="' + escapeHtml(s.name) + '">'
      + '<span>' + escapeHtml(s.name) + '</span><span class="code">' + s.code + '</span></div>';
  }).join('');
  box.classList.remove('hidden');
}

var sugBox = $('#suggestions');
if (sugBox) {
  sugBox.addEventListener('click', function (e) {
    var el = e.target.closest('.suggestion');
    if (!el) return;
    selectStock(el.dataset.code, el.dataset.name);
  });
}

function selectStock(code, name) {
  STATE.selected = { code: code, name: name };
  var input = $('#stock-input');
  if (input) input.value = name + ' ' + code;
  $('#suggestions').classList.add('hidden');
  loadReports();
}

// ── 查询财报列表 ──

var searchBtn = $('#search-btn');
if (searchBtn) searchBtn.addEventListener('click', loadReports);

async function initAnalysisPage() {
  clearError();
  loadHealth();
  loadAnalysisDimensions();
  // 首页快捷搜索直达：自动填入搜索框并查询
  if (STATE.pendingSearch) {
    var val = STATE.pendingSearch;
    STATE.pendingSearch = null;
    var inp = $('#stock-input');
    if (inp) inp.value = val;
    await loadReports();
  } else if (!STATE.selected && !STATE.analysisRestoreStarted) {
    var active = analysisTaskRegistry.active();
    if (active.length) {
      STATE.analysisRestoreStarted = true;
      await restoreAnalysisSelection(active[active.length - 1]);
    }
  } else if (STATE.selected && STATE.selectedReport) {
    // 切页已销毁图表实例，返回时必须按当前选择重新渲染并重新挂载。
    renderAnalysisPanel(analysisKey(STATE.selected.code, STATE.selectedReport.period));
  }
}

async function restoreAnalysisSelection(task) {
  var inp = $('#stock-input');
  if (inp) inp.value = (task.company ? task.company + ' ' : '') + task.code;
  var year = parseInt(String(task.period).slice(0, 4), 10);
  if (year) {
    var startInput = $('#year-start'), endInput = $('#year-end');
    if (startInput && parseInt(startInput.value, 10) > year) startInput.value = year;
    if (endInput && parseInt(endInput.value, 10) < year) endInput.value = year;
  }
  await loadReports();
  if (STATE.currentPage === 'analysis'
      && STATE.currentReports.some(function (report) { return report.period === task.period; })) {
    await selectReport(task.period);
  }
}

async function loadReports() {
  var val = ($('#stock-input').value || '').trim();
  var code = '', name = '';
  val.split(/[\s,，]+/).forEach(function (p) {
    if (/^\d{6}$/.test(p)) code = p;
    else if (p) name = p;
  });
  if (!code) { showError('请输入 6 位股票代码（如 600900）或从下拉中选择'); return; }
  STATE.selected = { code: code, name: name || code };

  var start = ($('#year-start').value || '2023') + '-01-01';
  var end = ($('#year-end').value || '2025') + '-12-31';
  clearError();
  STATE.selectedReport = null;
  var pt = $('#preview-title');
  if (pt) pt.textContent = '';
  var pf = $('#pdf-frame');
  if (pf) pf.src = 'about:blank';
  updateAnalysisState();

  var reqId = ++STATE.reqIds.reports;
  try {
    var res = await fetch('/api/companies/' + code + '/reports?start=' + start + '&end=' + end);
    var data = await res.json();
    if (STATE.reqIds.reports !== reqId) return;
    if (!res.ok) { showError('查询失败（' + res.status + '）：' + (data.detail || '')); return; }
    STATE.selected.name = data.name || STATE.selected.name;
    var sl = $('#stock-label');
    if (sl) sl.textContent = '（' + (data.name || code) + '）';
    STATE.currentReports = data.reports || [];
    renderReports(STATE.currentReports);
    // 刷新本地已分析标记，确保「重新分析」/「查看本地分析」状态准确
    await loadHistoryItemsSilent();
    updateAnalysisState();
  } catch (err) { showError('查询出错：' + err.message); }
}

function renderReports(list) {
  var sorted = [].concat(list).sort(function (a, b) { return b.period.localeCompare(a.period); });
  var rl = $('#report-list');
  if (!rl) return;
  var selCode = STATE.selected ? STATE.selected.code : '';
  rl.innerHTML = sorted.map(function (r) {
    var dlKey = selCode + ':' + r.period;
    var task = STATE.analysisCache[analysisKey(selCode, r.period)];
    var taskRunning = task && (task.status === 'pending' || task.status === 'running');
    var markHtml = r.downloaded ? '✓'
      : (STATE.downloading && STATE.downloading[dlKey])
        ? '<span class="mark-spinner"></span>'
        : '↧';
    return '<div class="report-item" data-period="' + r.period + '">'
      + '<span class="tag tag-' + r.type + '">' + (TYPE_LABEL[r.type] || escapeHtml(r.type)) + '</span>'
      + '<span class="title">' + escapeHtml(r.title || r.period) + '</span>'
      + (taskRunning ? '<span class="mark-analyzed">分析中</span>'
          : (r.analyzed ? '<span class="mark-analyzed">已分析</span>' : ''))
      + (r.analyzed
          ? '<button class="reanalyze-mini" data-period="' + r.period + '" title="重新触发 AI 分析">重新分析</button>'
          : '')
      + '<span class="mark">' + markHtml + '</span>'
      + '</div>';
  }).join('');
  $$('.report-item', rl).forEach(function (el) {
    el.addEventListener('click', function () { selectReport(el.dataset.period); });
  });
  // 行内「重新分析」小按钮：点击直接触发，不冒泡到行选中
  $$('.reanalyze-mini', rl).forEach(function (btn) {
    btn.addEventListener('click', function (e) {
      e.stopPropagation();
      selectReport(btn.dataset.period);
      startAnalysis();
    });
  });
}

function showPdfLoading(text) {
  var box = $('#pdf-loading');
  if (!box) return;
  var label = box.querySelector ? box.querySelector('span:last-child') : null;
  if (label && text) label.textContent = text;
  box.classList.remove('hidden');
}

function hidePdfLoading() {
  var box = $('#pdf-loading');
  if (box) box.classList.add('hidden');
}

async function selectReport(period) {
  if (!STATE.selected) return;
  var rl = $('#report-list');
  if (rl) {
    $$('.report-item', rl).forEach(function (el) {
      el.classList.toggle('selected', el.dataset.period === period);
    });
  }
  STATE.selectedReport = { period: period };
  var pt = $('#preview-title');
  if (pt) pt.textContent = STATE.selected.name + ' ' + period;
  var code = STATE.selected.code;
  var key = code + ':' + period;
  var pf = $('#pdf-frame');
  if (pf) {
    pf.onload = function () { hidePdfLoading(); };
  }
  // 未下载：先下载（按钮转圈 → 打钩）再加载预览；已下载直接预览
  var local = null;
  (STATE.currentReports || []).forEach(function (r) {
    if (r.period === period && r.downloaded) local = r;
  });
  if (local) {
    hidePdfLoading();
    if (pf) pf.src = '/api/reports/' + code + '/' + period + '.pdf';
  } else {
    await downloadAndPreview(code, period, key, pf);
  }
  renderAnalysisPanel(analysisKey(code, period));
  updateAnalysisState();
}

// 下载完成：打钩 + 加载预览
function finishDownload(code, period, key, pf) {
  STATE.downloading = STATE.downloading || {};
  STATE.downloading[key] = false;
  var selected = STATE.selected && STATE.selectedReport ? {
    code: STATE.selected.code,
    period: STATE.selectedReport.period,
  } : null;
  var effect = window.AnalysisWorkflow.downloadCompletionEffect(selected, code, period);
  if (effect.sameCompany) {
    (STATE.currentReports || []).forEach(function (r) {
      if (r.period === period) r.downloaded = true;
    });
    renderReports(STATE.currentReports);
  }
  // 下载期间若用户已切换报告，不用旧任务覆盖当前预览。
  var previewUrl = effect.sameReport
    ? window.AnalysisWorkflow.downloadedPdfPreviewUrl(selected, code, period, Date.now()) : null;
  if (pf && previewUrl && pf.getAttribute('src') !== previewUrl) pf.src = previewUrl;
  if (effect.sameReport) hidePdfLoading();
}

// 下载财报：转圈 → 打钩 → 预览（幂等）
async function downloadAndPreview(code, period, key, pf) {
  STATE.downloading = STATE.downloading || {};
  if (STATE.downloading[key]) return;   // 已在下载中
  STATE.downloading[key] = true;
  renderReports(STATE.currentReports);  // 立即显示转圈
  showPdfLoading('正在下载财报…');       // 预览区明显提示
  var res;
  try {
    res = await fetch('/api/reports/' + code + '/' + period + '/download', { method: 'POST' });
  } catch (err) {
    failReportDownload(code, period, key, '网络请求失败');
    return;
  }
  if (res.ok) {
    finishDownload(code, period, key, pf);
    return;
  }

  var selected = STATE.selected && STATE.selectedReport ? {
    code: STATE.selected.code,
    period: STATE.selectedReport.period,
  } : null;
  // 仅兼容明确缺少 POST 端点的旧服务；并再次确认原报告仍在选中。
  var fallbackUrl = window.AnalysisWorkflow.pdfDownloadFallbackUrl(
    selected, code, period, res.status, Date.now()
  );
  if (fallbackUrl && pf) {
    pf.onload = function () {
      pf.onload = null;
      finishDownload(code, period, key, pf);
    };
    pf.src = fallbackUrl;
    return;
  }
  failReportDownload(code, period, key, 'HTTP ' + res.status);
}

function failReportDownload(code, period, key, message) {
  STATE.downloading = STATE.downloading || {};
  STATE.downloading[key] = false;
  var selected = STATE.selected && STATE.selectedReport ? {
    code: STATE.selected.code,
    period: STATE.selectedReport.period,
  } : null;
  var effect = window.AnalysisWorkflow.downloadCompletionEffect(selected, code, period);
  if (effect.sameCompany) renderReports(STATE.currentReports);
  if (effect.sameReport) {
    hidePdfLoading();
    showError('财报下载失败：' + message);
  }
}

function updateAnalysisState() {
  var key = analysisKey(
    STATE.selected && STATE.selected.code,
    STATE.selectedReport && STATE.selectedReport.period
  );
  var task = STATE.analysisCache[key];
  var isAnalyzing = task && (task.status === 'pending' || task.status === 'running');
  var ready = STATE.aiConfigured && !!STATE.selectedReport && !isAnalyzing;
  var ab = $('#analyze-btn'), gotoChat = $('#analysis-qa-goto-btn');
  var local = findLocalAnalysis(
    STATE.selected && STATE.selected.code,
    STATE.selectedReport && STATE.selectedReport.period
  );
  if (ab) {
    ab.disabled = !ready;
    ab.setAttribute('aria-busy', isAnalyzing ? 'true' : 'false');
    // 已分析过的报告支持一键重新触发分析；运行中明确反馈并防重复提交。
    ab.textContent = isAnalyzing ? '分析中…' : (local ? '重新分析' : '开始分析');
  }
  if (gotoChat) gotoChat.disabled = !STATE.selectedReport;

  var vlb = $('#view-local-btn');
  if (vlb) vlb.classList.toggle('hidden', !local);
}

function findLocalAnalysis(code, period) {
  if (!code || !period) return null;
  var match = null;
  (STATE.historyItems || []).forEach(function (item) {
    if (item.code === code && item.period === period && item.has_analysis) {
      match = item;
    }
  });
  return match;
}

var viewLocalBtn = $('#view-local-btn');
if (viewLocalBtn) {
  viewLocalBtn.addEventListener('click', function () {
    var local = findLocalAnalysis(
      STATE.selected && STATE.selected.code,
      STATE.selectedReport && STATE.selectedReport.period
    );
    if (!local) return;
    window.AnalysisWorkflow.goToHistoryReport(STATE, local, function (hash) {
      window.location.hash = hash;
    });
  });
}

// ── 分析任务 ──

var analyzeBtn = $('#analyze-btn');
if (analyzeBtn) {
  analyzeBtn.addEventListener('click', function () { startAnalysis(); });
}
var analysisInterestOpen = $('#analysis-interest-open');
if (analysisInterestOpen) {
  analysisInterestOpen.addEventListener('click', function () { startAnalysis(); });
}

async function submitAnalysis(code, period, interests) {
  var res = await fetch(
    '/api/reports/' + code + '/' + period + '/analyze',
    { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ interests: interests }) });
  if (res.ok) return res.json();
  // 非 JSON 错误响应（如 500 HTML 错误页）不能再次触发解析异常；
  // 统一在此转成可读错误信息供上层展示“分析失败：xxx”。
  var bodyText = '';
  try { bodyText = await res.text(); } catch (_) { /* 网络中断时无响应体 */ }
  throw new Error(window.AnalysisWorkflow.analysisErrorMessage(
    res.status, res.headers.get('content-type') || '', bodyText
  ));
}

function showRetryBtn(container, btnId, label, onClick) {
  if (!container) return;
  var btn = document.createElement('button');
  btn.id = btnId;
  btn.className = 'btn primary full-btn';
  btn.textContent = label;
  btn.addEventListener('click', onClick);
  container.appendChild(btn);
}

function analysisKey(code, period) { return code + ':' + period; }

function analysisTaskUrls(task) {
  task.statusUrl = task.statusUrl || '/api/tasks/' + task.taskId;
  task.eventUrl = task.eventUrl || '/api/analysis/tasks/' + task.taskId + '/events';
  return task;
}

function terminalEventStatus(type) {
  if (type === 'job.failed') return 'failed';
  if (type === 'job.cancelled') return 'cancelled';
  if (type === 'job.completed' || type === 'job.partial') return 'done';
  return null;
}

async function finishAnalysisTask(task, status) {
  var key = analysisKey(task.code, task.period);
  var cached = STATE.analysisCache[key];
  if (!cached || cached.finalized) return;
  cached.finalized = true;
  analysisTaskRegistry.remove(task.code, task.period);
  await loadHistoryItemsSilent();
  var currentReports = STATE.selected && STATE.selected.code === task.code
    ? STATE.currentReports : [];
  var reconciled = window.AnalysisWorkflow.reconcileAnalysisTerminal({
    code: task.code, period: task.period, status: status,
    reports: currentReports, historyItems: STATE.historyItems,
    historySelected: STATE.historySelected,
  });
  if (STATE.selected && STATE.selected.code === task.code) STATE.currentReports = reconciled.reports;
  STATE.historySelected = reconciled.historySelected;
  refreshAnalysisViews(task.code, task.period);
  renderHistoryList(STATE.historyFiltered || STATE.historyItems);
}

function receiveAnalysisEvent(task, event) {
  var key = analysisKey(task.code, task.period);
  var cached = STATE.analysisCache[key] || { status: 'running', taskId: task.taskId };
  cached.data = window.AnalysisWorkflow.applyAnalysisEvent(cached.data || {}, event);
  cached.taskId = task.taskId;
  cached.status = terminalEventStatus(event.type) || 'running';
  if (event.payload && event.payload.error) cached.error = event.payload.error;
  STATE.analysisCache[key] = cached;
  analysisTaskRegistry.track({
    taskId: task.taskId, code: task.code, period: task.period,
    analysisId: task.analysisId || '', stage: cached.data.stage || cached.status,
    lastEventId: cached.data.lastEventId || 0, updatedAt: new Date().toISOString(),
  });
  refreshAnalysisViews(task.code, task.period);
  if (cached.status !== 'running') finishAnalysisTask(task, cached.status);
}

function receiveAnalysisSnapshot(task, snapshot) {
  var key = analysisKey(task.code, task.period);
  var cached = STATE.analysisCache[key] || { taskId: task.taskId, data: {} };
  cached.data = window.AnalysisWorkflow.mergeSnapshot(cached.data || {}, snapshot || {});
  cached.status = snapshot.status === 'done' || snapshot.status === 'partial'
    ? 'done' : (snapshot.status || 'running');
  cached.error = snapshot.error || cached.error;
  STATE.analysisCache[key] = cached;
  refreshAnalysisViews(task.code, task.period);
  if (cached.status !== 'running' && cached.status !== 'pending') {
    finishAnalysisTask(task, cached.status);
  }
}

var analysisStreamController = window.AnalysisWorkflow.createAnalysisStreamController({
  EventSourceClass: window.EventSource,
  fetchSnapshot: async function (task) {
    var response = await fetch(analysisTaskUrls(task).statusUrl);
    if (!response.ok) throw new Error('HTTP ' + response.status);
    return response.json();
  },
  onEvent: receiveAnalysisEvent,
  onSnapshot: receiveAnalysisSnapshot,
});

window.addEventListener('beforeunload', function () { analysisStreamController.closeAll(); });

function isCurrentAnalysis(code, period) {
  return STATE.selected && STATE.selected.code === code
    && STATE.selectedReport && STATE.selectedReport.period === period;
}

function renderAnalysisPanel(key) {
  var ar = $('#analyze-result');
  if (!ar) return;
  clearAnalysisVisualizations();
  var st = STATE.analysisCache[key];
  if (!st) { ar.innerHTML = ''; updateBackgroundAnalysisStatus(null); return; }
  var progressive = st.data && (Number(st.data.schema_version) >= 3 || st.data.quick
    || Array.isArray(st.data.sections) || st.data.stage);
  updateBackgroundAnalysisStatus(st);
  if ((st.status === 'pending' || st.status === 'running') && progressive) {
    ar.innerHTML = window.AnalysisWorkflow.renderProgressiveAnalysis(
      st.data, { evidenceAnchor: 'analysis-evidence-main' }
    ) + '<p class="hint analysis-deep-hint">快速结论会先展示；详细主题仍在后台分析，完成后会自动补充。</p>'
      + '<button id="stop-analyze-btn" class="btn danger full-btn">⏹ 停止分析</button>';
    bindProgressiveTabs(ar, key);
    mountAnalysisVisualizations(ar, st.data, false);
    var stopBtn = $('#stop-analyze-btn');
    if (stopBtn) stopBtn.addEventListener('click', function () { stopAnalysis(key, st.taskId); });
  } else if (st.status === 'pending' || st.status === 'running') {
    ar.innerHTML = renderAnalysisProgress(st)
      + '<button id="stop-analyze-btn" class="btn danger full-btn">⏹ 停止分析</button>';
    var stopBtn = $('#stop-analyze-btn');
    if (stopBtn) {
      stopBtn.addEventListener('click', function () { stopAnalysis(key, st.taskId); });
    }
  } else if (st.status === 'cancelled') {
    ar.innerHTML = '<div class="hint">⏹ 分析已停止' + (st.error ? '：' + escapeHtml(st.error) : '') + '</div>';
  } else if (st.status === 'failed') {
    ar.innerHTML = '<div class="error-card">分析失败：' + escapeHtml(st.error || '未知错误') + '</div>';
    showRetryBtn(ar, 'retry-analyze-btn', '重新分析', function () { startAnalysis(); });
  } else if (st.status === 'done') {
    if (progressive) {
      ar.innerHTML = window.AnalysisWorkflow.renderProgressiveAnalysis(
        st.data || {}, { evidenceAnchor: 'analysis-evidence-main' }
      );
      bindProgressiveTabs(ar, key);
      mountAnalysisVisualizations(ar, st.data, false);
    } else {
      ar.innerHTML = renderReport(st.data || {});
      bindDimTabs(ar);
    }
    if (st.data && st.data.markdown_path) {
      ar.insertAdjacentHTML('afterbegin',
        '<div class="hint" style="text-align:left">✅ 已保存：' + escapeHtml(st.data.markdown_path) + '</div>');
    }
  }
}

function analysisStageText(stage) {
  return {
    pending: '等待开始分析', fast_processing: '正在提取数据并生成快速结论',
    fast_ready: '快速结论已就绪，详细分析在后台继续',
    deep_processing: '正在校验证据并生成详细主题',
    completed: '详细分析已完成', partial: '分析已完成，部分内容因证据不足未展示',
    failed: '分析失败', cancelled: '分析已停止'
  }[stage] || '正在分析报告';
}

function updateBackgroundAnalysisStatus(task) {
  var box = $('#analysis-background-status');
  if (!box) return;
  if (!task) { box.classList.add('hidden'); box.innerHTML = ''; return; }
  var stage = task.data && task.data.stage || task.status;
  var active = task.status === 'pending' || task.status === 'running';
  box.classList.toggle('hidden', !active && task.status === 'done');
  box.setAttribute('aria-busy', active ? 'true' : 'false');
  box.innerHTML = '<span class="analysis-background-dot" aria-hidden="true"></span>'
    + '<span><strong>' + escapeHtml(analysisStageText(stage)) + '</strong>'
    + (active ? '<small>可以切换页面，任务会继续运行并自动同步结果。</small>' : '')
    + '</span>';
}

function openHistoryEvidencePdfPage(page) {
  var item = STATE.historySelected;
  if (!item || !item.pdf_filename || !Number.isInteger(page) || page < 1) return false;
  setHistoryView('pdf');
  var frame = $('#history-pdf-frame');
  if (!frame) return false;
  frame.src = '/api/history-pdf/' + encodeURIComponent(item.pdf_filename)
    + '?jump=' + encodeURIComponent(Date.now()) + '#page=' + page;
  if (frame.focus) frame.focus();
  return true;
}

function parseChatPdfLink(link) {
  if (!link || typeof URL !== 'function') return null;
  var rawUrl = link.getAttribute('data-chat-pdf-url') || '';
  var url;
  try { url = new URL(rawUrl, window.location.origin); } catch (_) { return null; }
  if (url.origin !== window.location.origin || !url.pathname.startsWith('/api/history-pdf/')) return null;
  var encodedName = url.pathname.slice('/api/history-pdf/'.length);
  if (!encodedName || encodedName.indexOf('/') !== -1) return null;
  var filename;
  try { filename = decodeURIComponent(encodedName); } catch (_) { return null; }
  if (!filename || filename.indexOf('/') !== -1 || filename.indexOf('\\') !== -1
      || filename !== filename.split(/[\\/]/).pop() || !/\.pdf$/i.test(filename)) return null;
  var hashPage = new URLSearchParams(url.hash.replace(/^#/, '')).get('page');
  var page = Number(link.dataset.chatPdfPage || hashPage || (link.dataset.chatPdfHome ? 1 : 0));
  if (!Number.isInteger(page) || page < 1) return null;
  return { filename: filename, page: page };
}

function showHistoryPdfUnavailable(message) {
  STATE.historySelected = null;
  var tabs = $('#history-view-tabs');
  if (tabs) tabs.classList.add('hidden');
  setHistoryView('analysis');
  var frame = $('#history-pdf-frame');
  if (frame) frame.src = 'about:blank';
  var title = $('#history-detail-title');
  if (title) title.textContent = 'PDF 暂不可用';
  var detail = $('#history-detail');
  if (detail) {
    detail.textContent = message;
    detail.setAttribute('role', 'status');
  }
  renderHistoryList(STATE.historyItems || []);
}

async function openChatPdfInHistory(link) {
  var target = parseChatPdfLink(link);
  if (!target) {
    showHistoryPdfUnavailable('此 PDF 链接无效，无法在历史记录中定位。');
    return false;
  }
  if (window.location.hash !== '#/history') {
    await new Promise(function (resolve) {
      window.addEventListener('hashchange', resolve, { once: true });
      window.location.hash = '#/history';
    });
  }
  await loadHistoryItems();
  var item = (STATE.historyItems || []).find(function (entry) {
    return entry && entry.pdf_filename === target.filename;
  });
  if (!item) {
    showHistoryPdfUnavailable('此 PDF 已不在本地历史记录中，无法定位原文。');
    return false;
  }
  await selectHistoryItem(item.code, item.period);
  if (!openHistoryEvidencePdfPage(target.page)) {
    showHistoryPdfUnavailable('此 PDF 页码无法定位，请从历史记录重新打开报告。');
    return false;
  }
  return true;
}

document.addEventListener('click', function (event) {
  var link = event.target && event.target.closest
    ? event.target.closest('#chat-history .chat-pdf-page') : null;
  if (!link) return;
  event.preventDefault();
  openChatPdfInHistory(link).catch(function () {
    showHistoryPdfUnavailable('打开 PDF 原文失败，请从历史记录重新尝试。');
  });
});

function clearAnalysisVisualizations() {
  var charts = STATE.charts.visualizations;
  if (!charts) return;
  var visualizer = window.AnalysisVisualizations;
  if (visualizer && typeof visualizer.destroy === 'function') {
    window.AnalysisVisualizations.destroy(charts);
  } else if (typeof charts.forEach === 'function') {
    charts.forEach(function (chart) {
      if (chart && typeof chart.destroy === 'function') chart.destroy();
    });
    if (typeof charts.clear === 'function') charts.clear();
  }
  STATE.charts.visualizations = null;
}

function mountAnalysisVisualizations(container, data, isHistory) {
  var visualizer = window.AnalysisVisualizations;
  clearAnalysisVisualizations();
  if (!visualizer || typeof visualizer.mount !== 'function') return;
  STATE.charts.visualizations = window.AnalysisVisualizations.mount(container, data && data.visualizations, {
    onEvidencePage: function (page) {
      if (isHistory) {
        openHistoryEvidencePdfPage(page);
      } else if (container) {
        container.dispatchEvent(new CustomEvent('analysis:evidence-page', {
          bubbles: true, detail: { page: page }
        }));
      }
    }
  });
}

function bindProgressiveTabs(container, key) {
  if (!container) return;
  // 容器常驻只绑定一次监听，但当前报告 key 必须每次渲染刷新，
  // 否则切换报告后 Tab 会继续操作上一份报告的状态。
  container.dataset.progressiveKey = key;
  if (container.dataset.progressiveTabsBound) return;
  container.dataset.progressiveTabsBound = '1';
  container.addEventListener('click', function (event) {
    var currentKey = container.dataset.progressiveKey;
    var citation = event.target && event.target.closest
      ? event.target.closest('.analysis-evidence-link') : null;
    if (citation) {
      var targetId = (citation.getAttribute('href') || '').slice(1);
      var target = targetId ? document.getElementById(targetId) : null;
      var pageButton = target && target.querySelector
        ? target.querySelector('[data-evidence-page]') : null;
      if (container.id === 'history-detail' && pageButton) {
        event.preventDefault();
        openHistoryEvidencePdfPage(Number(pageButton.dataset.evidencePage));
        return;
      }
      var details = target && target.closest ? target.closest('details') : null;
      if (details) details.open = true;
      if (target && target.scrollIntoView) {
        event.preventDefault();
        target.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
      }
      if (target && target.focus) target.focus({ preventScroll: true });
      return;
    }
    var evidenceButton = event.target && event.target.closest
      ? event.target.closest('[data-evidence-page]') : null;
    // 历史详情也复用 Tab 委托，但其 PDF 预览与主分析页不同；
    // 仅主分析结果容器可驱动 #pdf-frame 的页码定位。
    if (evidenceButton) {
      var page = Number(evidenceButton.dataset.evidencePage);
      if (container.id === 'history-detail') {
        openHistoryEvidencePdfPage(page);
      } else if (container.id === 'analyze-result') {
        container.dispatchEvent(new CustomEvent('analysis:evidence-page', {
          bubbles: true, detail: { page: page }
        }));
      }
      return;
    }
    var tab = event.target && event.target.closest
      ? event.target.closest('[data-analysis-tab]') : null;
    if (!tab || !STATE.analysisCache[currentKey] || !STATE.analysisCache[currentKey].data) return;
    STATE.analysisCache[currentKey].data.activeTab = tab.dataset.analysisTab;
    STATE.analysisCache[currentKey].data.hasNewFindings = false;
    renderAnalysisPanel(currentKey);
    if (STATE.historySelected && analysisKey(
      STATE.historySelected.code, STATE.historySelected.period
    ) === currentKey) renderHistoryAnalysisState(STATE.historySelected);
  });
}

function openEvidencePdfPage(event) {
  var selected = STATE.selected && STATE.selectedReport ? {
    code: STATE.selected.code, period: STATE.selectedReport.period
  } : null;
  var url = window.AnalysisWorkflow.evidencePdfPreviewUrl(
    selected, event.detail && event.detail.page, Date.now()
  );
  var frame = $('#pdf-frame');
  if (!url || !frame) return;
  frame.src = url;
  var preview = document.querySelector('.preview-panel');
  if (preview && preview.scrollIntoView) {
    preview.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
  }
  if (frame.focus) frame.focus();
}

document.addEventListener('analysis:evidence-page', openEvidencePdfPage);

// ── 关注方向：首次分析和重新分析共用同一个多选弹窗 ──

// 服务端不可用时的兜底关注方向（与后端内置默认一致）
var FALLBACK_DIMENSIONS = [
  { id: 'financial_overview', name: '财务概览', default: true },
  { id: 'cash_flow', name: '现金流', default: true },
  { id: 'risks', name: '风险', default: true },
  { id: 'earnings_quality', name: '盈利质量', default: false },
  { id: 'business', name: '经营变化', default: false },
  { id: 'governance', name: '治理', default: false },
  { id: 'industry_position', name: '行业位置', default: false }
];

async function loadAnalysisDimensions() {
  var dimsBox = $('#dims');
  if (STATE.analysisDimensions && STATE.analysisDimensions.length) {
    if (dimsBox) renderDimensionCheckboxes();
    updateAnalysisInterestSummary();
    return STATE.analysisDimensions;
  }
  var items = [];
  try {
    var res = await fetch('/api/analysis/interests');
    if (res.ok) {
      var data = await res.json();
      items = data.interests || [];
    }
  } catch (_) { /* 网络异常走兜底清单 */ }
  STATE.analysisDimensions = items.length ? items : FALLBACK_DIMENSIONS;
  if (dimsBox) renderDimensionCheckboxes();
  updateAnalysisInterestSummary();
  return STATE.analysisDimensions;
}

function updateAnalysisInterestSummary(selectedIds) {
  var ids = selectedIds || window.AnalysisWorkflow.historyDimensionDefaults(
    STATE.analysisDimensions || FALLBACK_DIMENSIONS, []
  );
  var names = (STATE.analysisDimensions || FALLBACK_DIMENSIONS).filter(function (item) {
    return ids.indexOf(String(item.id)) >= 0;
  }).map(function (item) { return item.name; });
  var summary = $('#analysis-interest-summary');
  if (summary) summary.textContent = names.length
    ? '将重点关注：' + names.join('、') : '请至少选择一个关注方向';
}

function dimensionCheckboxesHtml(items, selectedIds) {
  var selected = selectedIds || [];
  return (items || []).map(function (d) {
    var checked = selected.indexOf(String(d.id)) >= 0 ? ' checked' : '';
    var title = d.description
      ? ' title="' + escapeHtml(d.description) + '"'
      : '';
    return '<label' + title + '>'
      + '<input type="checkbox" value="' + escapeHtml(d.id) + '"' + checked + ' /> '
      + escapeHtml(d.name)
      + '</label>';
  }).join('');
}

function renderDimensionCheckboxes() {
  var dimsBox = $('#dims');
  if (!dimsBox) return;
  var items = STATE.analysisDimensions;
  if (!items || !items.length) return;
  var defaults = window.AnalysisWorkflow.historyDimensionDefaults(items, []);
  dimsBox.innerHTML = dimensionCheckboxesHtml(items, defaults);
  updateDimCount();
}

function updateDimCount() {
  var countEl = $('#dims-count');
  if (!countEl) return;
  var n = $$('#dims input:checked').length;
  countEl.textContent = n > 0
    ? '已选 ' + n + ' 个维度，预计 ' + n + ' 次 AI 调用'
    : '未勾选维度时将使用默认 5 个';
}

var dimsSelectAllBtn = $('#dims-select-all');
if (dimsSelectAllBtn) {
  dimsSelectAllBtn.addEventListener('click', function () {
    $$('#dims input').forEach(function (i) { i.checked = true; });
    updateDimCount();
  });
}

var dimsClearBtn = $('#dims-clear');
if (dimsClearBtn) {
  dimsClearBtn.addEventListener('click', function () {
    $$('#dims input').forEach(function (i) { i.checked = false; });
    updateDimCount();
  });
}

// 停止分析：请求后端取消任务（当前步骤完成后生效）
async function stopAnalysis(key, taskId) {
  if (!taskId) return;
  try {
    await fetch('/api/tasks/' + taskId + '/cancel', { method: 'POST' });
  } catch (_) { /* 忽略网络错误，轮询会揭示终态 */ }
  var ar = $('#analyze-result');
  if (ar) {
    clearAnalysisVisualizations();
    ar.innerHTML = '<div class="hint">正在停止分析…（当前步骤完成后生效）</div>';
  }
}

async function startAnalysis() {
  var code = STATE.selected && STATE.selected.code;
  var period = STATE.selectedReport && STATE.selectedReport.period;
  if (!code || !period) return;
  await openAnalysisInterestPicker({
    code: code,
    period: period,
    company: STATE.selected.name || code,
  });
}

async function startReportAnalysis(report, interests) {
  var code = report.code, period = report.period;
  var key = analysisKey(code, period);
  var existing = STATE.analysisCache[key];
  if (existing && (existing.status === 'pending' || existing.status === 'running')) return;
  if (existing && existing.taskId) analysisStreamController.close(existing.taskId);
  STATE.analysisCache[key] = { status: 'pending', interests: interests, data: { stage: 'pending' } };
  refreshAnalysisViews(code, period);
  try {
    var submitted = await submitAnalysis(code, period, interests);
    var taskId = submitted.task_id;
    var acceptedInterests = submitted.interests || interests;
    var tracked = analysisTaskRegistry.track({
      taskId: taskId,
      code: code,
      period: period,
      analysisId: submitted.analysis_id,
      stage: 'pending',
      lastEventId: 0,
      updatedAt: new Date().toISOString(),
    });
    tracked.eventUrl = submitted.event_url;
    tracked.statusUrl = submitted.status_url;
    STATE.analysisCache[key] = {
      status: 'running', taskId: taskId, interests: acceptedInterests,
      data: { stage: 'pending', activeTab: 'quick', sections: [], lastEventId: 0 },
    };
    refreshAnalysisViews(code, period);
    analysisStreamController.connect(tracked);
  } catch (err) {
    STATE.analysisCache[key] = { status: 'failed', error: err.message };
    refreshAnalysisViews(code, period);
  }
}

async function pollTask(task) {
  var taskId = task.taskId, code = task.code, period = task.period;
  var key = analysisKey(code, period);
  if (STATE.analysisPolls[taskId]) return;
  STATE.analysisPolls[taskId] = true;
  try {
    var res = await fetch('/api/tasks/' + taskId);
    if (res.status >= 400 && res.status < 500) {
      delete STATE.analysisPolls[taskId];
      analysisTaskRegistry.remove(code, period);
      STATE.analysisCache[key] = {
        status: 'failed', error: '任务记录已失效，请重新提交分析',
      };
      refreshAnalysisViews(code, period);
      return;
    }
    if (!res.ok) throw new Error('HTTP ' + res.status);
    var t = await res.json();
  } catch (_) {
    delete STATE.analysisPolls[taskId];
    setTimeout(function () { pollTask(task); }, 2000);
    return;
  }
  if (t.status === 'running' || t.status === 'pending') {
    var previous = STATE.analysisCache[key] || {};
    STATE.analysisCache[key] = {
      status: t.status, taskId: taskId, dims: task.dims || [],
      company: task.company || code, progress: t.progress,
    };
    if (previous.status !== t.status || previous.progress !== t.progress) {
      refreshAnalysisViews(code, period);
    }
    delete STATE.analysisPolls[taskId];
    setTimeout(function () { pollTask(task); }, 2000);
    return;
  }
  delete STATE.analysisPolls[taskId];
  analysisTaskRegistry.remove(code, period);
  if (t.status === 'failed') {
    STATE.analysisCache[key] = { status: 'failed', error: t.error || '未知错误' };
  } else if (t.status === 'cancelled') {
    STATE.analysisCache[key] = { status: 'cancelled', error: t.error || '分析已停止' };
  } else {
    STATE.analysisCache[key] = { status: 'done', data: t.result || {} };
  }
  await loadHistoryItemsSilent();
  var currentReports = STATE.selected && STATE.selected.code === code
    ? STATE.currentReports : [];
  var reconciled = window.AnalysisWorkflow.reconcileAnalysisTerminal({
    code: code, period: period, status: t.status,
    reports: currentReports,
    historyItems: STATE.historyItems,
    historySelected: STATE.historySelected,
  });
  if (STATE.selected && STATE.selected.code === code) {
    STATE.currentReports = reconciled.reports;
  }
  STATE.historySelected = reconciled.historySelected;
  refreshAnalysisViews(code, period);
  renderHistoryList(STATE.historyFiltered || STATE.historyItems);
}

function restoreAnalysisTasks() {
  analysisTaskRegistry.active().forEach(function (task) {
    STATE.analysisCache[analysisKey(task.code, task.period)] = {
      status: 'running', taskId: task.taskId,
      data: { stage: 'pending', activeTab: 'quick', sections: [], lastEventId: 0 },
    };
    analysisStreamController.connect(analysisTaskUrls(Object.assign({}, task, { lastEventId: 0 })));
  });
}

function refreshAnalysisViews(code, period) {
  if (isCurrentAnalysis(code, period)) {
    renderAnalysisPanel(analysisKey(code, period));
    updateAnalysisState();
    renderReports(STATE.currentReports);
  }
  if (STATE.historySelected && STATE.historySelected.code === code
      && STATE.historySelected.period === period) {
    renderHistoryAnalysisState(STATE.historySelected);
  }
  if (STATE.currentPage === 'history') {
    renderHistoryList(STATE.historyFiltered || STATE.historyItems);
  }
}

function analysisDimensionNameMap() {
  var names = {};
  FALLBACK_DIMENSIONS.concat(STATE.analysisDimensions || []).forEach(function (dim) {
    if (dim && dim.id) names[dim.id] = dim.name || dim.id;
  });
  return names;
}

function renderAnalysisProgress(task) {
  var model = window.AnalysisWorkflow.analysisProgressModel(
    task || {}, analysisDimensionNameMap()
  );
  var steps = model.steps.map(function (step) {
    return '<li class="analysis-step analysis-step-' + step.state + '">'
      + '<span class="analysis-step-marker" aria-hidden="true"></span>'
      + '<span>' + escapeHtml(step.label) + '</span></li>';
  }).join('');
  return '<div class="analysis-progress-card">'
    + '<div class="analysis-progress-head">'
    + '<span class="analysis-progress-current" aria-live="polite">'
    + escapeHtml(model.current) + '</span>'
    + '<span class="analysis-progress-percent">' + model.percent + '%</span></div>'
    + '<div class="analysis-progress-track" role="progressbar" aria-label="财报分析进度"'
    + ' aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + model.percent + '"'
    + ' aria-valuetext="' + escapeHtml(model.current) + '，' + model.percent + '%">'
    + '<span style="width:' + model.percent + '%"></span></div>'
    + '<ol class="analysis-steps">' + steps + '</ol>'
    + '<p class="hint analysis-progress-hint">分析逐维度执行，通常需要数分钟；可切换页面或刷新后继续查看。</p>'
    + '</div>';
}

// ── 渲染分析结果 ──

// ── 分析维度 Tab 切换：一次只展示一个维度，顶部按钮手动切换 ──

// 维度配色/图标：财务摘要(蓝)、风险识别(红)、经营亮点(绿)
var DIM_STYLE = {
  financial_summary:   { icon: '📊', tab: 'dim-tab-financial',   panel: 'dim-panel-financial' },
  risk_warning:        { icon: '⚠️', tab: 'dim-tab-risk',        panel: 'dim-panel-risk' },
  business_highlights: { icon: '💡', tab: 'dim-tab-highlight',   panel: 'dim-panel-highlight' },
};

function dimStyle(id) {
  return DIM_STYLE[id] || { icon: '📄', tab: 'dim-tab-generic', panel: 'dim-panel-generic' };
}

// 渲染单个维度卡片内容：空内容展示"暂无对应数据"占位并把原因说清楚，
// 避免整块空白，也避免用户误以为"报告里没数据"——原因区分模型空返回/思考过程/截断等
function renderDimensionContent(d) {
  var content = (d.content || '').trim();
  if (!content) {
    var reason = d.error || '该维度未生成内容，可点击"重新分析"重试';
    return '<div class="empty-card">'
      + '<div class="empty-title">📭 暂无对应数据</div>'
      + '<div class="empty-reason">' + escapeHtml(reason) + '</div>'
      + '</div>';
  }
  if (d.error) {
    return '<span class="error-card">' + escapeHtml(d.error) + '</span>'
      + renderMarkdown(d.content);
  }
  return renderMarkdown(d.content);
}

function renderDimensionTabs(dims) {
  if (!dims || !dims.length) return '<div class="hint">无分析结果</div>';
  var tabsHtml = dims.map(function (d, i) {
    var st = dimStyle(d.id);
    return '<button type="button" class="dim-tab ' + st.tab + (i === 0 ? ' active' : '') + '"'
      + ' data-index="' + i + '">' + st.icon + ' ' + escapeHtml(d.name || d.id || ('维度 ' + (i + 1))) + '</button>';
  }).join('');
  var panelsHtml = dims.map(function (d, i) {
    var st = dimStyle(d.id);
    return '<div class="dim-panel ' + st.panel + (i === 0 ? ' active' : '') + '" data-index="' + i + '">'
      + '<p class="analysis-visualization-legacy-hint">重新分析后可生成结构图</p>'
      + '<div class="dim-card">' + renderDimensionContent(d) + '</div></div>';
  }).join('');
  return '<div class="dim-tabs">' + tabsHtml + '</div>'
    + '<div class="dim-panels">' + panelsHtml + '</div>';
}

function bindDimTabs(container) {
  // 事件委托，容器常驻只绑定一次（innerHTML 更新不影响）
  if (!container || container.dataset.dimTabsBound) return;
  container.dataset.dimTabsBound = '1';
  container.addEventListener('click', function (e) {
    var btn = e.target && e.target.closest ? e.target.closest('.dim-tab') : null;
    if (!btn) return;
    var idx = btn.dataset.index;
    $$('.dim-tab', container).forEach(function (t) {
      t.classList.toggle('active', t.dataset.index === idx);
    });
    $$('.dim-panel', container).forEach(function (p) {
      p.classList.toggle('active', p.dataset.index === idx);
    });
  });
}

function renderReport(report) {
  return renderDimensionTabs(report.dimensions || []);
}

// ── Markdown 渲染 ──

// ── Markdown 渲染（markdown-it：支持表格 / 代码块 / 链接 / 列表等）──

var mdRenderer = null;
if (window.markdownit) {
  mdRenderer = window.markdownit({
    html: false,     // 输入中的 HTML 一律转义，防 XSS
    linkify: true,   // 自动识别裸链接
  });
}

function renderMarkdown(text) {
  if (!mdRenderer) {
    // 兜底：库未加载时显示原文
    return '<div class="hint">（Markdown 渲染库未加载，以下为原文）</div>'
      + '<pre>' + escapeHtml(String(text)) + '</pre>';
  }
  return mdRenderer.render(String(text));
}

function renderChatAnswerMarkdown(text) {
  if (window.markdownit && window.ChatAnswerPresentation && typeof window.ChatAnswerPresentation.render === 'function') {
    return window.ChatAnswerPresentation.render(text);
  }
  return renderMarkdown(text);
}

// ── 问答入口：统一跳转智能问答并聚焦当前报告 ──

var analysisQaGotoBtn = $('#analysis-qa-goto-btn');
if (analysisQaGotoBtn) {
  analysisQaGotoBtn.addEventListener('click', function () {
    if (!STATE.selected || !STATE.selectedReport) return;
    goToReportChat({
      code: STATE.selected.code,
      period: STATE.selectedReport.period,
      company: STATE.selected.name || STATE.selected.code,
    });
  });
}

function appendQa(sel, role, content) {
  var box = $(sel);
  if (!box) return;
  var div = document.createElement('div');
  div.className = 'qa-msg ' + role;
  div.innerHTML = role === 'user' ? escapeHtml(content) : renderMarkdown(content);
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

// ═══════════════════════════════════════════════════════════════
// SECTION 5: 历史页
// ═══════════════════════════════════════════════════════════════

async function initHistoryPage() {
  var list = $('#history-list');
  if (list) list.innerHTML = '<p class="hint">正在读取本地数据…</p>';
  await loadHistoryItems();
  bindHistoryFilters();
  var opened = await window.AnalysisWorkflow.openPendingHistoryReport(STATE, selectHistoryItem);
  if (!opened) reRenderSelectedHistoryDetail();
}

// 切页会销毁图表实例，返回历史页时按当前选中项重建详情与图表。
function reRenderSelectedHistoryDetail() {
  var item = STATE.historySelected;
  if (!item) return;
  if (renderHistoryAnalysisState(item)) return;
  if (!item.has_analysis) showHistoryNoAnalysis(item);
}

async function loadHistoryItems() {
  try {
    var res = await fetch('/api/history');
    var data = await res.json();
    STATE.historyItems = data.items || [];
  } catch (_) {
    STATE.historyItems = [];
  }
  renderHistoryList(STATE.historyItems);
  populateYearFilter();
}

async function loadHistoryItemsSilent() {
  try {
    var res = await fetch('/api/history');
    var data = await res.json();
    STATE.historyItems = data.items || [];
  } catch (_) {}
}

function renderHistoryList(items) {
  var box = $('#history-list');
  if (!box) return;
  if (!items.length) {
    box.innerHTML = '<p class="hint">暂无本地财报数据<br>请先通过分析页下载并分析报告</p>';
    updateHistoryCount(0);
    return;
  }
  // 按公司（代码）分组为二级目录
  var groups = {};
  items.forEach(function (item) {
    var key = item.code || item.company || '其他';
    (groups[key] = groups[key] || []).push(item);
  });
  var codes = Object.keys(groups).sort(function (a, b) {
    return (groups[b].length - groups[a].length) || String(a).localeCompare(String(b));
  });

  function historyItemHtml(item) {
    var selected = STATE.historySelected && STATE.historySelected.code === item.code
      && STATE.historySelected.period === item.period;
    var task = STATE.analysisCache[analysisKey(item.code, item.period)];
    var taskRunning = task && (task.status === 'pending' || task.status === 'running');
    return '<div class="history-item' + (selected ? ' selected' : '') + '"'
      + ' data-code="' + escapeHtml(item.code) + '"'
      + ' data-period="' + escapeHtml(item.period) + '">'
      + '<span class="h-type h-type-' + (item.type || '年报') + '">' + (item.type || '年报') + '</span>'
      + '<span class="h-company" title="' + escapeHtml(item.company) + '">' + escapeHtml(item.company) + '</span>'
      + '<span class="h-year">' + (item.year || '—') + '</span>'
      + '<span class="h-status ' + ((item.has_analysis || taskRunning) ? 'h-status-analyzed' : 'h-status-pending') + '">'
      + (taskRunning ? '分析中' : (item.has_analysis ? '已分析' : '未分析')) + '</span>'
      + '</div>';
  }

  box.innerHTML = codes.map(function (code) {
    var g = groups[code];
    var collapsed = STATE.historyCollapsed[code];
    var company = g[0].company || code;
    return '<div class="history-group" data-group="' + escapeHtml(code) + '">'
      + '<div class="history-group-head" title="点击展开/收起">'
      + '<span class="history-group-folder">' + (collapsed ? '📁' : '📂') + '</span>'
      + '<span class="history-group-company">' + escapeHtml(company) + '</span>'
      + '<span class="history-group-code">' + escapeHtml(code) + '</span>'
      + '<span class="history-group-count">（' + g.length + '）</span>'
      + '</div>'
      + (collapsed ? '' : '<div class="history-group-body">' + g.map(historyItemHtml).join('') + '</div>')
      + '</div>';
  }).join('');

  bindHistoryList();
  updateHistoryCount(items.length);
}

// 历史列表事件委托：分组展开/收起 + 报告选中 + 重新分析（只绑定一次）
function bindHistoryList() {
  var box = $('#history-list');
  if (!box || box.dataset.bound) return;
  box.dataset.bound = '1';
  box.addEventListener('click', function (e) {
    var head = e.target.closest ? e.target.closest('.history-group-head') : null;
    if (head) {
      var group = head.parentNode;
      if (!group) return;
      var code = group.dataset.group;
      STATE.historyCollapsed[code] = !STATE.historyCollapsed[code];
      var current = STATE.historyFiltered || STATE.historyItems;
      renderHistoryList(current);
      return;
    }
    var item = e.target.closest ? e.target.closest('.history-item') : null;
    if (item) {
      selectHistoryItem(item.dataset.code, item.dataset.period);
    }
  });
}



function updateHistoryCount(n) {
  var el = $('#history-count');
  if (el) el.textContent = n + ' 条';
  var htotal = $('#history-total');
  if (htotal) htotal.textContent = '（共 ' + n + ' 条）';
}

// ── 筛选 ──

function bindHistoryFilters() {
  var search = $('#history-search');
  var typeFilter = $('#history-type-filter');
  var yearFilter = $('#history-year-filter');

  var filterFn = function () { filterHistoryItems(); };
  if (search) search.addEventListener('input', filterFn);
  if (typeFilter) typeFilter.addEventListener('change', filterFn);
  if (yearFilter) yearFilter.addEventListener('change', filterFn);
}

function populateYearFilter() {
  var yearFilter = $('#history-year-filter');
  if (!yearFilter) return;
  var years = {};
  STATE.historyItems.forEach(function (item) {
    if (item.year) years[item.year] = true;
  });
  var sorted = Object.keys(years).sort(function (a, b) { return b - a; });
  var currentVal = yearFilter.value;
  yearFilter.innerHTML = '<option value="">全部年份</option>'
    + sorted.map(function (y) { return '<option value="' + y + '">' + y + '</option>'; }).join('');
  if (currentVal) yearFilter.value = currentVal;
}

function filterHistoryItems() {
  var search = ($('#history-search').value || '').trim().toLowerCase();
  var typeFilter = $('#history-type-filter').value;
  var yearFilter = $('#history-year-filter').value;

  var filtered = STATE.historyItems.filter(function (item) {
    if (search && item.company.toLowerCase().indexOf(search) === -1
        && item.code.indexOf(search) === -1
        && String(item.year).indexOf(search) === -1) {
      return false;
    }
    if (typeFilter && item.type !== typeFilter) return false;
    if (yearFilter && String(item.year) !== yearFilter) return false;
    return true;
  });

  STATE.historyFiltered = filtered;
  renderHistoryList(filtered);
}

// ── 选中历史项 ──

async function selectHistoryItem(code, period) {
  var item = null;
  for (var i = 0; i < STATE.historyItems.length; i++) {
    if (STATE.historyItems[i].code === code && STATE.historyItems[i].period === period) {
      item = STATE.historyItems[i];
      break;
    }
  }
  if (!item) return;

  STATE.historySelected = item;
  STATE.historyView = item.has_analysis || !item.pdf_filename ? 'analysis' : 'pdf';
  STATE.historyFiltered = null;          // 选中后恢复全量列表（分组状态保留）
  renderHistoryList(STATE.historyItems); // re-render to update selected
  // 详情面板右上角「重新分析」：仅已分析的报告可重新触发
  var reBtn = $('#history-reanalyze-btn');
  if (reBtn) reBtn.classList.toggle('hidden', !item.has_analysis);
  var deleteBtn = $('#history-delete-analysis-btn');
  if (deleteBtn) deleteBtn.classList.toggle('hidden', !item.has_analysis);

  // Update detail panel header
  var title = $('#history-detail-title');
  if (title) title.textContent = item.company + ' · ' + (item.year || '') + (item.type || '');
  var badge = $('#history-detail-badge');
  if (badge) {
    var selectedTask = STATE.analysisCache[analysisKey(item.code, item.period)];
    var badgeModel = window.AnalysisWorkflow.analysisTerminalBadge(
      selectedTask && (selectedTask.data && selectedTask.data.stage === 'partial' ? 'partial' : selectedTask.status), item.has_analysis
    );
    badge.textContent = badgeModel.text;
    badge.className = badgeModel.className;
  }

  var detail = $('#history-detail');
  if (!detail) return;

  prepareHistoryViews(item);

  // 两个页面读取同一份任务状态；切页后仍展示进行中/终态。
  if (renderHistoryAnalysisState(item)) return;

  if (item.has_analysis && item.analysis_filename) {
    await loadAndShowAnalysis(item.analysis_filename, function (content) {
      if (!window.AnalysisWorkflow.historySelectionIsCurrent(STATE, item)) return;
      renderAnalysisInDetail(
        item.company, item.code, item.period, item.year,
        content, '来源：reports/analysis/' + item.analysis_filename
      );
    }, function () {
      return window.AnalysisWorkflow.historySelectionIsCurrent(STATE, item);
    });
  } else {
    showHistoryNoAnalysis(item);
  }
}

function renderHistoryAnalysisState(item) {
  if (!item) return false;
  var cached = STATE.analysisCache[analysisKey(item.code, item.period)];
  var detail = $('#history-detail');
  if (!cached || !detail) return false;
  clearAnalysisVisualizations();
  detail.classList.remove('hint');
  var badge = $('#history-detail-badge');
  if (badge) {
    var badgeModel = window.AnalysisWorkflow.analysisTerminalBadge(
      cached.data && cached.data.stage === 'partial' ? 'partial' : cached.status, item.has_analysis
    );
    badge.textContent = badgeModel.text;
    badge.className = badgeModel.className;
  }
  if (cached && (cached.status === 'pending' || cached.status === 'running')) {
    if (cached.data && (Number(cached.data.schema_version) >= 3 || cached.data.quick
        || Array.isArray(cached.data.sections) || cached.data.stage)) {
      detail.innerHTML = '<div class="analysis-background-status inline" role="status" aria-live="polite">'
        + '<span class="analysis-background-dot" aria-hidden="true"></span><span><strong>'
        + escapeHtml(analysisStageText(cached.data.stage || cached.status))
        + '</strong><small>快速结论先展示，详细内容完成后会自动补充。</small></span></div>'
        + window.AnalysisWorkflow.renderProgressiveAnalysis(cached.data, {
          pdfEvidenceLinks: true,
          evidenceAnchor: 'analysis-evidence-history'
        });
      bindProgressiveTabs(detail, analysisKey(item.code, item.period));
      mountAnalysisVisualizations(detail, cached.data, true);
    } else {
      detail.innerHTML = renderAnalysisProgress(cached);
    }
    return true;
  }
  if (cached && cached.status === 'failed') {
    detail.innerHTML = '<div class="error-card">分析失败：' + escapeHtml(cached.error || '未知错误') + '</div>';
    showRetryBtn(detail, 'history-retry-btn', '重试分析', function () {
      startHistoryAnalysis(item);
    });
    return true;
  }
  if (cached && cached.status === 'cancelled') {
    detail.innerHTML = '<p class="hint">⏹ 分析已停止</p>';
    return true;
  }
  if (cached && cached.status === 'done' && cached.data) {
    if (Number(cached.data.schema_version) >= 3) {
      renderAnalysisInDetail(item.company, item.code, item.period, item.year,
        cached.data, '来源：reports/analysis/' + (item.analysis_filename || ''));
    } else {
      renderAnalysisInDetail(
        item.company, item.code, item.period, item.year,
        cached.data, '来源：reports/analysis/' + (item.analysis_filename || '')
      );
    }
    return true;
  }
  return false;
}

function prepareHistoryViews(item) {
  var tabs = $('#history-view-tabs');
  var pdfTab = $('[data-history-view="pdf"]', tabs);
  var analysisTab = $('[data-history-view="analysis"]', tabs);
  var frame = $('#history-pdf-frame');
  var pdfTitle = $('#history-pdf-title');
  if (pdfTitle) pdfTitle.textContent = item.company + ' · ' + (item.year || '') + (item.type || '') + ' · PDF 原文';
  if (tabs) tabs.classList.remove('hidden');
  if (pdfTab) pdfTab.disabled = !item.pdf_filename;
  if (analysisTab) analysisTab.disabled = false;
  if (frame) {
    frame.src = item.pdf_filename
      ? '/api/history-pdf/' + encodeURIComponent(item.pdf_filename)
      : 'about:blank';
  }
  setHistoryView(STATE.historyView);
}

function setHistoryView(view) {
  if (view !== 'pdf' && pdfViewer) pdfViewer.exit();
  if (view === 'pdf' && (!STATE.historySelected || !STATE.historySelected.pdf_filename)) {
    view = 'analysis';
  }
  STATE.historyView = view;
  $$('.history-view-tab').forEach(function (tab) {
    var active = tab.dataset.historyView === view;
    tab.classList.toggle('active', active);
    tab.setAttribute('aria-selected', active ? 'true' : 'false');
  });
  var analysisPane = $('#history-analysis-pane');
  var pdfPane = $('#history-pdf-pane');
  if (analysisPane) analysisPane.classList.toggle('hidden', view !== 'analysis');
  if (pdfPane) pdfPane.classList.toggle('hidden', view !== 'pdf');
}

var historyViewTabs = $('#history-view-tabs');
if (historyViewTabs) {
  historyViewTabs.addEventListener('click', function (event) {
    var tab = event.target.closest ? event.target.closest('.history-view-tab') : null;
    if (tab && !tab.disabled) setHistoryView(tab.dataset.historyView);
  });
}

function showHistoryNoAnalysis(item) {
  var detail = $('#history-detail');
  if (!detail) return;
  clearAnalysisVisualizations();
  detail.innerHTML = ''
    + '<div class="history-detail-empty">'
    + '<div class="empty-icon">📄</div>'
    + '<p>此报告尚未分析</p>'
    + '<p style="font-size:12px;color:var(--text-muted)">'
    + escapeHtml(item.company) + ' · ' + (item.year || '') + (item.type || '') + '</p>'
    + '<button id="history-analyze-btn" class="btn primary">开始 AI 分析</button>'
    + '<p style="font-size:11px;color:var(--text-muted)">注意：分析需要调用 AI 接口，消耗 Token</p>'
    + '</div>';

  var btn = $('#history-analyze-btn');
  if (btn) {
    btn.addEventListener('click', function () {
      startHistoryAnalysis(item);
    });
  }
}

async function loadAndShowAnalysis(filename, callback, isCurrent) {
  try {
    var res = await fetch('/api/history/' + encodeURIComponent(filename));
    if (res.ok) {
      var content = await res.json();
      callback(content);
    } else {
      var detail = $('#history-detail');
      if (detail && (!isCurrent || isCurrent())) {
        clearAnalysisVisualizations();
        detail.innerHTML = '<p class="hint">无法读取分析文件</p>';
      }
    }
  } catch (_) {
    var detail2 = $('#history-detail');
    if (detail2 && (!isCurrent || isCurrent())) {
      clearAnalysisVisualizations();
      detail2.innerHTML = '<p class="hint">读取分析文件失败</p>';
    }
  }
}

function renderAnalysisInDetail(company, code, period, year, content, source) {
  var detail = $('#history-detail');
  if (!detail) return;
  clearAnalysisVisualizations();
  detail.classList.remove('hint');
  var badge = $('#history-detail-badge');
  if (badge && content.stage === 'partial') {
    var partialBadge = window.AnalysisWorkflow.analysisTerminalBadge('partial', true);
    badge.textContent = partialBadge.text;
    badge.className = partialBadge.className;
  }

  var isProgressive = Number(content.schema_version) >= 3;
  if (isProgressive && !STATE.analysisCache[analysisKey(code, period)]) {
    STATE.analysisCache[analysisKey(code, period)] = { status: 'done', data: content };
  }
  var contentDims = Array.isArray(content.dimensions) ? content.dimensions : [];
  var requestedDims = Array.isArray(content.requested_dimensions)
    ? content.requested_dimensions
    : (Array.isArray(content.interests) ? content.interests
      : contentDims.map(function (dim) { return dim.id; }));
  STATE.historyAnalysisByReport[analysisKey(code, period)] = {
    code: code,
    period: period,
    requestedDimensions: requestedDims.slice(),
  };

  var html = '';
  // Source footer
  if (source) {
    html += '<p style="font-size:12px;color:var(--text-muted);margin-bottom:12px;text-align:right">'
      + escapeHtml(source) + '</p>';
  }
  if (!isProgressive && content.needs_financial_recheck) {
    html += '<p class="hint">历史报告未应用最新财务核验规则，建议重新分析并核对原文。</p>';
  }
  // v3 结果先显示快速结论，再按有效证据动态生成主题；旧报告保持兼容渲染。
  html += isProgressive
    ? window.AnalysisWorkflow.renderProgressiveAnalysis(content, {
      pdfEvidenceLinks: true,
      evidenceAnchor: 'analysis-evidence-history'
    })
    : renderDimensionTabs(contentDims);

  // Meta info
  var meta = content.meta || {};
  html += '<div style="margin-top:16px;padding:10px 0;border-top:1px solid var(--border);'
    + 'font-size:12px;color:var(--text-muted);display:flex;gap:16px;flex-wrap:wrap">';
  if (meta.model) html += '<span>模型: ' + escapeHtml(meta.model) + '</span>';
  if (meta.timestamp) html += '<span>时间: ' + escapeHtml(meta.timestamp) + '</span>';
  if (meta.total_tokens) html += '<span>Token: ' + meta.total_tokens + '</span>';
  html += '</div>';

  // Chat section
  html += '<div class="qa-box" style="margin-top:16px">'
    + '<h3>针对此报告提问</h3>'
    + '<button id="h-qa-goto-btn" class="btn primary full-btn">💬 去智能问答提问（聚焦本报告）</button>'
    + '<p class="hint" style="font-size:12px;margin-top:6px">跳转到智能问答，检索将优先本报告内容，可结合实时数据追问</p>'
    + '</div>';

  detail.innerHTML = html;

  // 维度 Tab 切换（事件委托，容器常驻只绑定一次）
  if (isProgressive) {
    bindProgressiveTabs(detail, analysisKey(code, period));
    mountAnalysisVisualizations(detail, content, true);
  } else bindDimTabs(detail);

  // 跳转到智能问答（聚焦本报告，提升 RAG 检索权重）
  var hQaGoto = $('#h-qa-goto-btn');
  if (hQaGoto) {
    hQaGoto.addEventListener('click', function () {
      goToReportChat({ code: code, period: period, company: company || '' });
    });
  }
}

function goToReportChat(report) {
  window.AnalysisWorkflow.goToReportChat(
    STATE,
    report,
    function () { newChatSession(); },
    function (hash) { window.location.hash = hash; }
  );
}

// ── 历史页触发 AI 分析 ──

var historyReanalyzeBtn = $('#history-reanalyze-btn');
if (historyReanalyzeBtn) {
  historyReanalyzeBtn.addEventListener('click', function () {
    if (STATE.historySelected) startHistoryAnalysis(STATE.historySelected);
  });
}

var historyDeleteAnalysisBtn = $('#history-delete-analysis-btn');
if (historyDeleteAnalysisBtn) {
  historyDeleteAnalysisBtn.addEventListener('click', async function () {
    var item = STATE.historySelected;
    if (!item || !item.has_analysis || !item.analysis_filename) return;
    if (!window.confirm('确定删除此分析报告吗？原始 PDF 将保留。')) return;
    historyDeleteAnalysisBtn.disabled = true;
    try {
      var response = await fetch('/api/history/' + encodeURIComponent(item.analysis_filename), { method: 'DELETE' });
      if (!response.ok) throw new Error('HTTP ' + response.status);
      delete STATE.analysisCache[analysisKey(item.code, item.period)];
      delete STATE.historyAnalysisByReport[analysisKey(item.code, item.period)];
      await loadHistoryItems();
      var refreshed = (STATE.historyItems || []).find(function (candidate) {
        return candidate.code === item.code && candidate.period === item.period;
      });
      if (refreshed) await selectHistoryItem(refreshed.code, refreshed.period);
    } catch (err) {
      showError('删除分析报告失败：' + err.message);
    } finally {
      historyDeleteAnalysisBtn.disabled = false;
    }
  });
}

async function startHistoryAnalysis(item) {
  await openHistoryDimensionPicker(item);
}

async function openHistoryDimensionPicker(item) {
  return openInterestPicker(item, 'history');
}

async function openAnalysisInterestPicker(item) {
  return openInterestPicker(item, 'analysis');
}

async function openInterestPicker(item, mode) {
  if (!item) return;
  historyDimTrigger = document.activeElement;
  var dimensions = await loadAnalysisDimensions();
  if (mode === 'history' && !window.AnalysisWorkflow.historySelectionIsCurrent(STATE, item)) return;
  if (mode === 'analysis' && !isCurrentAnalysis(item.code, item.period)) return;
  var dialog = $('#history-dim-dialog');
  var box = $('#history-dims');
  if (!dialog || !box) return;
  var previous = [];
  var priorAnalysis = STATE.historyAnalysisByReport[analysisKey(item.code, item.period)];
  if (priorAnalysis) {
    previous = Array.isArray(priorAnalysis.requestedDimensions)
      ? priorAnalysis.requestedDimensions : [];
  }
  var selected = window.AnalysisWorkflow.historyDimensionDefaults(dimensions, previous);
  box.innerHTML = dimensionCheckboxesHtml(dimensions, selected);
  dialog.dataset.code = item.code;
  dialog.dataset.period = item.period;
  dialog.dataset.mode = mode;
  var reportLabel = $('#history-dim-report');
  if (reportLabel) {
    reportLabel.textContent = (item.company || item.code) + ' · '
      + (item.year || item.period || '') + (item.type || '')
      + ' · 可多选，选择较少时会更快生成结果';
  }
  updateHistoryDimCount();
  if (typeof dialog.showModal === 'function') dialog.showModal();
  else dialog.setAttribute('open', '');
  var firstChoice = box.querySelector('input');
  if (firstChoice) firstChoice.focus();
}

function updateHistoryDimCount() {
  var count = $$('#history-dims input:checked').length;
  var countEl = $('#history-dims-count');
  var confirm = $('#history-dim-confirm');
  if (countEl) countEl.textContent = count ? '已选 ' + count + ' 个关注方向' : '请至少选择 1 个关注方向';
  if (confirm) confirm.disabled = count === 0;
}

function closeHistoryDimensionPicker() {
  var dialog = $('#history-dim-dialog');
  if (!dialog) return;
  if (typeof dialog.close === 'function') dialog.close();
  else dialog.removeAttribute('open');
  if (historyDimTrigger && typeof historyDimTrigger.focus === 'function') {
    historyDimTrigger.focus();
  }
}

var historyDimTrigger = null;

var historyDimsBox = $('#history-dims');
if (historyDimsBox) {
  historyDimsBox.addEventListener('change', updateHistoryDimCount);
}

['history-dim-cancel', 'history-dim-cancel-bottom'].forEach(function (id) {
  var button = $('#' + id);
  if (button) button.addEventListener('click', closeHistoryDimensionPicker);
});

var historyDimsSelectAll = $('#history-dims-select-all');
if (historyDimsSelectAll) {
  historyDimsSelectAll.addEventListener('click', function () {
    $$('#history-dims input').forEach(function (input) { input.checked = true; });
    updateHistoryDimCount();
  });
}

var historyDimsClear = $('#history-dims-clear');
if (historyDimsClear) {
  historyDimsClear.addEventListener('click', function () {
    $$('#history-dims input').forEach(function (input) { input.checked = false; });
    updateHistoryDimCount();
  });
}

var historyDimConfirm = $('#history-dim-confirm');
if (historyDimConfirm) {
  historyDimConfirm.addEventListener('click', async function () {
    var dialog = $('#history-dim-dialog');
    var item = dialog && dialog.dataset.mode === 'analysis'
      ? (STATE.selected && STATE.selectedReport ? {
        code: STATE.selected.code, period: STATE.selectedReport.period,
        company: STATE.selected.name || STATE.selected.code,
      } : null)
      : STATE.historySelected;
    if (!dialog || !item || item.code !== dialog.dataset.code
        || item.period !== dialog.dataset.period) return;
    var dimensions = $$('#history-dims input:checked').map(function (input) {
      return input.value;
    });
    if (!dimensions.length) return;
    closeHistoryDimensionPicker();
    if (dialog.dataset.mode === 'analysis') updateAnalysisInterestSummary(dimensions);
    await startReportAnalysis(item, dimensions);
  });
}

// ── 历史页对话 ──

async function sendHistoryQA(code, period) {
  var inp = $('#h-qa-input');
  if (!inp) return;
  var q = inp.value.trim();
  if (!q || !code || !period) return;
  inp.value = '';
  appendQa('#h-qa-history', 'user', q);
  try {
    var res = await fetch(
      '/api/reports/' + code + '/' + period + '/chat',
      { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ question: q }) });
    var data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'HTTP ' + res.status);
    appendQa('#h-qa-history', 'assistant', data.answer);
    // RAG 命中时后端会返回 citations，渲染在答案下方
    appendCitations('#h-qa-history', data.citations || []);
  } catch (err) {
    appendQa('#h-qa-history', 'assistant', '⚠️ ' + err.message);
  }
}

// ═══════════════════════════════════════════════════════════════
// SECTION 6: Chart helpers (optional, no-op if Chart not loaded)
// ═══════════════════════════════════════════════════════════════

function destroyAllCharts() {
  if (STATE.charts.revenue) { STATE.charts.revenue.destroy(); STATE.charts.revenue = null; }
  if (STATE.charts.ratio)   { STATE.charts.ratio.destroy();   STATE.charts.ratio = null; }
  clearAnalysisVisualizations();
}

// ═══════════════════════════════════════════════════════════════
// SECTION 7: RAG 知识库
// ═══════════════════════════════════════════════════════════════

var RAG_FILTERS = { all: '全部', annual: '年报', semi_annual: '半年报', quarterly: '季报' };
var ragState = { items: [], filter: 'all', loading: false, writable: false, modelState: 'unknown' };

async function initRagPage() {
  var statusBar = $('#rag-status-bar');
  if (statusBar) statusBar.innerHTML = '<p class="hint">正在读取 RAG 状态…</p>';
  loadMcpStatus();
  await loadRagFiles();
}

// ── MCP 状态检查：熔断状态 + 诊断 ──

async function loadMcpStatus() {
  var box = $('#mcp-status-bar');
  if (!box) return;
  try {
    var res = await fetch('/api/mcp/status');
    var st = await res.json();
    renderMcpStatus(box, st);
  } catch (_) {
    box.innerHTML = '<div class="mcp-status-card mcp-status-unknown">⚙️ MCP 状态不可用</div>';
  }
}

function circuitLabel(circuit) {
  if (circuit === 'open') return '🔴 熔断中';
  if (circuit === 'half_open') return '🟡 探测中';
  return '🟢 正常';
}

function renderMcpStatus(box, st) {
  var cls = st.circuit === 'open' ? 'mcp-status-bad'
    : st.circuit === 'half_open' ? 'mcp-status-warn' : 'mcp-status-ok';
  var diag = st.diagnose || {};
  var diagText = diag.message || '尚未执行检测';
  var injected = st.tools_injected ? '已注入' : '未注入';
  var provider = st.provider || diag.provider || 'MCP';
  var health = st.tool_health || {};
  var failedTools = Object.keys(health).filter(function (name) { return health[name] && health[name].ok === false; });
  var detail = '';
  if (diag.tools) {
    var watched = ['index_prices', 'stock_sector_fund_flow_rank'];
    var availability = watched.map(function (name) {
      return name + (diag.tools.indexOf(name) >= 0 ? ' 已加载' : ' 未提供');
    }).join(' · ');
    detail += '<div class="mcp-status-diagnose">工具 ' + escapeHtml(availability)
      + ' · 共 ' + diag.tools.length + ' 个</div>';
  }
  if (failedTools.length) {
    detail += '<div class="mcp-status-diagnose mcp-status-error">最近失败：'
      + failedTools.map(function (name) {
        return escapeHtml(name + '（' + (health[name].message || '未知错误') + '）');
      }).join(' · ') + '</div>';
  }
  box.innerHTML = '<div class="mcp-status-card ' + cls + '">'
    + '<div class="mcp-status-row">'
    + '<span>' + circuitLabel(st.circuit) + ' ' + escapeHtml(provider) + ' · ' + injected + '</span>'
    + '<span class="mcp-status-meta">连续失败 ' + st.consecutive_failures + '/' + st.failure_threshold
    + ' · 成功 ' + st.success_calls + '/' + st.total_calls + '</span>'
    + '</div>'
    + '<div class="mcp-status-diagnose" title="' + escapeHtml(diagText) + '">🔎 ' + escapeHtml(diagText) + '</div>'
    + detail
    + '<button id="mcp-diagnose-btn" class="btn dim-tool-btn">运行检测</button>'
    + '</div>';
  var btn = $('#mcp-diagnose-btn');
  if (btn) {
    btn.addEventListener('click', async function () {
      btn.disabled = true;
      btn.textContent = '检测中…';
      try {
        var res = await fetch('/api/mcp/diagnose', { method: 'POST' });
        var d = await res.json();
        renderMcpStatus(box, Object.assign({}, st, { diagnose: d }));
      } catch (e) {
        btn.textContent = '检测失败';
      }
    });
  }
}

async function loadRagFiles() {
  if (ragState.loading) return;
  ragState.loading = true;
  try {
    var res = await fetch('/api/rag/files');
    var data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'HTTP ' + res.status);
    renderRagPage(data);
  } catch (err) {
    var box = $('#rag-files');
    if (box) box.innerHTML = '<p class="hint">⚠️ ' + escapeHtml(err.message) + '</p>';
  } finally {
    ragState.loading = false;
  }
}

function ragStatusMessage(data) {
  if (data.error_code === 'config_invalid') return '知识库配置无法读取，请检查配置。';
  if (!data.enabled) return 'RAG 未启用，请检查配置。';
  if (data.snapshot_mode === 'legacy_readonly') return '旧索引处于只读保护状态，请先准备新的安全知识库。';
  if (data.snapshot_mode === 'uninitialized') return '知识库尚未初始化，请联系管理员离线初始化。';
  if (!data.writable) return '知识库暂不可写，请检查快照状态。';
  if (data.model_state === 'missing') return '本地 embedding 模型尚未准备，暂不能加入。';
  if (data.model_state === 'loading') return '本地模型加载或向量化中。';
  if (data.model_state === 'error') return '本地模型加载或推理失败，可检查服务后重试。';
  return '手动选择文件加入知识库。';
}

function renderRagPage(data) {
  ragState.items = data.items || [];
  ragState.writable = !!data.writable;
  ragState.modelState = data.model_state || 'unknown';
  var stats = data.stats || {};
  $('#rag-status-bar').innerHTML =
    '<p class="hint">' + escapeHtml(ragStatusMessage(data)) + '</p>'
    + '<span class="badge badge-ok">已加入 ' + (stats.added || 0) + '</span> '
    + '<span class="badge badge-warn">未加入 ' + (stats.not_added || 0) + '</span> '
    + '<span class="badge">总片段 ' + (stats.total_chunks || 0) + '</span>';
  $('#rag-toolbar').style.display = '';
  var allBtn = $('#rag-ingest-all-btn');
  if (allBtn) allBtn.disabled = !ragState.writable || ragState.modelState === 'missing';

  var filters = $('#rag-filters');
  filters.innerHTML = Object.keys(RAG_FILTERS).map(function (key) {
    var active = ragState.filter === key ? ' active' : '';
    return '<button class="tab-btn' + active + '" data-filter="' + key + '">'
      + RAG_FILTERS[key] + '</button>';
  }).join('');
  filters.querySelectorAll('.tab-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      ragState.filter = btn.dataset.filter;
      renderRagList();
      filters.querySelectorAll('.tab-btn').forEach(function (b) {
        b.classList.toggle('active', b === btn);
      });
    });
  });

  renderRagList();
}

function renderRagList() {
  var box = $('#rag-files');
  if (!box) return;
  var items = ragState.items;
  if (ragState.filter !== 'all') {
    items = items.filter(function (it) { return it.type === ragState.filter; });
  }
  if (!items.length) {
    box.innerHTML = '<p class="hint">当前分类下没有文件</p>';
    return;
  }
  box.innerHTML = items.map(function (it) {
    var badge = it.added
      ? '<span class="badge badge-ok">已加入</span>'
      : '<span class="badge badge-warn">未加入</span>';
    var srcLabel = it.source === 'analysis' ? 'AI 分析报告' : 'PDF 原文';
    var action = it.added
      ? '<button class="btn btn-sm" data-action="delete" data-rid="' + escapeHtml(it.report_id)
        + '" data-source="' + it.source + '"' + (!ragState.writable ? ' disabled' : '') + '>删除索引</button>'
      : '<button class="btn btn-sm primary" data-action="ingest" data-rid="' + escapeHtml(it.report_id)
        + '" data-source="' + it.source + '"' + (!ragState.writable || ragState.modelState === 'missing' ? ' disabled' : '') + '>加入</button>';
    return '<div class="rag-file-row">'
      + '<div class="rag-file-info">'
      + '<div class="rag-file-name">' + escapeHtml(it.filename) + '</div>'
      + '<div class="rag-file-meta">' + escapeHtml(it.company) + '（' + it.code + '）'
      + ' · ' + it.year + '年 · ' + escapeHtml(it.type_label) + ' · ' + srcLabel
      + ' · ' + it.chunk_count + ' chunks</div>'
      + '</div>'
      + '<div class="rag-file-actions">' + badge + action + '</div>'
      + '</div>';
  }).join('');

  box.querySelectorAll('button[data-action]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var rid = btn.dataset.rid, source = btn.dataset.source;
      if (btn.dataset.action === 'ingest') {
        ingestOneFile(rid, source, btn);
      } else {
        deleteIndex(rid, source, btn);
      }
    });
  });
}

async function ingestOneFile(reportId, source, btn) {
  if (btn) { btn.disabled = true; btn.textContent = '准备模型并加入…'; }
  try {
    var res = await fetch('/api/rag/ingest/one', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ report_id: reportId, source: source }),
    });
    var data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'HTTP ' + res.status);
    await pollRagTask(data.task_id, function (progress) {
      if (!btn) return;
      btn.textContent = progress >= 0.8 ? '发布索引…' : progress >= 0.4 ? '加载模型并向量化…' : progress >= 0.1 ? '解析文件…' : '排队中…';
    });
    await loadRagFiles();
  } catch (err) {
    if (err.taskPending) rememberRagTask(err.taskId);
    alert(err.taskPending ? ('任务状态暂不可确认，任务编号：' + err.taskId + '。请继续查看同一任务，勿重复提交。') : ('加入失败：' + err.message));
    await loadRagFiles();
  }
}

async function deleteIndex(reportId, source, btn) {
  if (!confirm('确定删除该文件的 RAG 索引？将恢复为未加入状态。')) return;
  if (btn) { btn.disabled = true; }
  try {
    var res = await fetch('/api/rag/index/' + encodeURIComponent(reportId) + '/' + source, {
      method: 'DELETE',
    });
    if (!res.ok) {
      var errData = await res.json();
      throw new Error(errData.detail || 'HTTP ' + res.status);
    }
    await loadRagFiles();
  } catch (err) {
    alert('删除失败：' + err.message);
    await loadRagFiles();
  }
}

async function pollRagTask(taskId, onProgress) {
  for (var i = 0; i < 120; i++) {
    await new Promise(function (r) { setTimeout(r, 1500); });
    var t;
    try {
      var res = await fetch('/api/tasks/' + encodeURIComponent(taskId));
      if (!res.ok) throw new Error('status unavailable');
      t = await res.json();
    } catch (_) {
      var pending = new Error('任务状态暂不可确认');
      pending.taskPending = true; pending.taskId = taskId; throw pending;
    }
    if (t.status === 'done') return;
    if (t.status === 'failed') throw new Error(t.error || '任务失败');
    if (onProgress) onProgress(typeof t.progress === 'number' ? t.progress : 0);
  }
  var pending = new Error('任务仍在执行或状态暂不可确认');
  pending.taskPending = true; pending.taskId = taskId; throw pending;
}

var ragPendingTask = null;
var ragCheckTaskBtn = $('#rag-check-task');
function rememberRagTask(taskId) {
  ragPendingTask = taskId;
  if (ragCheckTaskBtn) { ragCheckTaskBtn.hidden = false; ragCheckTaskBtn.textContent = '继续查看任务 ' + taskId; }
}
if (ragCheckTaskBtn) ragCheckTaskBtn.addEventListener('click', async function () {
  if (!ragPendingTask) return;
  ragCheckTaskBtn.disabled = true;
  try {
    await pollRagTask(ragPendingTask);
    ragPendingTask = null;
    ragCheckTaskBtn.hidden = true;
    await loadRagFiles();
  } catch (err) {
    if (!err.taskPending) { ragPendingTask = null; ragCheckTaskBtn.hidden = true; }
    alert(err.taskPending ? '任务状态暂不可确认，请稍后继续查看。' : ('任务失败：' + err.message));
  } finally { ragCheckTaskBtn.disabled = false; }
});

// 一键全部加入
var ragIngestAllBtn = $('#rag-ingest-all-btn');
if (ragIngestAllBtn) {
  ragIngestAllBtn.addEventListener('click', async function () {
    if (!confirm('将全部未加入文件加入 RAG 索引，确定？')) return;
    ragIngestAllBtn.disabled = true;
    ragIngestAllBtn.textContent = '加入中…';
    try {
      var res = await fetch('/api/rag/ingest', { method: 'POST' });
      var data = await res.json();
      if (!res.ok) throw new Error(data.detail || 'HTTP ' + res.status);
      await pollRagTask(data.task_id);
      await loadRagFiles();
    } catch (err) {
      if (err.taskPending) rememberRagTask(err.taskId);
      alert(err.taskPending ? ('任务状态暂不可确认，任务编号：' + err.taskId + '。请继续查看同一任务，勿重复提交。') : ('一键加入失败：' + err.message));
    } finally {
      ragIngestAllBtn.disabled = !ragState.writable || ragState.modelState === 'missing';
      ragIngestAllBtn.textContent = '一键全部加入';
    }
  });
}


// ═══════════════════════════════════════════════════════════════
// SECTION 8: 智能问答（通用入口 + 单报告引用展示）
// ═══════════════════════════════════════════════════════════════

var chatSessionId = null;   // 当前会话 id（null = 新会话）
var chatSessions = [];       // 历史会话列表
var chatSessionManageMode = false;
var selectedChatSessionIds = new Set();
var chatSessionDeleteProgress = null;
var researchWorkspaceItems = [];
var researchWorkspaceLoadGeneration = 0;
var researchRunOwners = {};
// 进行中的流式请求：sessionKey -> { reader, stopped, answerText, hasContent }
// 支持「在不同会话中同时发起请求」——每个会话独立一个流，互不阻塞
var chatStreams = {};

function chatStreamKey() {
  return chatSessionId || '__new__';
}

function isCurrentChatStream(key) {
  return key === chatStreamKey();
}

function renderChatFocusBar() {
  var bar = $('#chat-focus-bar');
  if (!bar) return;
  var fr = STATE.chatFocusReport;
  if (!fr || !fr.code) { bar.classList.add('hidden'); } else { bar.classList.remove('hidden'); }
  var label = $('#chat-focus-label');
  if (label) {
    // 无聚焦报告时清空标签，绝不读取空引用字段（历史跳转上下文缺失时不报错）。
    if (fr && fr.code) {
      label.textContent = '聚焦报告：' + (fr.company || '') + '（' + fr.code + ' · ' + fr.period + '）——检索优先本报告';
    } else {
      label.textContent = '';
    }
  }
  renderChatScopeBar();
}

function currentScopeMode() {
  var checked = document.querySelector('input[name="chat-scope-mode"]:checked');
  return checked ? checked.value : 'auto';
}

// 范围选择器：本公司 / 本公司+行业 需要先聚焦某家公司；无公司上下文时禁用并说明。
function renderChatScopeBar() {
  var hasCompany = !!(STATE.chatFocusReport && STATE.chatFocusReport.code);
  $$('input[name="chat-scope-mode"]').forEach(function (radio) {
    var requiresCompany = radio.value === 'company_only' || radio.value === 'company_industry';
    if (requiresCompany && !hasCompany) {
      radio.disabled = true;
      if (radio.checked) radio.checked = false;
    } else {
      radio.disabled = false;
    }
  });
  // 确保始终有一个可用且被选中的选项
  var anyChecked = $$('input[name="chat-scope-mode"]').some(function (r) { return r.checked; });
  if (!anyChecked) {
    var auto = document.querySelector('input[name="chat-scope-mode"][value="auto"]');
    if (auto) auto.checked = true;
  }
  var hint = $('#chat-scope-hint');
  if (hint) {
    hint.textContent = hasCompany
      ? '自动：根据问题判断范围；本公司 / 本公司+行业 将聚焦当前报告的公司'
      : '本公司 / 本公司+行业 需要先聚焦某家公司（从财报页或历史记录跳转）';
  }
}

var chatFocusClearBtn = $('#chat-focus-clear');
if (chatFocusClearBtn) {
  chatFocusClearBtn.addEventListener('click', function () {
    STATE.chatFocusReport = null;
    renderChatFocusBar();
  });
}

async function initChatPage() {
  var input = $('#chat-input');
  if (!input) return;

  // 进入页面时刷新 AI 状态，按配置启用/禁用输入
  await loadHealth();
  var ready = !!STATE.aiConfigured;
  var box = $('#chat-history');
  if (box && !ready) {
    box.innerHTML = '<p class="hint">AI 未配置：请在 config.yaml 中配置 openai api_key，并确认 RAG 已启用。</p>';
  }

  input.disabled = !ready;
  var sendBtn = $('#chat-send-btn');
  if (sendBtn) sendBtn.disabled = !ready;

  renderChatFocusBar();

  // 首次进入：加载历史会话并选中最近一个；只加载一次避免路由切换重复请求
  if (!input.dataset.chatLoaded) {
    input.dataset.chatLoaded = '1';
    await loadChatSessions();
  }

  // 事件只绑定一次，避免路由反复进入重复触发
  if (input.dataset.chatBound) return;
  input.dataset.chatBound = '1';
  input.addEventListener('keydown', function (e) {
    if (e.key === 'Enter') sendChatQA();
  });
  if (sendBtn) {
    sendBtn.addEventListener('click', function () { sendChatQA(); });
  }
  var newBtn = $('#chat-new-btn');
  if (newBtn) newBtn.addEventListener('click', function () { newChatSession(); });
  var manageBtn = $('#chat-manage-btn');
  if (manageBtn) manageBtn.addEventListener('click', function () {
    chatSessionManageMode = !chatSessionManageMode;
    selectedChatSessionIds.clear();
    manageBtn.setAttribute('aria-pressed', String(chatSessionManageMode));
    manageBtn.textContent = chatSessionManageMode ? '完成' : '管理';
    renderChatSessionList();
  });
  bindChatSessionList();
  bindChatSessionIdentity();
  bindChatRunActions();
  bindResearchWorkspace();
}

function researchWorkspaceFilters() {
  return {
    company_code: ($('#research-filter-company') || {}).value,
    industry: ($('#research-filter-industry') || {}).value,
    period: ($('#research-filter-period') || {}).value,
    intent: ($('#research-filter-intent') || {}).value,
    status: ($('#research-filter-status') || {}).value,
    text: ($('#research-filter-text') || {}).value,
    favorite_only: !!(($('#research-filter-favorite') || {}).checked),
  };
}

function researchWorkspaceQuery(filters) {
  return Object.keys(filters || {}).filter(function (key) {
    return filters[key] !== '' && filters[key] !== false && filters[key] != null;
  }).map(function (key) { return encodeURIComponent(key) + '=' + encodeURIComponent(String(filters[key])); }).join('&');
}

async function loadResearchWorkspace(filters) {
  var status = $('#research-workspace-status');
  var list = $('#research-workspace-list');
  if (!list) return;
  // Opening the panel starts a load before a user can apply filters.  Only the
  // newest request may update this shared panel, otherwise a late unfiltered
  // response can overwrite the user's persisted-metadata filter result.
  var generation = ++researchWorkspaceLoadGeneration;
  if (status) status.textContent = '正在读取已持久化的研究资产…';
  try {
    var response = await fetch('/api/research/workspace?' + researchWorkspaceQuery(filters || researchWorkspaceFilters()));
    if (!response.ok) throw new Error('HTTP ' + response.status);
    var payload = await response.json();
    if (generation !== researchWorkspaceLoadGeneration) return;
    researchWorkspaceItems = Array.isArray(payload.items) ? payload.items : [];
    researchWorkspaceItems.forEach(function (item) { researchRunOwners[item.run_id] = item.session_id; });
    list.innerHTML = researchWorkspaceItems.length && window.ChatRendering
      ? researchWorkspaceItems.map(window.ChatRendering.renderWorkspaceItem).join('')
      : '<p class="hint">没有符合条件的研究资产。筛选仅检索已持久化元数据。</p>';
    if (status) status.textContent = '已显示 ' + researchWorkspaceItems.length + ' 条研究资产。';
  } catch (_) {
    if (generation !== researchWorkspaceLoadGeneration) return;
    list.innerHTML = '<p class="hint">研究工作台暂时不可用，请稍后重试。</p>';
    if (status) status.textContent = '读取研究工作台失败。';
  }
}

function researchWorkspacePanelIsVisible() {
  var panel = $('#research-workspace');
  var chatPage = $('#page-chat');
  return !!(panel && chatPage && !panel.classList.contains('hidden') && !chatPage.classList.contains('hidden'));
}

function refreshResearchWorkspaceIfOpen() {
  if (researchWorkspacePanelIsVisible()) return loadResearchWorkspace(researchWorkspaceFilters());
  return Promise.resolve();
}

async function loadResearchQuality() {
  var status = $('#research-quality-status');
  if (!status) return;
  status.textContent = '正在读取本地质量摘要…';
  try {
    var response = await fetch('/api/research/quality');
    if (!response.ok) throw new Error('quality unavailable');
    var summary = await response.json();
    status.innerHTML = window.ChatRendering
      ? window.ChatRendering.renderResearchQuality(summary)
      : '尚无本地质量摘要。';
  } catch (_) {
    status.innerHTML = window.ChatRendering
      ? window.ChatRendering.renderResearchQuality({ available: false })
      : '尚无本地质量摘要。';
  }
}

async function toggleResearchFavorite(runId) {
  var item = researchWorkspaceItems.find(function (candidate) { return candidate.run_id === runId; });
  var sessionId = item && item.session_id || researchRunOwners[runId];
  if (!item || !sessionId) return;
  try {
    var response = await fetch('/api/research/runs/' + encodeURIComponent(runId) + '/favorite?session_id=' + encodeURIComponent(sessionId), {
      method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ favorite: !item.favorite }),
    });
    if (!response.ok) throw new Error('favorite failed');
    await loadResearchWorkspace(researchWorkspaceFilters());
  } catch (_) {
    var status = $('#research-workspace-status');
    if (status) status.textContent = '更新收藏失败，请重试。';
  }
}

function downloadResearchExport(content, runId, format) {
  var blob = new Blob([content], { type: format === 'json' ? 'application/json' : 'text/markdown' });
  var link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = 'research-' + runId + '.' + (format === 'json' ? 'json' : 'md');
  document.body.appendChild(link); link.click(); document.body.removeChild(link);
  window.setTimeout(function () { URL.revokeObjectURL(link.href); }, 0);
}

async function exportResearch(runId, format) {
  var sessionId = researchRunOwners[runId] || chatSessionId;
  if (!sessionId || (format !== 'markdown' && format !== 'json')) return;
  var status = $('#research-workspace-status');
  if (status) status.textContent = '正在生成可复核导出…';
  try {
    var response = await fetch('/api/research/runs/' + encodeURIComponent(runId) + '/export?session_id='
      + encodeURIComponent(sessionId) + '&format=' + encodeURIComponent(format));
    if (!response.ok) throw new Error('export failed');
    downloadResearchExport(await response.text(), runId, format);
    var item = researchWorkspaceItems.find(function (candidate) { return candidate.run_id === runId; });
    if (status && window.ChatRendering) status.innerHTML = window.ChatRendering.renderExportState(item ? item.status : 'completed');
  } catch (_) {
    if (status && window.ChatRendering) status.innerHTML = window.ChatRendering.renderExportState('failed');
  }
}

function appendChatNotice(html) {
  var box = $('#chat-history');
  if (!box) return;
  var div = document.createElement('div');
  div.className = 'chat-session-notice';
  div.innerHTML = html;
  box.appendChild(div); scrollChatToBottom();
}

function bindResearchWorkspace() {
  var toggle = $('#research-workspace-toggle');
  var panel = $('#research-workspace');
  var close = $('#research-workspace-close');
  if (!toggle || !panel || toggle.dataset.bound) return;
  toggle.dataset.bound = '1';
  function setOpen(open) {
    panel.classList.toggle('hidden', !open); toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    if (open) { loadResearchWorkspace(researchWorkspaceFilters()); loadResearchQuality(); }
  }
  toggle.addEventListener('click', function () { setOpen(panel.classList.contains('hidden')); });
  close.addEventListener('click', function () { setOpen(false); toggle.focus(); });
  $('#research-filter-apply').addEventListener('click', function () { loadResearchWorkspace(researchWorkspaceFilters()); });
  $('#research-filter-reset').addEventListener('click', function () {
    ['company', 'industry', 'period', 'intent', 'status', 'text'].forEach(function (name) { $('#research-filter-' + name).value = ''; });
    $('#research-filter-favorite').checked = false; loadResearchWorkspace(researchWorkspaceFilters());
  });
  $('#research-filter-text').addEventListener('keydown', function (event) { if (event.key === 'Enter') { event.preventDefault(); loadResearchWorkspace(researchWorkspaceFilters()); } });
  panel.addEventListener('click', function (event) {
    var button = event.target.closest && event.target.closest('[data-research-action]');
    if (!button) return;
    var item = button.closest('.research-workspace-item');
    if (!item) return;
    var runId = item.dataset.researchRunId;
    if (button.dataset.researchAction === 'open') { openChatSession(item.dataset.researchSessionId); return; }
    if (button.dataset.researchAction === 'favorite') { toggleResearchFavorite(runId); return; }
    if (button.dataset.researchAction === 'export') exportResearch(runId, button.dataset.researchFormat);
  });
  if (window.matchMedia && window.matchMedia('(max-width: 390px)').matches) $('#research-workspace-filters').open = false;
}

// ── 历史会话：列表 / 新建 / 切换 ──

async function loadChatSessions() {
  try {
    var res = await fetch('/api/chat/sessions');
    if (res.ok) {
      var data = await res.json();
      chatSessions = data.sessions || [];
    }
  } catch (_) {
    chatSessions = [];
  }
  renderChatSessionList();
  // 读列表不创建会话；报告聚焦跳转由显式入口负责新建。
  if (chatSessionId === null && chatSessions.length
      && !(STATE.chatFocusReport && STATE.chatFocusReport.code)) {
    await openChatSession(chatSessions[0].id);
  }
}

function updateChatSessionIdentity() {
  var identity = $('#chat-session-identity');
  if (!identity) return;
  identity.innerHTML = window.ChatRendering && chatSessionId
    ? window.ChatRendering.renderSessionId(chatSessionId)
    : '';
  bindChatSessionIdentity();
}

function renderChatSessionList() {
  updateChatSessionIdentity();
  var listBox = $('#chat-session-list');
  if (!listBox) return;
  if (!chatSessions.length) {
    listBox.innerHTML = '<p class="hint">暂无历史会话，点击「新会话」开始提问</p>';
    return;
  }
  var busy = !!chatSessionDeleteProgress;
  var allSelected = chatSessions.every(function (session) { return selectedChatSessionIds.has(session.id); });
  var toolbar = chatSessionManageMode ? '<div class="chat-session-bulk"><label><input type="checkbox" class="chat-select-all"'
    + (allSelected ? ' checked' : '') + (busy ? ' disabled' : '') + '> 全选全部 ' + chatSessions.length + ' 个</label>'
    + '<button class="chat-session-btn chat-bulk-delete-btn"' + (selectedChatSessionIds.size && !busy ? '' : ' disabled') + '>'
    + (busy ? '正在删除…' : (allSelected ? '删除全部' : '删除所选') + '（' + selectedChatSessionIds.size + '）') + '</button>'
    + (busy ? '<span class="chat-delete-progress" role="status">已处理 ' + chatSessionDeleteProgress.done + ' / ' + chatSessionDeleteProgress.total + ' 个，请等待完成</span>' : '')
    + '</div>' : '';
  listBox.innerHTML = toolbar + chatSessions.map(function (s) {
    var active = s.id === chatSessionId ? ' active' : '';
    var title = escapeHtml(s.title || '新会话');
    var time = s.updated_at ? new Date(s.updated_at).toLocaleString() : '';
    var selected = selectedChatSessionIds.has(s.id) ? ' checked' : '';
    return '<div class="chat-session-item' + active + '" data-sid="' + escapeHtml(s.id) + '" title="' + escapeHtml(time) + '">' + (chatSessionManageMode ? '<input class="chat-session-select" type="checkbox" aria-label="选择会话：' + title + '" data-sid="' + escapeHtml(s.id) + '"' + selected + (busy ? ' disabled' : '') + '>' : '')
      + '<div class="chat-session-main">'
      + '<div class="chat-session-title">' + title + '</div>'
      + '<div class="chat-session-meta">' + s.message_count + ' 条消息</div>'
      + '</div>'
      + '<div class="chat-session-actions">'
      + '<button class="chat-session-btn chat-rename-btn" data-sid="' + escapeHtml(s.id) + '" title="重命名会话">✎</button>'
      + '<button class="chat-session-btn chat-delete-btn" data-sid="' + escapeHtml(s.id) + '" title="删除会话">🗑</button>'
      + '</div>'
      + '</div>';
  }).join('');
}

function bindChatSessionList() {
  var listBox = $('#chat-session-list');
  if (!listBox || listBox.dataset.bound) return;
  listBox.dataset.bound = '1';
  listBox.addEventListener('click', function (e) {
    if (chatSessionDeleteProgress) return;
    var selectAll = e.target.closest ? e.target.closest('.chat-select-all') : null;
    if (selectAll) { selectedChatSessionIds = new Set(selectAll.checked ? chatSessions.map(function(s) { return s.id; }) : []); renderChatSessionList(); return; }
    var select = e.target.closest ? e.target.closest('.chat-session-select') : null;
    if (select) { select.checked ? selectedChatSessionIds.add(select.dataset.sid) : selectedChatSessionIds.delete(select.dataset.sid); renderChatSessionList(); return; }
    var bulk = e.target.closest ? e.target.closest('.chat-bulk-delete-btn') : null;
    if (bulk) { deleteSelectedChatSessions(); return; }
    var renameBtn = e.target.closest ? e.target.closest('.chat-rename-btn') : null;
    if (renameBtn) { renameChatSession(renameBtn.dataset.sid); return; }
    var delBtn = e.target.closest ? e.target.closest('.chat-delete-btn') : null;
    if (delBtn) { deleteChatSession(delBtn.dataset.sid); return; }
    var item = e.target.closest ? e.target.closest('.chat-session-item') : null;
    if (item && item.dataset.sid) openChatSession(item.dataset.sid);
  });
}

// 清理聊天 DOM 前先销毁其挂载的 Chart.js 实例。
function clearChatHistory() {
  var charts = window.ChatMarketCharts;
  if (charts && typeof charts.destroyAll === 'function') charts.destroyAll();
  var box = $('#chat-history');
  if (box) box.innerHTML = '';
}

function updateChatSessionDeleteUI() {
  ['#chat-manage-btn', '#chat-new-btn'].forEach(function (selector) {
    var button = $(selector);
    if (button) button.disabled = !!chatSessionDeleteProgress;
  });
  updateChatSendBtn();
  renderChatSessionList();
}

async function deleteSelectedChatSessions() {
  if (chatSessionDeleteProgress) return;
  var ids = Array.from(selectedChatSessionIds);
  if (!ids.length || !confirm('确定删除所选 ' + ids.length + ' 个历史会话？删除后不可恢复。')) return;
  chatSessionDeleteProgress = { done: 0, total: ids.length };
  updateChatSessionDeleteUI();
  var deletedSessionIds = [], missingSessionIds = [], requestError = null;
  // Keep this batch size aligned with DeleteSessionsRequest.max_length on the server.
  for (var offset = 0; offset < ids.length; offset += 100) {
    var batchIds = ids.slice(offset, offset + 100);
    try {
      var res = await fetch('/api/chat/sessions/batch-delete', { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({session_ids: batchIds}) });
      if (!res.ok) throw new Error('HTTP ' + res.status);
      var result = await res.json();
      deletedSessionIds = deletedSessionIds.concat(result.deleted_session_ids || []);
      missingSessionIds = missingSessionIds.concat(result.missing_session_ids || []);
      chatSessionDeleteProgress.done += batchIds.length;
      updateChatSessionDeleteUI();
    } catch (err) {
      requestError = err;
      break;
    }
  }

  var resolvedSessionIds = deletedSessionIds.concat(missingSessionIds);
  resolvedSessionIds.forEach(function(sid) {
    var st = chatStreams[sid];
    if (st && st.reader) st.reader.cancel().catch(function() {});
    delete chatStreams[sid];
    selectedChatSessionIds.delete(sid);
  });
  if (resolvedSessionIds.indexOf(chatSessionId) >= 0) { chatSessionId = null; clearChatHistory(); }
  if (!requestError) selectedChatSessionIds.clear();
  try {
    await loadChatSessions();
  } finally {
    chatSessionDeleteProgress = null;
    updateChatSessionDeleteUI();
  }
  if (requestError) {
    if (deletedSessionIds.length) {
      alert('已删除 ' + deletedSessionIds.length + ' 个会话；剩余 ' + (ids.length - resolvedSessionIds.length) + ' 个未处理。批量删除失败：' + (requestError.message || '请稍后重试。'));
    } else {
      alert('批量删除失败：' + (requestError.message || '请稍后重试。'));
    }
    return;
  }
  if (deletedSessionIds.length) alert('已删除 ' + deletedSessionIds.length + ' 个会话。');
}

async function renameChatSession(sid) {
  var s = chatSessions.find(function (x) { return x.id === sid; });
  var cur = s ? (s.title || '新会话') : '';
  var title = prompt('重命名会话', cur);
  if (title === null) return;
  title = title.trim();
  if (!title) return;
  try {
    var res = await fetch('/api/chat/sessions/' + encodeURIComponent(sid), {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title: title }),
    });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    await loadChatSessions();
  } catch (_) { /* 失败保持原状 */ }
}

// 删除历史会话（confirm 确认后删除；当前会话被删则回到最近会话）
async function deleteChatSession(sid) {
  if (!confirm('确定删除该历史会话？删除后不可恢复。')) return;
  try {
    var res = await fetch('/api/chat/sessions/' + encodeURIComponent(sid), { method: 'DELETE' });
    if (!res.ok) throw new Error('HTTP ' + res.status);
    var deleteResult = await res.json();
    var st = chatStreams[sid];
    if (st && st.reader) { try { await st.reader.cancel(); } catch (_) {} }
    delete chatStreams[sid];
    if (chatSessionId === sid) {
      chatSessionId = null;
      clearChatHistory();
    }
    await loadChatSessions();
    var deleteNotice = window.ChatRendering ? window.ChatRendering.renderDeleteResult(deleteResult) : '';
    var history = $('#chat-history');
    if (history && deleteNotice) {
      var notice = document.createElement('div');
      notice.className = 'chat-session-notice';
      notice.innerHTML = deleteNotice;
      history.appendChild(notice);
    }
  } catch (_) { /* 失败保持原状 */ }
}

// Reattach by observing the admitted worker, never by resubmitting its question.
async function recoverActiveChatRun(sid, activeRuns) {
  if (!activeRuns || !activeRuns.length || chatStreams[sid]) return;
  var recovery = { runId: activeRuns[0].run_id, recovering: true, answerText: '' };
  chatStreams[sid] = recovery;
  updateChatSendBtn();
  while (chatStreams[sid] === recovery) {
    await new Promise(function (resolve) { setTimeout(resolve, 1000); });
    if (chatStreams[sid] !== recovery) return;
    try {
      var response = await fetch('/api/chat/sessions/' + encodeURIComponent(sid));
      if (!response.ok && response.status !== 404) continue;
      var data = response.ok ? await response.json() : { active_runs: [] };
      if (chatStreams[sid] !== recovery) return;
      if (data.active_runs && data.active_runs.length) {
        recovery.runId = data.active_runs[0].run_id;
        continue;
      }
      delete chatStreams[sid];
      updateChatSendBtn();
      if (response.ok && chatSessionId === sid) await openChatSession(sid, data);
      return;
    } catch (_) { /* transient read failure: retain identity and retry, never replay */ }
  }
}

var chatSessionLoadSequence = 0;

async function openChatSession(sid, recoveredSession) {
  var loadSequence = ++chatSessionLoadSequence;
  chatSessionId = sid;
  renderChatSessionList();
  var box = $('#chat-history');
  clearChatHistory();
  updateChatSendBtn();
  // 该会话若有进行中的流：显示「生成中」+ 已累积部分（流在后台继续）
  var st = chatStreams[sid];
  if (st && box) {
    var hint = document.createElement('div');
    hint.className = 'chat-msg assistant thinking';
    hint.innerHTML = '<span class="chat-thinking-dots"><span></span><span></span><span></span></span>'
      + '<span class="chat-thinking-text">该会话正在生成中…</span>';
    box.appendChild(hint);
    if (st.answerText) {
      var partial = document.createElement('div');
      partial.className = 'chat-msg assistant';
      partial.innerHTML = renderChatAnswerMarkdown(st.answerText);
      box.appendChild(partial);
    }
  }
  try {
    // The completion poll already read persisted history; do not discard it in
    // favor of a redundant request that could fail after recovery has ended.
    var data = recoveredSession;
    if (!data) {
      var res = await fetch('/api/chat/sessions/' + sid);
      if (res.ok) data = await res.json();
    }
    if (data) {
      if (chatSessionId !== sid || loadSequence !== chatSessionLoadSequence) return;
      if (!chatStreams[sid] && data.active_runs && data.active_runs.length) {
        appendThinkingBubble('#chat-history');
        recoverActiveChatRun(sid, data.active_runs);
      }
      for (var messageIndex = 0; messageIndex < (data.messages || []).length; messageIndex++) {
        var m = data.messages[messageIndex];
        if (!m || !m.role) continue;
        if (m.role === 'user') {
          if (m.content) appendChatMsg('#chat-history', 'user', m.content, m.created_at);
        } else if (m.role === 'assistant') {
          var researchRun = null;
          var researchId = m.run && m.run.research_run_id;
          if (researchId) {
            try {
              var researchResponse = await fetch('/api/chat/research/' + encodeURIComponent(researchId)
                + '?session_id=' + encodeURIComponent(sid));
              if (researchResponse.ok) researchRun = (await researchResponse.json()).run;
            } catch (_) { /* answer remains readable if a historic research record is unavailable */ }
          }
          // Reads may finish after navigation or a recovery reload of the same session.
          if (chatSessionId !== sid || loadSequence !== chatSessionLoadSequence) return;
          appendAssistantRun('#chat-history', { content: m.content, run: m.run, research_run: researchRun,
            created_at: m.created_at });
        }
      }
    }
  } catch (_) { /* 加载失败保持空会话 */ }
  scrollChatToBottom();
}

function newChatSession() {
  // 优先锚定历史中「未对话过的新会话」（空会话），避免反复创建导致堆积
  var empty = chatSessions.find(function (s) { return s.message_count === 0; });
  if (empty) {
    openChatSession(empty.id);
    return;
  }
  // 无空会话：创建新空会话（历史列表新增一条）
  chatSessionId = null;
  clearChatHistory();
  renderChatSessionList();
  updateChatSendBtn();
  fetch('/api/chat/sessions', { method: 'POST' })
    .then(function (res) { return res.ok ? res.json() : null; })
    .then(function (d) {
      if (d && d.session_id) {
        chatSessionId = d.session_id;
        // Refresh the data, not just the old DOM, so select-all includes this row.
        return loadChatSessions();
      }
    })
    .catch(function () { /* 创建失败：保持无会话状态，提问时后端兜底复用 */ });
  var input = $('#chat-input');
  if (input) input.focus();
}

function scrollChatToBottom() {
  var box = $('#chat-history');
  if (box) box.scrollTop = box.scrollHeight;
}

// 按当前会话状态刷新发送/停止按钮
function updateChatSendBtn() {
  var sendBtn = $('#chat-send-btn');
  if (!sendBtn) return;
  var streaming = !!chatStreams[chatStreamKey()];
  sendBtn.textContent = streaming ? '⏹ 停止' : '发送';
  sendBtn.classList.toggle('danger', streaming);
  sendBtn.onclick = streaming ? function () { stopChatStream(); } : null;
  sendBtn.disabled = !STATE.aiConfigured || !!chatSessionDeleteProgress;
}

// ── 流式问答（SSE）+ 思考状态 ──

function appendThinkingBubble(sel) {
  var box = $(sel);
  if (!box) return null;
  var div = document.createElement('div');
  div.className = 'chat-msg assistant thinking';
  div.innerHTML = '<span class="chat-thinking-dots"><span></span><span></span><span></span></span>'
    + '<span class="chat-thinking-text">正在分析你的问题…</span>';
  box.appendChild(div);
  scrollChatToBottom();
  return div;
}

function setThinkingText(thinkingEl, text) {
  if (!thinkingEl) return;
  var txtEl = thinkingEl.querySelector ? thinkingEl.querySelector('.chat-thinking-text') : null;
  if (txtEl) txtEl.textContent = text;
}

function appendWebSources(sel, sources) {
  var box = $(sel);
  if (!box || !sources || !sources.length) return;
  var references = window.ChatRendering
    ? window.ChatRendering.webSourceReferences(sources)
    : [];
  var rows = references.map(function (source) {
    var title = escapeHtml(source.title || source.url);
    var url = escapeHtml(source.url);
    var meta = source.published_date ? '<span class="web-source-date">' + escapeHtml(source.published_date) + '</span>' : '';
    return '<li><a href="' + url + '" target="_blank" rel="noopener noreferrer">' + title + '</a>' + meta + '</li>';
  });
  if (!rows.length) return;
  var div = document.createElement('section');
  div.className = 'chat-web-sources';
  div.setAttribute('aria-label', '网页补充来源');
  div.innerHTML = '<div class="chat-web-sources-head">网页补充来源</div><ul>' + rows.join('') + '</ul>';
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

function renderChatClarificationOptions(container, options, onSelect) {
  if (!container || !Array.isArray(options) || options.length < 2 || options.length > 5) return null;
  var card = document.createElement('div');
  card.className = 'chat-clarification-options';
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', '请选择一个选项');
  options.forEach(function (option) {
    if (typeof option !== 'string' || !option.trim() || option.length > 80) return;
    var button = document.createElement('button');
    button.type = 'button';
    button.className = 'chat-clarification-option';
    button.textContent = option;
    button.addEventListener('click', function () {
      Array.prototype.forEach.call(card.querySelectorAll('button'), function (item) { item.disabled = true; });
      onSelect(option);
    });
    card.appendChild(button);
  });
  if (card.children.length < 2) return null;
  container.appendChild(card);
  return card;
}

function parseSseFrame(frame) {
  var event = '', dataLines = [];
  frame.split('\n').forEach(function (line) {
    if (line.indexOf('event:') === 0) event = line.slice(6).trim();
    else if (line.indexOf('data:') === 0) dataLines.push(line.slice(5).trim());
  });
  if (!dataLines.length) return null;
  var data;
  try { data = JSON.parse(dataLines.join('\n')); } catch (_) { return null; }
  return { event: event, data: data };
}

// 补充财报必须由用户显式勾选后才能授权；这里不保存 URL、路径或错误堆栈。
function renderSupplementConsent(container, payload, handlers) {
  if (!container || !payload) return null;
  var selected = new Set();
  var card = document.createElement('section');
  card.className = 'chat-supplement-consent';
  card.setAttribute('aria-live', 'polite');
  card.setAttribute('aria-label', '补充财报授权');
  var title = document.createElement('h3');
  title.textContent = '需要补充财报原文';
  var reason = document.createElement('p');
  reason.className = 'chat-supplement-reason';
  reason.textContent = payload.reason || '需要补充报告原文后才能继续回答。';
  var hint = document.createElement('p');
  hint.className = 'chat-supplement-hint';
  hint.textContent = '请选择最多 ' + payload.limit + ' 份报告；未选择不会下载。';
  var list = document.createElement('div');
  list.className = 'chat-supplement-candidates';
  (payload.candidates || []).forEach(function (candidate, index) {
    var row = document.createElement('label');
    row.className = 'chat-supplement-candidate';
    var checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    checkbox.checked = false;
    checkbox.value = candidate.id;
    checkbox.setAttribute('aria-label', '选择 ' + (candidate.label || candidate.name || ('报告 ' + (index + 1))));
    var text = document.createElement('span');
    text.textContent = candidate.label || candidate.name || candidate.id;
    checkbox.addEventListener('change', function () {
      if (checkbox.checked) {
        if (selected.size >= payload.limit) {
          checkbox.checked = false;
          updateSelectionState();
          return;
        }
        selected.add(candidate.id);
      } else {
        selected.delete(candidate.id);
      }
      updateSelectionState();
    });
    row.appendChild(checkbox);
    row.appendChild(text);
    list.appendChild(row);
  });
  var actions = document.createElement('div');
  actions.className = 'chat-supplement-actions';
  var decline = document.createElement('button');
  decline.type = 'button';
  decline.className = 'btn chat-supplement-decline';
  decline.textContent = '不补充，继续回答';
  var approve = document.createElement('button');
  approve.type = 'button';
  approve.className = 'btn primary chat-supplement-approve';
  approve.textContent = '下载所选报告并继续';
  function updateSelectionState() {
    approve.disabled = selected.size === 0;
    approve.textContent = '下载所选报告并继续（' + selected.size + '/' + payload.limit + '）';
  }
  updateSelectionState();
  var status = document.createElement('p');
  status.className = 'chat-supplement-status';
  status.setAttribute('role', 'status');
  status.hidden = true;
  function setBusy(busy, message) {
    card.setAttribute('aria-busy', busy ? 'true' : 'false');
    var checkboxes = list.querySelectorAll('input[type="checkbox"]');
    for (var boxIndex = 0; boxIndex < checkboxes.length; boxIndex++) checkboxes[boxIndex].disabled = busy;
    decline.disabled = busy;
    approve.disabled = busy || selected.size === 0;
    status.hidden = !message;
    status.textContent = message || '';
  }
  function act(action) {
    setBusy(true, action === 'approve' ? '正在下载所选报告…' : '正在整理已有资料，继续回答…');
    var task = action === 'approve'
      ? handlers.approve(Array.from(selected))
      : handlers.decline();
    Promise.resolve(task).catch(function () {
      setBusy(false, '这次没有完成报告补充，已根据现有资料回答。');
      if (handlers.error) handlers.error();
    });
  }
  decline.addEventListener('click', function () { act('decline'); });
  approve.addEventListener('click', function () { act('approve'); });
  actions.appendChild(decline);
  actions.appendChild(approve);
  card.appendChild(title);
  card.appendChild(reason);
  card.appendChild(hint);
  card.appendChild(list);
  card.appendChild(actions);
  card.appendChild(status);
  container.appendChild(card);
  scrollChatToBottom();
  return { card: card, setBusy: setBusy, setStatus: function (message) { setBusy(true, message); } };
}

async function consumeSupplementStream(response, handlers) {
  if (!response.ok || !response.body) throw new Error('补充请求失败');
  var reader = response.body.getReader();
  var decoder = new TextDecoder();
  var buffer = '';
  var terminalDone = false;
  while (true) {
    var chunk = await reader.read();
    if (chunk.done) break;
    buffer += decoder.decode(chunk.value, { stream: true });
    var frames = buffer.split('\n\n');
    buffer = frames.pop();
    for (var i = 0; i < frames.length; i++) {
      var parsed = parseSseFrame(frames[i]);
      if (parsed && parsed.event === 'done') terminalDone = true;
      if (parsed && handlers[parsed.event]) handlers[parsed.event](parsed.data);
    }
  }
  if (buffer.trim()) {
    var finalFrame = parseSseFrame(buffer.trim());
    if (finalFrame && finalFrame.event === 'done') terminalDone = true;
    if (finalFrame && handlers[finalFrame.event]) handlers[finalFrame.event](finalFrame.data);
  }
  // EOF without done/error is not a successful authorization resolution.
  if (!terminalDone) throw new Error('补充流未完成');
}

// 停止当前会话的流式生成（中断 SSE；后端会把已生成部分保存进历史）
function stopChatStream() {
  var st = chatStreams[chatStreamKey()];
  if (st) {
    st.stopped = true;
    if (st.runId && chatSessionId) {
      fetch('/api/chat/runs/' + encodeURIComponent(st.runId) + '/cancel', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ session_id: chatSessionId }), keepalive: true,
      }).catch(function () { /* 流断开仍会触发服务端协作式取消 */ });
    }
    if (st.reader) {
      try { st.reader.cancel(); } catch (_) { /* 忽略取消异常 */ }
    }
  }
}

// ── 暂存草稿：当前会话流式进行中，输入框新消息先暂存，待对话结束后提交 ──
var chatDrafts = [];   // 暂存消息文本列表（多条合并为一条提交）

function renderDraftBar() {
  var bar = $('#chat-draft-bar');
  if (!bar) return;
  if (!chatDrafts.length) {
    bar.classList.add('hidden');
    bar.innerHTML = '';
    return;
  }
  bar.classList.remove('hidden');
  bar.innerHTML = '<div class="chat-draft-items">'
    + chatDrafts.map(function (d, i) {
        return '<div class="chat-draft-item">'
          + '<span class="chat-draft-text">' + escapeHtml(d) + '</span>'
          + '<button class="chat-draft-remove" data-i="' + i + '" title="删除">×</button>'
          + '</div>';
      }).join('')
    + '</div>'
    + '<div class="chat-draft-actions">'
    + '<span class="chat-draft-hint">已暂存 ' + chatDrafts.length + ' 条，提交时合并为一条消息</span>'
    + '<button id="chat-draft-submit" class="btn primary chat-draft-submit" title="打断当前回答并提交暂存内容">提交暂存</button>'
    + '</div>';
  bindDraftBar();
}

function bindDraftBar() {
  var bar = $('#chat-draft-bar');
  if (!bar || bar.dataset.bound) return;
  bar.dataset.bound = '1';
  bar.addEventListener('click', function (e) {
    var rm = e.target.closest ? e.target.closest('.chat-draft-remove') : null;
    if (rm && rm.dataset.i !== undefined) {
      var idx = parseInt(rm.dataset.i, 10);
      if (!isNaN(idx)) removeDraft(idx);
      return;
    }
    var submit = e.target.closest ? e.target.closest('#chat-draft-submit') : null;
    if (submit) stopAndSubmitDrafts();
  });
}

function removeDraft(idx) {
  if (idx >= 0 && idx < chatDrafts.length) {
    chatDrafts.splice(idx, 1);
    renderDraftBar();
  }
}

// 打断当前对话并提交暂存内容（多条合并为一条消息）
async function stopAndSubmitDrafts() {
  var key = chatStreamKey();
  var st = chatStreams[key];
  if (st) {
    st.draftsTaken = true;   // 草稿由本流程接管，避免流结束时自动提交重复
    stopChatStream();        // 打断当前流（后端保存已生成部分）
  }
  // 等待当前流真正结束（最多 10 秒）
  var deadline = Date.now() + 10000;
  while (chatStreams[key] && Date.now() < deadline) {
    await new Promise(function (r) { setTimeout(r, 100); });
  }
  var texts = chatDrafts.slice();
  chatDrafts = [];
  renderDraftBar();
  if (!texts.length) return;
  var merged = texts.join('\n\n');
  var input = $('#chat-input');
  if (input) input.value = '';
  await submitQuestion(merged, chatStreamKey());
}

async function sendChatQA() {
  if (chatSessionDeleteProgress) return;
  var input = $('#chat-input');
  if (!input) return;
  var q = input.value.trim();
  if (!q) return;
  var key = chatStreamKey();
  if (chatStreams[key]) {
    // 当前会话有流在跑：进入暂存区，不打断当前对话
    chatDrafts.push(q);
    input.value = '';
    renderDraftBar();
    return;
  }
  input.value = '';
  await submitQuestion(q, key);
}

async function resolveSupplementConsent(supplementId, action, candidateIds, card) {
  // decline 载荷刻意不含 candidate_ids；后端据此拒绝任何隐式选择。
  var body = action === 'decline'
    ? { session_id: chatSessionId, action: 'decline' }
    : { session_id: chatSessionId, action: 'approve', candidate_ids: candidateIds };
  var response = await fetch('/api/chat/supplements/' + encodeURIComponent(supplementId) + '/resolve', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  var answerText = '';
  await consumeSupplementStream(response, {
    session: function (data) {
      if (data.session_id) chatSessionId = data.session_id;
    },
    supplement_download_started: function () {
      card.setStatus('正在下载所选财报…');
    },
    supplement_downloaded: function () {
      card.setStatus('报告已下载，正在整理内容…');
    },
    supplement_ingested: function () {
      card.setStatus('报告内容已准备好，正在继续回答…');
    },
    supplement_failed: function () {
      card.setStatus('部分报告未能补充，正在根据已有资料继续回答…');
    },
    delta: function (data) {
      answerText += data.text || '';
    },
    done: function (data) {
      card.card.remove();
      appendAssistantRun('#chat-history', { content: data.answer || answerText, run: data.run,
        created_at: new Date().toISOString() });
      appendChatElapsed('#chat-history', data.elapsed_seconds);
      appendAnalysisCitations('#chat-history', data.citations || []);
      scrollChatToBottom();
      loadChatSessions().then(function () { renderChatSessionList(); });
    },
    error: function () {
      throw new Error('补充恢复失败');
    },
  });
}

async function submitQuestion(q, key) {
  appendChatMsg('#chat-history', 'user', q, new Date().toISOString());
  renderDraftBar();   // 流开始：草稿按钮切换为「打断并提交」
  var sendBtn = $('#chat-send-btn');
  if (sendBtn) {
    sendBtn.textContent = '⏹ 停止';
    sendBtn.disabled = false;
    sendBtn.classList.add('danger');
    sendBtn.onclick = function () { stopChatStream(); };
  }

  // 思考状态：模型首个内容前提示「正在处理中」；工具调用展示可解释中间态。
  var st = { reader: null, stopped: false, answerText: '', hasContent: false,
             finishedNormally: false, draftsTaken: false, toolStepCount: 0,
             executionStepEls: Object.create(null) };
  chatStreams[key] = st;
  var thinkingEl = appendThinkingBubble('#chat-history');
  var toolStepsEl = null;   // 工具调用步骤区块（⏳ 调用中 → ✅ 已获取）
  var stageEl = null;
  var assistantEl = null;
  var scopeEl = null;       // scope_resolved 时首部展示的范围摘要（done 时合并进最终回答）
  var researchStreamEl = null;

  function clearResearchProgress() {
    if (researchStreamEl && researchStreamEl.parentNode) researchStreamEl.parentNode.removeChild(researchStreamEl);
    researchStreamEl = null;
  }

  function clearTransientStage() {
    if (stageEl && stageEl.parentNode) stageEl.parentNode.removeChild(stageEl);
    stageEl = null;
    if (toolStepsEl && !toolStepsEl.children.length) {
      if (toolStepsEl.parentNode) toolStepsEl.parentNode.removeChild(toolStepsEl);
      toolStepsEl = null;
    }
  }

  function renderResearchProgress() {
    if (!isCurrentChatStream(key) || !st.researchRun) return;
    if (!researchStreamEl) {
      researchStreamEl = document.createElement('section');
      researchStreamEl.className = 'research-stream-progress';
      researchStreamEl.setAttribute('aria-live', 'polite');
      if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.insertBefore(researchStreamEl, thinkingEl.nextSibling);
      else $('#chat-history').appendChild(researchStreamEl);
    }
    var rendering = window.ChatRendering;
    researchStreamEl.innerHTML = rendering
      ? rendering.renderResearchPlan(st.researchRun.plan) + rendering.renderResearchSteps(st.researchRun)
      : '';
    if (st.researchBlocked) {
      var blocked = document.createElement('div');
      blocked.className = 'research-step research-step-failed';
      blocked.textContent = '暂时无法继续：' + st.researchBlocked;
      researchStreamEl.appendChild(blocked);
    }
    scrollChatToBottom();
  }

  try {
    var body = { question: q, session_id: chatSessionId, scope_mode: currentScopeMode() };
    if (STATE.chatFocusReport && STATE.chatFocusReport.code && STATE.chatFocusReport.period) {
      body.focus_report = { code: STATE.chatFocusReport.code, period: STATE.chatFocusReport.period };
    }
    var res = await fetch('/api/chat/stream', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    });
    if (!res.ok || !res.body) {
      throw new Error('暂时无法开始回答，请稍后重试。');
    }

    var reader = res.body.getReader();
    st.reader = reader;
    var decoder = new TextDecoder();
    var buffer = '';
    var done = false;

    function handleFrame(frame) {
      var parsed = parseSseFrame(frame);
      if (!parsed) return;
      if (parsed.event === 'session') {
        // 新会话在首帧获得真实 session_id：把流归属迁移到该 id
        var newSid = parsed.data.session_id;
        if (key === '__new__' && newSid) {
          delete chatStreams['__new__'];
          key = newSid;
          chatStreams[key] = st;
          chatSessionId = newSid;
          updateChatSessionIdentity();
          renderChatSessionList();
        }
      } else if (parsed.event === 'clarification') {
        st.clarificationOptions = Array.isArray(parsed.data.options) ? parsed.data.options : [];
      } else if (parsed.event === 'scope_resolved') {
        // 范围合同到达：先在回答首部展示不可变范围摘要；最终回答由持久化 run.scope 重渲染。
        st.scope = parsed.data.scope || null;
        if (isCurrentChatStream(key)) {
          var scopeHtml = window.ChatRendering ? window.ChatRendering.renderScope(st.scope, st.run) : '';
          if (scopeHtml) {
            scopeEl = document.createElement('div');
            scopeEl.className = 'chat-scope-wrapper';
            scopeEl.innerHTML = scopeHtml;
            if (thinkingEl && thinkingEl.parentNode) {
              thinkingEl.parentNode.insertBefore(scopeEl, thinkingEl.nextSibling);
            } else {
              $('#chat-history').appendChild(scopeEl);
            }
            scrollChatToBottom();
          }
        }
      } else if (parsed.event === 'policy_resolved') {
        st.policy = parsed.data || null;
      } else if (parsed.event === 'fact' || parsed.event === 'conflict' || parsed.event === 'verification') {
        // Done carries the durable run. Consume the incremental event without
        // exposing internal JSON or duplicating transient content.
        st[parsed.event] = parsed.data || null;
      } else if (parsed.event === 'run_started') {
        st.runId = parsed.data.run_id || '';
      } else if (parsed.event === 'artifact') {
        // 完整证据包由 done 的 run 统一渲染；此处仅确认事件已被消费。
        st.artifactCount = (st.artifactCount || 0) + 1;
      } else if (parsed.event === 'delta') {
        var text = parsed.data.text || '';
        if (text) {
          st.hasContent = true;
          st.answerText += text;
          if (!isCurrentChatStream(key)) return;  // 已切到别的会话：后台累积
          if (!assistantEl) {
            // 首个内容增量：移除思考气泡，切换为流式文本容器。
            if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
            thinkingEl = null;
            assistantEl = document.createElement('div');
            assistantEl.className = 'chat-msg assistant streaming';
            assistantEl.textContent = '';
            $('#chat-history').appendChild(assistantEl);
          }
          var streamingAnswer = window.ChatRendering
            ? window.ChatRendering.normalizeAssistantMarkdown(st.answerText)
            : st.answerText;
          assistantEl.innerHTML = renderChatAnswerMarkdown(streamingAnswer);
          scrollChatToBottom();
        }
      } else if (parsed.event === 'reasoning_stage') {
        if (isCurrentChatStream(key)) {
          var stageMessage = parsed.data.message || '正在准备回答…';
          if (thinkingEl) setThinkingText(thinkingEl, stageMessage);
          if (!toolStepsEl) {
            toolStepsEl = document.createElement('div');
            toolStepsEl.className = 'chat-tool-steps';
            toolStepsEl.setAttribute('role', 'status');
            toolStepsEl.setAttribute('aria-live', 'polite');
            if (thinkingEl && thinkingEl.parentNode) {
              thinkingEl.parentNode.insertBefore(toolStepsEl, thinkingEl.nextSibling);
            } else {
              $('#chat-history').appendChild(toolStepsEl);
            }
          }
          if (!stageEl) {
            stageEl = document.createElement('div');
            stageEl.className = 'chat-tool-step stage';
            toolStepsEl.appendChild(stageEl);
          }
          stageEl.textContent = stageMessage;
          scrollChatToBottom();
        }
      } else if (/^execution_step_(started|completed|failed)$/.test(parsed.event)) {
        if (isCurrentChatStream(key)) {
          if (!toolStepsEl) {
            toolStepsEl = document.createElement('div');
            toolStepsEl.className = 'chat-tool-steps';
            toolStepsEl.setAttribute('role', 'status');
            toolStepsEl.setAttribute('aria-live', 'polite');
            if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.insertBefore(toolStepsEl, thinkingEl.nextSibling);
            else $('#chat-history').appendChild(toolStepsEl);
          }
          var executionId = String(parsed.data.id || 'step');
          var executionRow = st.executionStepEls[executionId];
          if (!executionRow) {
            executionRow = document.createElement('div');
            executionRow.className = 'chat-tool-step';
            st.executionStepEls[executionId] = executionRow;
            toolStepsEl.appendChild(executionRow);
          }
          var phase = parsed.event.slice('execution_step_'.length);
          executionRow.className = 'chat-tool-step ' + (phase === 'started' ? 'running' : phase === 'failed' ? 'failed' : 'done');
          var stepMessage = window.ChatRendering && window.ChatRendering.executionStepMessage
            ? window.ChatRendering.executionStepMessage(parsed.data.kind, phase)
            : (phase === 'started' ? '正在准备分析…' : phase === 'failed' ? '这一步暂未完成' : '已完成');
          executionRow.textContent = (phase === 'started' ? '⏳ ' : phase === 'failed' ? '❌ ' : '✅ ')
            + stepMessage;
          scrollChatToBottom();
        }
      } else if (parsed.event === 'tool_call') {
        // MCP 工具调用：更新思考文案 + 添加工具步骤（⏳ 调用中）
        var toolName = parsed.data.name || '';
        if (isCurrentChatStream(key)) {
          var toolActivity = window.ChatRendering && window.ChatRendering.chatToolActivity
            ? window.ChatRendering.chatToolActivity(toolName, 'started') : '正在查询相关数据…';
          if (thinkingEl) setThinkingText(thinkingEl, toolActivity);
          if (!toolStepsEl) {
            toolStepsEl = document.createElement('div');
            toolStepsEl.className = 'chat-tool-steps';
            toolStepsEl.setAttribute('role', 'status');
            toolStepsEl.setAttribute('aria-live', 'polite');
            // 工具步骤同样保持在最终内容之前
            if (assistantEl && assistantEl.parentNode) {
              assistantEl.parentNode.insertBefore(toolStepsEl, assistantEl);
            } else if (thinkingEl && thinkingEl.parentNode) {
              thinkingEl.parentNode.insertBefore(toolStepsEl, thinkingEl.nextSibling);
            } else {
              $('#chat-history').appendChild(toolStepsEl);
            }
          }
          st.toolStepCount += 1;
          var step = document.createElement('div');
          step.className = 'chat-tool-step running';
          step.dataset.name = toolName;
          step.textContent = '⏳ ' + toolActivity;
          toolStepsEl.appendChild(step);
          scrollChatToBottom();
        }
      } else if (parsed.event === 'tool_result') {
        // 工具返回：对应步骤标记为已获取，保持中间态可见
        var rName = parsed.data.name || '';
        if (isCurrentChatStream(key) && toolStepsEl) {
          var ok = parsed.data.ok !== false;
          var steps = toolStepsEl.children;
          for (var si = steps.length - 1; si >= 0; si--) {
            if (steps[si].dataset && steps[si].dataset.name === rName
                && steps[si].className.indexOf('running') >= 0) {
              steps[si].className = ok ? 'chat-tool-step done' : 'chat-tool-step failed';
              var resultMessage = window.ChatRendering && window.ChatRendering.chatToolActivity
                ? window.ChatRendering.chatToolActivity(rName, ok ? 'completed' : 'failed')
                : (ok ? '已获取相关数据' : '暂时无法获取相关数据');
              steps[si].textContent = (ok ? '✅ ' : '❌ ') + resultMessage;
              break;
            }
          }
          if (thinkingEl) setThinkingText(thinkingEl, ok ? '已获取所需数据，正在整理回答…' : '部分数据暂时无法获取，正在根据已有信息回答…');
          scrollChatToBottom();
        }
      } else if (parsed.event === 'supplement_needed') {
        // 本轮到此等待明确授权：移除临时思考状态，绝不自动触发下载。
        done = true;
        st.finishedNormally = true;
        if (parsed.data.session_id) chatSessionId = parsed.data.session_id;
        if (isCurrentChatStream(key)) {
          if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
          if (scopeEl && scopeEl.parentNode) scopeEl.parentNode.removeChild(scopeEl);
          thinkingEl = null;
          scopeEl = null;
          var consent = renderSupplementConsent($('#chat-history'), parsed.data, {
            approve: function (candidateIds) {
              return resolveSupplementConsent(parsed.data.supplement_id, 'approve', candidateIds, consent);
            },
            decline: function () {
              return resolveSupplementConsent(parsed.data.supplement_id, 'decline', [], consent);
            },
            error: function () {
              if (consent.card.parentNode) consent.card.remove();
              appendAssistantRun('#chat-history', {
                content: '这次没有完成报告补充，已根据现有资料回答。',
                run: { status: 'partial' },
                created_at: new Date().toISOString(),
              });
              scrollChatToBottom();
            },
          });
        }
      } else if (parsed.event === 'research_plan') {
        st.researchPlan = parsed.data.plan || null;
        st.researchRun = { plan: st.researchPlan, status: 'running', step_runs: [] };
        renderResearchProgress();
      } else if (parsed.event === 'research_running') {
        st.researchRun = parsed.data.run || st.researchRun;
        renderResearchProgress();
      } else if (parsed.event === 'research_step_started' || parsed.event === 'research_step_completed' || parsed.event === 'research_step_failed') {
        if (!st.researchRun) st.researchRun = { plan: st.researchPlan || {}, status: 'running', step_runs: [] };
        var stepId = String(parsed.data.step_id || '');
        var steps = st.researchRun.step_runs;
        var index = steps.findIndex(function (step) { return step.step_id === stepId; });
        var stepRun = { step_id: stepId, status: parsed.data.status || 'running' };
        if (index >= 0) steps[index] = stepRun;
        else steps.push(stepRun);
        renderResearchProgress();
      } else if (parsed.event === 'research_blocked') {
        st.researchBlocked = parsed.data.reason || '暂时无法继续研究';
        if (st.researchRun) st.researchRun.status = 'partial';
        renderResearchProgress();
      } else if (parsed.event === 'research_done') {
        st.researchRun = parsed.data.run || st.researchRun;
        renderResearchProgress();
      } else if (parsed.event === 'done' || parsed.event === 'stopped') {
        done = true;
        st.finishedNormally = parsed.event === 'done';
        st.answerText = parsed.data.answer || st.answerText;
        if (parsed.data.session_id) chatSessionId = parsed.data.session_id;
        if (isCurrentChatStream(key)) {
          if (assistantEl && assistantEl.parentNode) assistantEl.parentNode.removeChild(assistantEl);
          if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
          if (scopeEl && scopeEl.parentNode) scopeEl.parentNode.removeChild(scopeEl);
          thinkingEl = null;
          scopeEl = null;
          clearResearchProgress();
          appendAssistantRun('#chat-history', { content: st.answerText, run: parsed.data.run,
            research_run: st.researchRun || parsed.data.research_run, created_at: new Date().toISOString() });
          appendChatElapsed('#chat-history', parsed.data.elapsed_seconds);
          // analysis 来源引用未进入 run.artifacts，只保留在旧 citations 字段一个版本；
          // PDF/网页/实时工具已由 renderRunArtifacts 统一渲染。
          appendAnalysisCitations('#chat-history', parsed.data.citations || []);
          var clarificationOptions = Array.isArray(parsed.data.clarification_options)
            ? parsed.data.clarification_options : st.clarificationOptions;
          if (parsed.data.clarification && clarificationOptions && clarificationOptions.length >= 2) {
            renderChatClarificationOptions($('#chat-history'), clarificationOptions, function (choice) {
              submitQuestion(q + '\n\n我选择：' + choice, chatStreamKey());
            });
          }
          if (parsed.data.retrieval_degraded) {
            var retrievalWarning = document.createElement('div');
            retrievalWarning.className = 'chat-retrieval-warning';
            retrievalWarning.textContent = '⚠️ 本次无法查询本地财报，因此回答未引用 PDF 原文';
            $('#chat-history').appendChild(retrievalWarning);
          }
          scrollChatToBottom();
        }
        // 刷新会话列表（新会话或更新时间变化），并选中当前会话
        loadChatSessions().then(function () {
          if (chatSessionId) {
            renderChatSessionList();
            var activeItem = document.querySelector('.chat-session-item[data-sid="' + chatSessionId + '"]');
            if (activeItem) activeItem.classList.add('active');
          }
        });
      } else if (parsed.event === 'error') {
        st.failedRun = parsed.data.run || { status: 'failed', id: st.runId || '' };
        st.safeErrorMessage = parsed.data.error || '回答时遇到问题，请稍后重试。';
        throw new Error(st.safeErrorMessage);
      }
    }

    while (true) {
      var chunk = await reader.read();
      if (chunk.done) break;
      buffer += decoder.decode(chunk.value, { stream: true });
      var frames = buffer.split('\n\n');
      buffer = frames.pop();
      for (var i = 0; i < frames.length; i++) handleFrame(frames[i]);
    }
    st.reader = null;
    if (buffer.trim()) handleFrame(buffer.trim());
    if (!done) {
      // 未收到 done：用户主动停止或连接中断
      if (isCurrentChatStream(key)) {
        if (assistantEl && assistantEl.parentNode) assistantEl.parentNode.removeChild(assistantEl);
        if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
        if (scopeEl && scopeEl.parentNode) scopeEl.parentNode.removeChild(scopeEl);
        thinkingEl = null;
        scopeEl = null;
        clearResearchProgress();
        appendAssistantRun('#chat-history', {
          content: st.answerText || (st.stopped ? '回答已停止。' : '连接中断，回答未能完整生成。'),
          run: { status: st.stopped ? 'stopped' : 'failed', id: st.runId || '', research_run_id: (st.researchRun && st.researchRun.id) || '' },
          research_run: st.researchRun || null,
          created_at: new Date().toISOString(),
        });
        scrollChatToBottom();
      }
      // 部分回答已由后端保存进会话历史，刷新列表
      loadChatSessions();
    }
  } catch (err) {
    if (st.stopped) {
      // 用户主动停止：不报错，保留已生成部分
      if (isCurrentChatStream(key)) {
        if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
        if (assistantEl && assistantEl.parentNode) assistantEl.parentNode.removeChild(assistantEl);
        if (scopeEl && scopeEl.parentNode) scopeEl.parentNode.removeChild(scopeEl);
        thinkingEl = null;
        scopeEl = null;
        clearResearchProgress();
        appendAssistantRun('#chat-history', {
          content: st.answerText,
          run: { status: 'stopped', id: st.runId || '', research_run_id: (st.researchRun && st.researchRun.id) || '' },
          research_run: st.researchRun || null,
          created_at: new Date().toISOString(),
        });
        scrollChatToBottom();
      }
      loadChatSessions();
    } else {
      if (isCurrentChatStream(key)) {
        if (thinkingEl && thinkingEl.parentNode) thinkingEl.parentNode.removeChild(thinkingEl);
        if (assistantEl && assistantEl.parentNode) assistantEl.parentNode.removeChild(assistantEl);
        if (scopeEl && scopeEl.parentNode) scopeEl.parentNode.removeChild(scopeEl);
        thinkingEl = null;
        scopeEl = null;
        clearResearchProgress();
        appendAssistantRun('#chat-history', {
          content: '⚠️ ' + (st.safeErrorMessage || '暂时无法连接问答服务，请稍后重试。'),
          run: st.failedRun || { status: 'failed', id: st.runId || '' },
          research_run: st.researchRun || null,
          created_at: new Date().toISOString(),
        });
        scrollChatToBottom();
      }
    }
  } finally {
    clearTransientStage();
    delete chatStreams[key];
    // A lost transport does not stop the admitted worker. Observe its original
    // run until the persisted answer is available; never resubmit the question.
    if (!done && !st.stopped && st.runId) {
      recoverActiveChatRun(key, [{ run_id: st.runId }]);
    }
    updateChatSendBtn();
    renderDraftBar();
    // 对话正常结束后：暂存内容自动合并提交（用户打断/中断时不自动提交）
    if (st.finishedNormally && !st.draftsTaken && chatDrafts.length) {
      autoSubmitDrafts();
    }
  }
}

// 自动提交全部暂存内容（合并为一条消息）
async function autoSubmitDrafts() {
  var texts = chatDrafts.slice();
  chatDrafts = [];
  renderDraftBar();
  if (!texts.length) return;
  var input = $('#chat-input');
  if (input) input.value = '';
  await submitQuestion(texts.join('\n\n'), chatStreamKey());
}

function formatChatTimestamp(value) {
  if (!value) return '';
  var date = new Date(value);
  if (!Number.isFinite(date.getTime())) return '';
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
  }).format(date);
}

function appendMessageTimestamp(parent, value) {
  var text = formatChatTimestamp(value);
  if (!text) return;
  var time = document.createElement('time');
  time.className = 'chat-msg-time';
  time.dateTime = value;
  time.textContent = text;
  parent.appendChild(time);
}

function appendChatMsg(sel, role, content, createdAt) {
  var box = $(sel);
  if (!box) return;
  var div = document.createElement('div');
  div.className = 'chat-msg ' + role;
  if (role === 'user' && div.dataset) div.dataset.question = String(content == null ? '' : content);
  var displayed = window.ChatRendering
    ? window.ChatRendering.normalizeAssistantMarkdown(content)
    : content;
  div.innerHTML = role === 'user' ? escapeHtml(content) : renderChatAnswerMarkdown(displayed);
  box.appendChild(div);
  appendMessageTimestamp(box, createdAt);
  box.scrollTop = box.scrollHeight;
}

function appendChatElapsed(sel, elapsedSeconds) {
  var seconds = Number(elapsedSeconds);
  var box = $(sel);
  if (!box || !Number.isFinite(seconds) || seconds < 0) return;
  var div = document.createElement('div');
  div.className = 'chat-elapsed';
  div.textContent = '处理耗时：' + seconds.toFixed(2) + ' 秒';
  box.appendChild(div);
}

// ── 可信回答块：范围首部 + 正文 + 证据/来源 + 运行状态，统一由 ChatRendering 渲染 ──

// 补充财报摘要：只渲染服务端持久化的 run.supplement，全部文本用 textContent 写入。
function appendSupplementSummary(box, run) {
  var rendering = window.ChatRendering;
  if (!box || !rendering || !rendering.supplementSummaryView) return;
  var view = rendering.supplementSummaryView(run);
  if (!view || !view.headline) return;
  var section = document.createElement('section');
  section.className = 'chat-supplement-summary';
  section.setAttribute('role', 'status');
  section.setAttribute('aria-live', 'polite');
  var head = document.createElement('p');
  head.className = 'chat-supplement-summary-head';
  head.textContent = view.headline;
  section.appendChild(head);
  if (view.periods && view.periods.length) {
    var periods = document.createElement('p');
    periods.className = 'chat-supplement-summary-periods';
    periods.textContent = (view.waiting ? '待补充报告：' : '补充报告：') + view.periods.join('、');
    section.appendChild(periods);
  }
  if (view.skippedCount) {
    var skipped = document.createElement('p');
    skipped.className = 'chat-supplement-summary-skipped';
    skipped.textContent = '另有 ' + view.skippedCount + ' 份报告已存在，未重复下载';
    section.appendChild(skipped);
  }
  if (view.failures && view.failures.length) {
    var list = document.createElement('ul');
    list.className = 'chat-supplement-summary-failures';
    list.setAttribute('aria-label', '未能补充的财报');
    view.failures.forEach(function (item) {
      var li = document.createElement('li');
      var who = [item.company, item.period].filter(Boolean).join(' ');
      li.textContent = (who ? who + '：' : '') + item.reason;
      list.appendChild(li);
    });
    section.appendChild(list);
  }
  box.appendChild(section);
}

function appendAssistantRun(sel, message) {
  var box = $(sel);
  if (!box) return;
  var run = message && message.run;
  var content = message && message.content != null
    ? message.content
    : (run && run.content) || '';
  var parts = [];
  var rendering = window.ChatRendering;
  if (rendering) {
    var scopeHtml = rendering.renderScope(run && run.scope, run);
    if (scopeHtml) parts.push(scopeHtml);
    var executionHtml = rendering.renderExecutionSummary(run);
    if (executionHtml) parts.push(executionHtml);
  }
  var displayed = rendering ? rendering.normalizeAssistantMarkdown(content) : content;
  // 历史 AnswerRun 可能保存过旧版通用兜底句；兼容重开时也不再显示该句。
  displayed = String(displayed || '').replace(/没有找到可核实的公开披露，暂时无法确认这个数值。/g, '').trim();
  var inlineMarketHtml = rendering && rendering.renderInlineMarketFacts
    ? rendering.renderInlineMarketFacts(run) : '';
  var timestampText = formatChatTimestamp(message && message.created_at);
  var timestampHtml = timestampText
    ? '<time class="chat-msg-time" datetime="' + escapeHtml(message.created_at) + '">' + escapeHtml(timestampText) + '</time>'
    : '';
  if (displayed || inlineMarketHtml) {
    var answerHtml = renderChatAnswerMarkdown(displayed);
    if (inlineMarketHtml && displayed) {
      // 旧会话也使用相同布局。仅摘出模型明确标记的开篇判断，保留完整原文。
      var lead = displayed.match(/^\*\*([^\n*]+)\*\*([\s\S]*)$/);
      if (lead && lead[1].length >= 15 && /[。！？]$/.test(lead[1])) {
        answerHtml = '<p class="chat-market-judgment">' + escapeHtml(lead[1]) + '</p>'
          + inlineMarketHtml
          + (lead[2].trim() ? '<details class="chat-market-reasoning"><summary>分析依据与判断条件</summary>'
            + renderChatAnswerMarkdown(lead[2].trim()) + '</details>' : '');
        inlineMarketHtml = '';
      } else {
        answerHtml = '<div class="chat-market-analysis">' + answerHtml + '</div>';
      }
    }
    parts.push('<div class="chat-msg assistant">' + answerHtml + inlineMarketHtml + '</div>');
  }
  if (timestampHtml) parts.push(timestampHtml);
  if (rendering) {
    var researchPlanHtml = rendering.renderResearchPlan(message && message.research_run && message.research_run.plan);
    if (researchPlanHtml) parts.push(researchPlanHtml);
    var researchStepsHtml = rendering.renderResearchSteps(message && message.research_run);
    if (researchStepsHtml) parts.push(researchStepsHtml);
    var factsHtml = rendering.renderFactsAndConflicts(run);
    if (factsHtml) parts.push(factsHtml);
    var artifactsHtml = rendering.renderRunArtifacts(run);
    if (artifactsHtml) parts.push(artifactsHtml);
    var verificationHtml = rendering.renderVerification(run && run.verification_report, displayed);
    if (verificationHtml) parts.push(verificationHtml);
  }
  var statusHtml = rendering ? rendering.renderRunStatus(run) : '';
  var wrapper = document.createElement('div');
  wrapper.className = 'chat-run';
  wrapper.innerHTML = parts.join('');
  // 补充摘要紧跟证据之后、运行状态之前，重载历史与实时完成走同一条路径。
  appendSupplementSummary(wrapper, run);
  if (run && run.id) {
    researchRunOwners[run.id] = chatSessionId;
  }
  var recoveryHtml = rendering ? rendering.renderResearchRecovery(run, message && message.research_run) : '';
  if (recoveryHtml) wrapper.insertAdjacentHTML('beforeend', recoveryHtml);
  if (statusHtml) wrapper.insertAdjacentHTML('beforeend', statusHtml);
  var reuseHtml = rendering && rendering.renderRunReuseActions ? rendering.renderRunReuseActions(run) : '';
  if (reuseHtml) wrapper.insertAdjacentHTML('beforeend', reuseHtml);
  box.appendChild(wrapper);
  if (window.ChatMarketCharts && typeof window.ChatMarketCharts.mount === 'function') {
    window.ChatMarketCharts.mount(wrapper, run);
  }
  box.scrollTop = box.scrollHeight;
}

// analysis 来源引用不在 run.artifacts 中，仅当次流式回答保留展示，避免重复渲染 PDF 证据。
function appendAnalysisCitations(sel, citations) {
  var box = $(sel);
  if (!box) return;
  var analysisCitations = (citations || []).filter(function (c) {
    return c && c.source === 'analysis';
  });
  if (!analysisCitations.length) return;
  var div = document.createElement('div');
  div.className = 'citation-list';
  div.innerHTML = '<div class="citation-head">📎 AI 分析报告引用</div>'
    + renderCitationCards(analysisCitations);
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

// 「重新生成」从紧邻的用户消息重新提问；研究运行的「继续研究」由 renderResearchRecovery 提供。
function setChatSessionCopyFeedback(button, text) {
  var container = button && button.closest ? button.closest('.chat-session-id') : null;
  var status = container && container.querySelector('[data-chat-copy-status]');
  if (!status) return;
  status.textContent = text;
  window.setTimeout(function () {
    if (status.textContent === text) status.textContent = '';
  }, 1800);
}

function copyChatSessionId(button) {
  var sessionId = button && button.dataset ? String(button.dataset.chatSessionId || '') : '';
  if (!sessionId) return;
  function fallbackCopy() {
    var input = document.createElement('textarea');
    input.value = sessionId;
    input.setAttribute('readonly', '');
    input.style.position = 'fixed';
    input.style.opacity = '0';
    document.body.appendChild(input);
    input.select();
    var copied = false;
    try { copied = document.execCommand('copy'); } catch (_) { /* clipboard fallback is unavailable */ }
    document.body.removeChild(input);
    setChatSessionCopyFeedback(button, copied ? '已复制会话 ID' : '复制失败，请手动选择 ID');
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(sessionId).then(function () {
      setChatSessionCopyFeedback(button, '已复制会话 ID');
    }, fallbackCopy);
  } else {
    fallbackCopy();
  }
}

function bindChatSessionIdentity() {
  var identity = $('#chat-session-identity');
  if (!identity || identity.dataset.copyBound) return;
  identity.dataset.copyBound = '1';
  identity.addEventListener('click', function (event) {
    var button = event.target && event.target.closest
      ? event.target.closest('[data-chat-action="copy-session-id"]') : null;
    if (button) copyChatSessionId(button);
  });
}

function bindChatRunActions() {
  var box = $('#chat-history');
  if (!box || box.dataset.runActionsBound) return;
  box.dataset.runActionsBound = '1';
  box.addEventListener('click', function (e) {
    var resume = e.target && e.target.closest ? e.target.closest('[data-chat-action="resume-research"]') : null;
    if (resume) {
      resumeResearch(resume.dataset.researchRunId, resume);
      return;
    }
    var editReask = e.target && e.target.closest ? e.target.closest('[data-chat-action="edit-reask"]') : null;
    if (editReask) {
      editAndReask(editReask);
      return;
    }
    var branch = e.target && e.target.closest ? e.target.closest('[data-chat-action="branch-followup"]') : null;
    if (branch) {
      branchFollowup(branch);
      return;
    }
    var regen = e.target && e.target.closest ? e.target.closest('.chat-run-regenerate') : null;
    if (!regen) return;
    var runBlock = regen.closest ? regen.closest('.chat-run') : null;
    var userText = chatRunQuestion(runBlock);
    if (userText) submitQuestion(userText, chatStreamKey());
  });
}

async function resumeResearch(runId, button) {
  if (!runId || !chatSessionId || !button) return;
  var originalLabel = button.textContent;
  var finished = false;
  button.disabled = true;
  button.textContent = '正在继续研究…';
  try {
    var response = await fetch('/api/chat/research/' + encodeURIComponent(runId) + '/resume', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: chatSessionId }),
    });
    await consumeSupplementStream(response, {
      research_plan: function () { button.textContent = '正在继续研究…'; },
      research_running: function () { button.textContent = '正在继续研究…'; },
      research_step_started: function (data) { button.textContent = '正在查询：' + (data.label || '研究资料'); },
      research_step_completed: function (data) { button.textContent = '已完成：' + (data.label || '研究步骤'); },
      research_step_failed: function (data) { button.textContent = '这一步暂未完成：' + (data.label || '研究资料'); },
      research_blocked: function (data) { button.textContent = data.reason || '暂时无法继续研究'; },
      done: function (data) { finished = true; appendAssistantRun('#chat-history', {
        content: data.answer, run: data.run, created_at: new Date().toISOString(),
      }); }
    });
    if (finished) {
      // 本次恢复的结果已由新追加的回答（及其自身的恢复入口）表达；旧按钮可能已经
      // 指向一个不可恢复的运行，保留它就会变成点击必然失败的死按钮。
      if (button.parentNode) button.parentNode.removeChild(button);
    } else {
      button.textContent = originalLabel;
      button.disabled = false;
    }
  } catch (_) {
    button.textContent = '暂时无法继续研究，请重试';
    button.disabled = false;
  }
}

function chatRunQuestion(runBlock) {
  var prev = runBlock ? runBlock.previousElementSibling : null;
  while (prev) {
    if (prev.classList
        && prev.classList.contains('chat-msg')
        && prev.classList.contains('user')) {
      if (prev.dataset && typeof prev.dataset.question === 'string') return prev.dataset.question;
      if (typeof prev.cloneNode === 'function') {
        var copy = prev.cloneNode(true);
        var timestamps = copy.querySelectorAll ? copy.querySelectorAll('.chat-msg-time') : [];
        Array.prototype.forEach.call(timestamps, function (time) {
          if (time && typeof time.remove === 'function') time.remove();
        });
        return copy.textContent || '';
      }
      return prev.textContent || '';
    }
    prev = prev.previousElementSibling;
  }
  return '';
}

// 「编辑重问」：只把该轮原始问题回填输入框供编辑；发送仍走既有 /api/chat/stream，
// 在同一会话新增一个 run——不改写也不删除历史轮次。
function editAndReask(button) {
  var runBlock = button.closest ? button.closest('.chat-run') : null;
  var question = chatRunQuestion(runBlock).trim();
  var input = $('#chat-input');
  if (!question || !input) return;
  input.value = question;
  input.focus();
  appendChatNotice('<div role="status">已填入原问题，可修改后发送。</div>');
}

// 「分支追问」：用既有 POST /api/chat/sessions 新建（或复用空）会话并预填原问题，
// 不复制证据、不新建特权端点，scope/所有权校验与普通提问完全一致。
async function branchFollowup(button) {
  var runBlock = button.closest ? button.closest('.chat-run') : null;
  var question = chatRunQuestion(runBlock).trim();
  var input = $('#chat-input');
  if (!question || !input) return;
  button.disabled = true;
  try {
    var response = await fetch('/api/chat/sessions', { method: 'POST' });
    if (!response.ok) throw new Error('HTTP ' + response.status);
    var created = await response.json();
    if (!created || !created.session_id) throw new Error('missing session id');
    await openChatSession(created.session_id);
    await loadChatSessions();
    input.value = question;
    input.focus();
    appendChatNotice('<div role="status">已在新会话填入原问题，可修改后发送。</div>');
  } catch (_) {
    appendChatNotice('<div role="status">暂时无法开启新会话，请重试。</div>');
  } finally {
    button.disabled = false;
  }
}

// ── 引用卡片：智能问答页 / 分析页 / 历史页复用 ──

function citationSourceLabel(source) {
  if (source === 'analysis') return 'AI 分析报告';
  if (source === 'pdf') return 'PDF 原文';
  return source || '来源';
}

// 启发式缩写摘要：优先提取含财务关键信号的句子（数字/增长/利润/现金流等），
// 总长控制在 80 字内，让折叠预览能看出具体内容而非机械截断。
function summarizeSnippet(text) {
  var s = String(text || '').trim();
  if (!s) return '';
  var sentences = s.match(/[^。；!?！？\n]+[。；!?！？]?/g) || [];
  var signals = /(增长|下降|下滑|同比|环比|亿元|万元|净利|营收|利润|毛利|负债|现金流|周转|占比|％|%|突破|新高|盈利|亏损|分红|回购|研发)/;
  // 优先取含财务关键信号的句子；无信号句时退回开头两句
  var signalSentences = sentences.filter(function (sen) { return signals.test(sen); });
  var picked = (signalSentences.length ? signalSentences : sentences.slice(0, 2))
    .map(function (sen) { return sen.trim(); })
    .filter(Boolean);
  var summary = picked.join('').slice(0, 80).trim();
  if (!summary) summary = s.slice(0, 60).trim();
  return summary.length < s.length ? summary + '…' : summary;
}

function renderCitationCards(citations) {
  var items = citations || [];
  if (!items.length) return '';
  return items.map(function (c, idx) {
    var meta = '';
    if (c.section) meta += '<span class="citation-meta">' + escapeHtml(c.section) + '</span>';
    if (c.page !== undefined && c.page !== null && c.page !== '') {
      meta += '<span class="citation-meta">第 ' + escapeHtml(String(c.page)) + ' 页</span>';
    }
    var snippet = c.snippet ? String(c.snippet) : '';
    // 默认折叠：展示来源/章节/页码 + 语义缩写摘要，点击展开全文
    var preview = summarizeSnippet(snippet);
    var srcClass = c.source === 'analysis' ? 'src-analysis' : 'src-pdf';
    return '<details class="citation-card">'
      + '<summary class="citation-summary">'
      + '<span class="citation-index">[' + (idx + 1) + ']</span>'
      + '<span class="citation-source ' + srcClass + '">' + escapeHtml(citationSourceLabel(c.source)) + '</span>'
      + meta
      + '<span class="citation-preview">' + escapeHtml(preview) + '</span>'
      + '</summary>'
      + '<div class="citation-snippet">' + escapeHtml(snippet) + '</div>'
      + '</details>';
  }).join('');
}

function appendCitations(sel, citations) {
  var box = $(sel);
  if (!box || !citations || !citations.length) return;
  var div = document.createElement('div');
  div.className = 'citation-list';
  div.innerHTML = '<div class="citation-head">📎 引用来源</div>' + renderCitationCards(citations);
  box.appendChild(div);
  box.scrollTop = box.scrollHeight;
}

// ═══════════════════════════════════════════════════════════════
// 启动
// ═══════════════════════════════════════════════════════════════

// 路由器必须立即初始化，不能等 loadHealth 异步返回
restoreAnalysisTasks();
initRouter();
// 后台异步检查 AI 健康状态
loadHealth();
