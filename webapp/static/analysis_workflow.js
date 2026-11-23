(function (root, factory) {
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.AnalysisWorkflow = api;
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  var DEFAULT_STORAGE_KEY = 'gp-agent.active-analysis-tasks.v1';

  function reportKey(code, period) {
    return String(code || '') + ':' + String(period || '');
  }

  function validTask(task) {
    return task && task.taskId && task.code && task.period;
  }

  function normalizeTask(task) {
    return {
      taskId: String(task.taskId),
      code: String(task.code),
      period: String(task.period),
      analysisId: String(task.analysisId || ''),
      stage: String(task.stage || 'pending'),
      lastEventId: Math.max(0, Number(task.lastEventId) || 0),
      updatedAt: String(task.updatedAt || ''),
    };
  }

  function parseSavedTasks(raw) {
    var parsed = JSON.parse(raw || '{}');
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {};
    var normalized = {};
    Object.keys(parsed).forEach(function (savedKey) {
      var task = parsed[savedKey];
      if (!validTask(task) || Array.isArray(task)) return;
      var item = normalizeTask(task);
      normalized[reportKey(item.code, item.period)] = item;
    });
    return normalized;
  }

  function createAnalysisTaskRegistry(storage, storageKey) {
    var key = storageKey || DEFAULT_STORAGE_KEY;
    var tasks = {};
    var needsRepair = false;

    try {
      var raw = storage.getItem(key) || '{}';
      var saved = JSON.parse(raw);
      tasks = parseSavedTasks(raw);
      needsRepair = !saved || typeof saved !== 'object' || Array.isArray(saved)
        || Object.keys(tasks).length !== Object.keys(saved).length
        || Object.keys(saved).some(function (savedKey) {
          var item = saved[savedKey];
          return !validTask(item) || savedKey !== reportKey(item.code, item.period);
        });
    } catch (_) {
      tasks = {};
      needsRepair = true;
    }

    function persist() {
      try {
        var keys = Object.keys(tasks);
        if (!keys.length) {
          storage.removeItem(key);
          return;
        }
        storage.setItem(key, JSON.stringify(tasks));
      } catch (_) {
        // 浏览器禁用本地存储时仍保留当前页面内的共享状态。
      }
    }

    if (needsRepair) persist();

    return {
      get: function (code, period) {
        return tasks[reportKey(code, period)] || null;
      },
      track: function (task) {
        if (!validTask(task)) throw new Error('分析任务缺少 taskId、code 或 period');
        var normalized = normalizeTask(task);
        tasks[reportKey(normalized.code, normalized.period)] = normalized;
        persist();
        return normalized;
      },
      remove: function (code, period) {
        delete tasks[reportKey(code, period)];
        persist();
      },
      active: function () {
        return Object.keys(tasks).map(function (taskKey) { return tasks[taskKey]; });
      },
      applyStorageEvent: function (event) {
        if (!event || event.key !== key) return false;
        try {
          tasks = parseSavedTasks(event.newValue || '{}');
        } catch (_) {
          return false;
        }
        return true;
      },
    };
  }

  function upsertById(items, incoming, idField) {
    var id = incoming && incoming[idField];
    if (!id) return (items || []).slice();
    var replaced = false;
    var output = (items || []).map(function (item) {
      if (String(item[idField]) !== String(id)) return item;
      replaced = true;
      return incoming;
    });
    if (!replaced) output.push(incoming);
    return output;
  }

  function mergeSnapshot(state, snapshot) {
    var current = state || {};
    var wrapper = snapshot || {};
    var result = wrapper.result && typeof wrapper.result === 'object'
      ? wrapper.result : wrapper;
    var merged = Object.assign({}, current);
    Object.keys(result || {}).forEach(function (key) {
      if (key === 'activeTab' || key === 'lastEventId') return;
      merged[key] = result[key];
    });
    if (!merged.stage && wrapper.status) merged.stage = wrapper.status;
    merged.activeTab = current.activeTab || 'quick';
    merged.lastEventId = Math.max(0, Number(current.lastEventId) || 0);
    return merged;
  }

  function applyAnalysisEvent(state, event) {
    var current = state || {};
    var eventId = Math.max(0, Number(event && event.id) || 0);
    if (!event || eventId <= (Number(current.lastEventId) || 0)) return current;
    var payload = event.payload || {};
    var next = Object.assign({}, current, { lastEventId: eventId });
    var type = event.type;

    if (type === 'quick.ready' && payload.quick) {
      next.quick = payload.quick;
      if (payload.evidence_catalog) next.evidence_catalog = payload.evidence_catalog;
      if (Array.isArray(payload.errors)) next.errors = payload.errors;
      if (!next.activeTab) next.activeTab = 'quick';
    } else if (type === 'quick.corrected' && payload.correction) {
      var quick = Object.assign({}, next.quick || {});
      quick.corrections = (quick.corrections || []).concat([payload.correction]);
      next.quick = quick;
    } else if ((type === 'section.ready' || type === 'section.updated') && payload.section) {
      next.sections = upsertById(next.sections, payload.section, 'section_id');
      if (payload.evidence_catalog) next.evidence_catalog = payload.evidence_catalog;
      next.hasNewFindings = next.activeTab !== payload.section.section_id;
    } else if (type === 'visualizations.ready' && payload.visualizations) {
      next.visualizations = payload.visualizations;
      if (payload.evidence_catalog) next.evidence_catalog = payload.evidence_catalog;
      if (payload.evidence_summary) next.evidence_summary = payload.evidence_summary;
    } else if (type === 'evidence.updated' && payload.evidence_catalog) {
      next.evidence_catalog = payload.evidence_catalog;
      if (payload.evidence_summary) next.evidence_summary = payload.evidence_summary;
    } else if (type === 'job.stage_changed' && payload.stage) {
      next.stage = payload.stage;
      if (Array.isArray(payload.errors)) next.errors = payload.errors;
    } else if (type === 'extraction.page_started' || type === 'extraction.page_completed') {
      var pages = Object.assign({}, next.extractionPages || {});
      pages[String(payload.page)] = Object.assign({}, payload, {
        status: type === 'extraction.page_started' ? 'running' : (payload.status || 'completed'),
      });
      next.extractionPages = pages;
    } else if (type === 'theme.started' && payload.candidate_id) {
      next.currentTheme = payload.candidate_id;
    } else if (type === 'theme.filtered' && payload.candidate_id) {
      next.filteredTopics = upsertById(
        next.filteredTopics,
        { candidate_id: payload.candidate_id, reason: payload.reason || '' },
        'candidate_id'
      );
    } else if (type === 'job.completed' || type === 'job.partial'
      || type === 'job.failed' || type === 'job.cancelled') {
      var activeTab = next.activeTab;
      var cursor = next.lastEventId;
      next = mergeSnapshot(next, payload.analysis || {});
      next.activeTab = activeTab || 'quick';
      next.lastEventId = cursor;
      next.stage = type.slice(4);
      if (payload.error) next.error = payload.error;
    }
    return next;
  }

  function goToReportChat(state, report, startNewSession, navigate) {
    state.chatFocusReport = {
      code: report.code,
      period: report.period,
      company: report.company || '',
    };
    startNewSession();
    navigate('#/chat');
  }

  function goToHistoryReport(state, report, navigate) {
    state.pendingHistoryReport = {
      code: String(report.code),
      period: String(report.period),
    };
    navigate('#/history');
  }

  async function openPendingHistoryReport(state, selectHistoryItem) {
    var target = state.pendingHistoryReport;
    if (!target || !target.code || !target.period) return false;
    state.pendingHistoryReport = null;
    state.historyCollapsed = state.historyCollapsed || {};
    state.historyCollapsed[target.code] = false;
    await selectHistoryItem(target.code, target.period);
    return true;
  }

  function downloadedPdfPreviewUrl(selected, code, period, version) {
    if (!downloadCompletionEffect(selected, code, period).sameReport) return null;
    var url = '/api/reports/' + encodeURIComponent(code) + '/'
      + encodeURIComponent(period) + '.pdf';
    return version === undefined ? url : url + '?v=' + encodeURIComponent(version);
  }

  function downloadCompletionEffect(selected, code, period) {
    var sameCompany = !!selected && String(selected.code) === String(code);
    return {
      sameCompany: sameCompany,
      sameReport: sameCompany && String(selected.period) === String(period),
    };
  }

  function pdfDownloadFallbackUrl(selected, code, period, status, version) {
    if (Number(status) !== 404 && Number(status) !== 405) return null;
    return downloadedPdfPreviewUrl(selected, code, period, version);
  }

  var ANALYSIS_EVENT_TYPES = [
    'job.stage_changed', 'extraction.page_started', 'extraction.page_completed',
    'quick.ready', 'quick.corrected', 'theme.started', 'theme.filtered',
    'section.ready', 'section.updated', 'evidence.updated', 'visualizations.ready', 'job.completed', 'job.partial',
    'job.failed', 'job.cancelled'
  ];

  function isTerminalStatus(status) {
    return ['done', 'completed', 'partial', 'failed', 'cancelled'].indexOf(status) >= 0;
  }

  function createAnalysisStreamController(options) {
    var opts = options || {};
    var EventSourceClass = opts.EventSourceClass;
    var setTimeoutFn = opts.setTimeoutFn || setTimeout;
    var clearTimeoutFn = opts.clearTimeoutFn || clearTimeout;
    var sources = {};
    var timers = {};
    var backoffs = {};
    var active = {};

    function close(taskId) {
      if (sources[taskId]) sources[taskId].close();
      if (timers[taskId]) clearTimeoutFn(timers[taskId]);
      delete sources[taskId];
      delete timers[taskId];
      delete backoffs[taskId];
      delete active[taskId];
    }

    function poll(task, connection) {
      if (active[task.taskId] !== connection) return;
      delete timers[task.taskId];
      Promise.resolve().then(function () {
        if (active[task.taskId] !== connection) return;
        return opts.fetchSnapshot(task);
      }).then(function (snapshot) {
        if (active[task.taskId] !== connection) return;
        if (opts.onSnapshot) opts.onSnapshot(task, snapshot);
        if (active[task.taskId] !== connection) return;
        if (isTerminalStatus(snapshot && snapshot.status)) {
          close(task.taskId);
          return;
        }
        schedulePoll(task, connection);
      }).catch(function () {
        if (active[task.taskId] === connection) schedulePoll(task, connection);
      });
    }

    function schedulePoll(task, connection) {
      if (active[task.taskId] !== connection) return;
      var delay = backoffs[task.taskId] || 1000;
      backoffs[task.taskId] = Math.min(delay * 2, 10000);
      timers[task.taskId] = setTimeoutFn(function () { poll(task, connection); }, delay);
    }

    function connect(task) {
      if (!task || !task.taskId || active[task.taskId]) return;
      var connection = {};
      active[task.taskId] = connection;
      if (!EventSourceClass) {
        schedulePoll(task, connection);
        return;
      }
      var separator = String(task.eventUrl || '').indexOf('?') >= 0 ? '&' : '?';
      var source = new EventSourceClass(
        String(task.eventUrl || '') + separator + 'after=' + (Number(task.lastEventId) || 0)
      );
      sources[task.taskId] = source;
      ANALYSIS_EVENT_TYPES.forEach(function (type) {
        source.addEventListener(type, function (message) {
          if (active[task.taskId] !== connection) return;
          var payload = {};
          try { payload = JSON.parse(message.data || '{}'); } catch (_) { return; }
          var event = { id: Number(message.lastEventId) || 0, type: type, payload: payload };
          task.lastEventId = Math.max(task.lastEventId || 0, event.id);
          if (opts.onEvent) opts.onEvent(task, event);
          if (type.indexOf('job.') === 0 && isTerminalStatus(type.slice(4))) close(task.taskId);
        });
      });
      source.onopen = function () {
        if (active[task.taskId] === connection) backoffs[task.taskId] = 1000;
      };
      source.onerror = function () {
        if (sources[task.taskId] !== source) return;
        if (sources[task.taskId]) sources[task.taskId].close();
        delete sources[task.taskId];
        schedulePoll(task, connection);
      };
      return source;
    }

    return { connect: connect, close: close, closeAll: function () {
      Object.keys(active).forEach(close);
    } };
  }

  function escapeMarkup(value) {
    return String(value == null ? '' : value).replace(/&/g, '&amp;')
      .replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function emphasizedText(value, spans) {
    var source = String(value || '');
    var selected = (spans || []).map(String).filter(Boolean).slice(0, 2);
    var ranges = [];
    selected.forEach(function (span) {
      var start = source.indexOf(span);
      if (start >= 0 && !ranges.some(function (range) {
        return start < range.end && start + span.length > range.start;
      })) ranges.push({ start: start, end: start + span.length });
    });
    ranges.sort(function (a, b) { return a.start - b.start; });
    var cursor = 0;
    return ranges.map(function (range) {
      var html = escapeMarkup(source.slice(cursor, range.start))
        + '<mark>' + escapeMarkup(source.slice(range.start, range.end)) + '</mark>';
      cursor = range.end;
      return html;
    }).join('') + escapeMarkup(source.slice(cursor));
  }

  function evidenceKind(evidence) {
    var type = String((evidence || {}).source_type || '');
    if (['pdf_text', 'ocr', 'ocr_text', 'ocr_table', 'chart'].indexOf(type) >= 0) {
      return 'pdf';
    }
    if (type === 'structured') return 'structured';
    return 'other';
  }

  function uniqueEvidenceIds(items) {
    var seen = {};
    return (items || []).reduce(function (ids, item) {
      (item && item.evidence_ids || []).forEach(function (id) {
        id = String(id);
        if (!seen[id]) {
          seen[id] = true;
          ids.push(id);
        }
      });
      return ids;
    }, []);
  }

  function evidencePdfPreviewUrl(selected, page, jumpVersion) {
    var number = Number(page);
    if (!selected || !selected.code || !selected.period
      || !Number.isInteger(number) || number < 1) return null;
    var url = '/api/reports/' + encodeURIComponent(selected.code) + '/'
      + encodeURIComponent(selected.period) + '.pdf';
    if (jumpVersion !== undefined) url += '?jump=' + encodeURIComponent(jumpVersion);
    return url + '#page=' + number;
  }

  function findingTone(item) {
    // 只有明确的风险/观察/重点判定才挂标签；无判定时按一般结论呈现，不显示兜底标签。
    if (item && (item.risk_state === 'verified_risk' || item.style === 'verified_risk')) {
      return { key: 'risk', label: '风险' };
    }
    if (item && item.style === 'observation') return { key: 'observation', label: '观察' };
    if (item && (item.risk_state === 'neutral' || item.style === 'highlight')) {
      return { key: 'highlight', label: '重点' };
    }
    return null;
  }

  function evidenceAnchor(options) {
    var anchor = options && options.evidenceAnchor;
    return typeof anchor === 'string' && /^[A-Za-z][A-Za-z0-9_-]*$/.test(anchor)
      ? anchor : 'analysis-evidence';
  }

  function evidenceItemAnchor(anchor, id) {
    var encoded = String(id).split('').map(function (character) {
      return character.charCodeAt(0).toString(16);
    }).join('-');
    return anchor + '-' + encoded;
  }

  function renderEvidenceCitationLinks(ids, catalog) {
    return Array.from(new Set((ids || []).map(function (id) {
      var record = (catalog || {})[id] || {};
      var locator = record.source_locator || {};
      var page = Number(locator.page);
      if (record.source_type === 'pdf_text' && Number.isInteger(page) && page > 0) {
        return '<button type="button" class="analysis-evidence-page" data-evidence-page="'
          + page + '">PDF 第 ' + page + ' 页</button>';
      }
      if (record.source_type === 'ocr_table' && Array.isArray(record.origin_evidence_ids)
          && record.origin_evidence_ids.length >= 3 && Number.isInteger(page) && page > 0) {
        var fragments = record.origin_evidence_ids.slice(0, 6).map(function (originId) {
          return String(((catalog || {})[originId] || {}).excerpt || '').trim();
        }).filter(Boolean).join(' · ');
        return '<button type="button" class="analysis-evidence-page" data-evidence-page="'
          + page + '"' + (fragments ? ' title="' + escapeMarkup(fragments) + '"' : '')
          + '>OCR 第 ' + page + ' 页</button>';
      }
      if (record.source_type === 'structured') {
        var names = { tushare: 'Tushare', akshare: 'AKShare' };
        var provider = Object.prototype.hasOwnProperty.call(names, locator.provider)
          ? names[locator.provider] : '结构化数据';
        var basis = '期间待核';
        if (record.period_basis === 'single_quarter') {
          basis = '单季度';
        } else if (record.period_basis === 'reported_period') {
          basis = '报告期';
        } else if (record.period_basis === 'cumulative') {
          basis = '累计期间';
        } else if (record.period_basis === 'instant') {
          basis = '时点数据';
        }
        var support = (Array.isArray(record.pdf_support_ids) ? record.pdf_support_ids : []).slice(0, 3).map(function (supportId) {
          var source = (catalog || {})[supportId] || {};
          var supportPage = Number((source.source_locator || {}).page);
          return source.source_type === 'pdf_text' && Number.isInteger(supportPage) && supportPage > 0
            ? '<button type="button" class="analysis-evidence-page" data-evidence-page="' + supportPage
              + '">PDF 第 ' + supportPage + ' 页（对照）</button>' : '';
        }).join('');
        return '<span class="analysis-evidence-source">' + escapeMarkup(provider + ' · ' + basis) + '</span>' + support;
      }
      var url = record.url || locator.url || '';
      if ((record.source_type === 'web' || record.source_type === 'web_search')
        && /^https?:\/\//i.test(String(url))) {
        return '<a class="analysis-evidence-link" href="' + escapeMarkup(url)
          + '" target="_blank" rel="noopener noreferrer">网页证据</a>';
      }
      return '';
    }).filter(Boolean))).join('');
  }

  function readableSupplement(value) {
    var text = String(value == null ? '' : value).trim();
    return !!text && !/^(?:high|medium|low|positive|negative|neutral)$/i.test(text)
      && !/^[{[]/.test(text);
  }

  function carriesToneLabel(finding) {
    var state = finding.risk_state || finding.style;
    return state === 'verified_risk' || state === 'observation';
  }

  function isCompactFinding(finding, claim) {
    if (finding.title) return false;
    if (String(claim).length > 160) return false;
    if (readableSupplement(finding.significance)) return false;
    return !carriesToneLabel(finding);
  }

  function renderReportFinding(item, index, catalog) {
    var finding = item || {};
    var claim = finding.claim || finding.text || finding.summary || '';
    if (!claim) return '';
    var citations = renderEvidenceCitationLinks(finding.evidence_ids, catalog);
    var keyData = readableSupplement(finding.key_data) ? finding.key_data : '';
    var significance = readableSupplement(finding.significance) ? finding.significance : '';
    var reason = finding.claim_verification_reason === 'insufficient_inputs'
      ? ' <span class="hint">计算依据不完整，待核对</span>' : '';
    if (isCompactFinding(finding, claim)) {
      // 紧凑段落只保留结论本身：key_data 无法可靠判定是重述还是新数据，
      // 任何自动去重都可能误删（“营业成本100亿元” vs “营业收入100亿元”）。
      return '<p class="analysis-compact-finding">' + emphasizedText(claim, finding.highlight_spans)
        + reason + (citations ? ' <span class="analysis-inline-citations">' + citations + '</span>' : '') + '</p>';
    }
    var tone = findingTone(finding);
    return '<article class="analysis-report-finding'
      + (tone ? ' analysis-tone-' + tone.key : '') + '">'
      + (tone ? '<span class="analysis-finding-label">' + tone.label + '</span>' : '')
      + (finding.title ? '<h3>' + escapeMarkup(finding.title) + '</h3>' : '')
      + '<p>' + emphasizedText(claim, finding.highlight_spans) + reason + '</p>'
      + (keyData ? '<p class="analysis-key-data">' + escapeMarkup(keyData) + '</p>' : '')
      + (significance ? '<p class="analysis-significance">' + escapeMarkup(significance) + '</p>' : '')
      + (citations ? '<span class="analysis-inline-citations">' + citations + '</span>' : '')
      + '</article>';
  }

  function renderSummary(items) {
    var total = (items || []).length;
    var cards = (items || []).slice(0, 3).map(function (item) {
      var finding = item || {};
      var claim = finding.claim || finding.text || finding.summary || '';
      if (!claim) return '';
      var tone = findingTone(finding);
      return '<article class="summary-item'
        + (tone ? ' summary-tone-' + tone.key : '') + '">'
        + (tone ? '<span class="analysis-finding-label">' + tone.label + '</span>' : '')
        + '<p>' + escapeMarkup(claim) + '</p>'
        + (finding.key_data ? '<strong>' + escapeMarkup(finding.key_data) + '</strong>' : '')
        + '</article>';
    }).filter(Boolean).join('');
    return cards ? '<section class="analysis-report-summary"><h3>本期要点（' + total + '）</h3>'
      + cards + '</section>' : '';
  }

  function renderEvidenceSection(items, catalog, options) {
    var evidence = catalog || {};
    var anchor = evidenceAnchor(options);
    var allowPdfLinks = !options || options.pdfEvidenceLinks !== false;
    var entries = uniqueEvidenceIds(items).map(function (id, index) {
      var record = evidence[id];
      if (!record) return '';
      var locator = record.source_locator || {};
      var kind = evidenceKind(record);
      var page = Number(locator.page);
      var hasPage = kind === 'pdf' && Number.isInteger(page) && page > 0;
      var label = record.label || record.fact_name || id;
      var excerpt = record.excerpt || [record.value, record.unit].filter(Boolean).join(' ');
      var meta = [record.period, excerpt].filter(Boolean).join(' · ');
      var sourceLabel = kind === 'structured' ? '结构化数据'
        : (hasPage ? 'PDF · 第 ' + page + ' 页' : (record.source_type || '来源记录'));
      return '<li id="' + escapeMarkup(evidenceItemAnchor(anchor, id))
        + '" class="analysis-evidence-item" tabindex="-1"><span class="analysis-evidence-index">'
        + (index + 1) + '</span><strong>' + escapeMarkup(label) + '</strong>'
        + (hasPage && allowPdfLinks ? '<button type="button" class="analysis-evidence-page" data-evidence-page="'
          + page + '">PDF · 第 ' + page + ' 页</button>'
          : '<span class="analysis-evidence-source">'
            + escapeMarkup(sourceLabel) + '</span>')
        + (meta ? '<span class="analysis-evidence-excerpt">' + escapeMarkup(meta) + '</span>' : '')
        + '</li>';
    }).filter(Boolean).join('');
    return entries ? '<details class="analysis-evidence-section"><summary>证据与出处（'
      + (entries.match(/<li /g) || []).length + '）</summary><ol>' + entries + '</ol></details>' : '';
  }

  function missingValue(value) {
    return /^(?:|[-—/]|未披露|未提供|暂无数据|无数据|不适用|n\/?a)$/i.test(String(value == null ? '' : value).trim());
  }

  function cleanTableRows(rows) {
    return (rows || []).filter(function (row) {
      var cells = Array.isArray(row) ? row : Object.values(row || {});
      return cells.slice(1).some(function (cell) { return !missingValue(cell); });
    });
  }

  var ANALYSIS_SCORE_FIELDS = [
    'evidence_sufficiency', 'source_reliability', 'materiality', 'clarity',
    'interest_relevance'
  ];

  function analysisSectionScore(section) {
    var score = section && section.score;
    if (!score || typeof score !== 'object') return null;
    var total = 0;
    for (var index = 0; index < ANALYSIS_SCORE_FIELDS.length; index += 1) {
      var value = score[ANALYSIS_SCORE_FIELDS[index]];
      if (typeof value !== 'number' || !Number.isFinite(value)) return null;
      total += value;
    }
    return Number.isFinite(total) ? total : null;
  }

  function analysisTabLabel(section) {
    var item = section || {};
    var tabLabel = typeof item.tab_label === 'string' ? item.tab_label : '';
    if (/^[A-Za-z0-9\u4e00-\u9fff]{1,6}$/.test(tabLabel)) return tabLabel;

    var title = String(item.title || '').trim();
    var keywordLabels = [
      ['现金流', ['现金流', '经营现金', '净现金']],
      ['资产负债', ['资产负债', '偿债', '负债率', '资产质量']],
      ['盈利结构', ['盈利', '利润', '毛利', '收益质量']],
      ['成本费用', ['成本', '费用', '费率']],
      ['股东回报', ['股东回报', '分红', '回购', '每股收益']],
      ['股权治理', ['股权', '治理', '董事', '控制人']],
      ['风险事项', ['风险', '不确定', '减值', '诉讼']],
      ['研发投入', ['研发', '技术', '专利']],
      ['运营效率', ['运营', '周转', '产能', '订单']],
    ];
    for (var index = 0; index < keywordLabels.length; index += 1) {
      if (keywordLabels[index][1].some(function (keyword) {
        return title.indexOf(keyword) >= 0;
      })) return keywordLabels[index][0];
    }
    var firstClause = title.split(/[，。；：、！？,.!?:;\n]/)[0].trim() || '主题';
    return firstClause.slice(0, 6) + '…';
  }

  function analysisSectionImportance(sections) {
    var items = Array.isArray(sections) ? sections : [];
    var scores = items.map(analysisSectionScore).filter(function (score) { return score !== null; });
    var maximum = scores.length ? Math.max.apply(Math, scores) : null;
    return items.reduce(function (importance, section) {
      var score = analysisSectionScore(section);
      var level = 'normal';
      if (score !== null && maximum !== null) {
        if (score >= maximum - 3) level = 'high';
        else if (score >= maximum - 8) level = 'medium';
      }
      importance[String((section || {}).section_id || '')] = level;
      return importance;
    }, {});
  }

  function orderAnalysisSections(sections) {
    var items = Array.isArray(sections) ? sections : [];
    return items.map(function (section, index) {
      return {
        section: section,
        index: index,
        score: analysisSectionScore(section),
        findings: Array.isArray(section && section.findings) ? section.findings.length : 0,
        sectionId: String((section || {}).section_id || ''),
      };
    }).sort(function (left, right) {
      if (left.score !== right.score) {
        if (left.score === null) return 1;
        if (right.score === null) return -1;
        return right.score - left.score;
      }
      if (left.findings !== right.findings) return right.findings - left.findings;
      if (left.sectionId < right.sectionId) return -1;
      if (left.sectionId > right.sectionId) return 1;
      return left.index - right.index;
    }).map(function (item) { return item.section; });
  }

  function renderProgressiveAnalysis(state, options) {
    var current = state || {};
    var catalog = current.evidence_catalog || {};
    var quick = current.quick || {};
    var conclusions = (quick.conclusions || []).filter(Boolean);
    var observations = (current.observations || []).filter(function (item) {
      return item && item.title && item.summary;
    }).map(function (item) {
      return Object.assign({}, item, { style: item.style || 'observation' });
    });
    var sections = orderAnalysisSections((current.sections || []).filter(function (section) {
      return Array.isArray(section.findings) && section.findings.length > 0;
    }));
    var active = current.activeTab || 'quick';
    if (active !== 'quick' && !sections.some(function (section) {
      return String(section.section_id) === String(active);
    })) active = 'quick';
    var importance = analysisSectionImportance(sections);
    var anchor = evidenceAnchor(options);
    var quickItems = conclusions.length ? conclusions : observations;
    var completedWithoutQuick = current.stage === 'completed' || current.stage === 'partial';
    var visualizer = typeof globalThis !== 'undefined' ? globalThis.AnalysisVisualizations : null;
    var shouldRenderVisualizations = visualizer && typeof visualizer.renderSlots === 'function'
      && (current.visualizations || completedWithoutQuick);
    var tabs = sections.map(function (section, index) {
      var selected = String(active) === String(section.section_id);
      var level = importance[String(section.section_id || '')] || 'normal';
      var importanceLabel = level === 'high' ? '高' : (level === 'medium' ? '中' : '一般');
      var importanceShortLabel = level === 'high' ? '高' : (level === 'medium' ? '中' : '常');
      var title = String(section.title || '主题');
      return '<button type="button" class="analysis-result-tab' + (selected ? ' active' : '')
        + '" data-analysis-tab="' + escapeMarkup(section.section_id) + '" data-importance="' + level
        + '" role="tab" aria-selected="' + (selected ? 'true' : 'false') + '" title="'
        + escapeMarkup(title) + '" aria-label="' + escapeMarkup(title) + '，重要程度：'
        + importanceLabel + '，发现 ' + section.findings.length + ' 条">0' + (index + 2) + ' '
        + escapeMarkup(analysisTabLabel(section)) + '（' + section.findings.length + '）'
        + '<span class="analysis-tab-importance">' + importanceShortLabel + '</span></button>';
    }).join('');
    var correctionHtml = (quick.corrections || []).map(function (item) {
      return '<div class="analysis-correction"><strong>快速结论已校正</strong><p>'
        + escapeMarkup(item.before) + ' → ' + escapeMarkup(item.after) + '</p></div>';
    }).join('');
    var observationIntro = !conclusions.length && observations.length
      ? '<h3 class="analysis-observation-title">参考观察</h3>'
        + '<p class="hint">以下候选观察证据不足，未达到详细分析标准，仅供参考。</p>'
      : '';
    var body = '';
    if (active === 'quick') {
      if (quickItems.length) {
        body = observationIntro + '<section class="analysis-report-body">'
          + quickItems.map(function (item, index) {
            return renderReportFinding(item, index, catalog);
          }).join('') + '</section>' + correctionHtml;
      } else if (completedWithoutQuick) {
        body = '<section class="analysis-report-body"><p class="hint">本次未生成可核验的快速结论。</p></section>';
      } else {
        body = '<section class="analysis-report-body"><p class="hint">快速结论生成中…</p></section>';
      }
    } else {
      body = sections.filter(function (section) {
        return String(section.section_id) === String(active);
      }).map(function (section) {
        var visualizationHtml = shouldRenderVisualizations
          ? visualizer.renderSlots(current.visualizations || null, [section], catalog) : '';
        var title = String(section.title || '主题');
        var summary = String(section.summary || '').trim();
        return '<section class="analysis-report-body"><h3>' + escapeMarkup(title) + '</h3>'
          + (summary ? '<p class="analysis-section-summary">' + escapeMarkup(summary) + '</p>' : '')
          + visualizationHtml + section.findings.map(function (item, index) {
            return renderReportFinding(item, index, catalog);
          }).join('') + '</section>';
      }).join('');
    }
    var partialNotice = '';
    if (current.stage === 'partial' || (['fast_processing', 'fast_ready', 'deep_processing'].indexOf(current.stage) >= 0
      && Array.isArray(current.errors) && current.errors.length)) {
      var errors = Array.isArray(current.errors) ? current.errors : [];
      var ocrUnavailable = errors.some(function (error) { return error && error.code === 'OCR_UNAVAILABLE'; });
      var structuredUnavailable = errors.some(function (error) { return error && error.code === 'STRUCTURED_SOURCE_FAILED'; });
      var structuredEmpty = errors.some(function (error) { return error && error.code === 'STRUCTURED_NO_DATA'; });
      var pdfUnavailable = errors.some(function (error) { return error && error.code === 'PDF_EXTRACTION_FAILED'; });
      var evidenceConflict = errors.some(function (error) { return error && (error.code === 'EVIDENCE_CONFLICT' || error.code === 'evidence_conflict'); });
      var themePlanningFailed = errors.some(function (error) { return error && error.code === 'theme_planning_failed'; });
      var visualizationFailed = errors.some(function (error) { return error && error.code === 'visualization_failed'; });
      var ocrThemeFailed = errors.some(function (error) { return error && error.code === 'ocr_theme_failed'; });
      var ocrPages = Array.from(new Set(errors
        .filter(function (error) {
          return error && error.stage === 'ocr'
            && (error.code === 'OCR_PAGE_FAILED' || error.code === 'OCR_NO_CONTENT'
                || error.code === 'OCR_VISUAL_PAGE_LIMIT' || error.code === 'OCR_UNAVAILABLE'
                || error.code === 'OCR_CHART_FAILED' || error.code === 'OCR_TIMEOUT_SKIPPED'
                || error.code === 'OCR_LOW_CONFIDENCE')
            && /^[1-9]\d{0,5}$/.test(String(error.item_id || ''));
        }).map(function (error) { return Number(error.item_id); })))
        .sort(function (left, right) { return left - right; });
      var pageText = ocrPages.length
        ? '第 ' + ocrPages.slice(0, 8).join('、') + ' 页' + (ocrPages.length > 8 ? '等' : '') + '未完成识别或需要核对，请结合原文查看。'
        : '部分内容未能完成，请结合原文核对。';
      partialNotice = '<p class="analysis-partial-notice" role="status">'
        + (current.stage === 'partial' ? '分析部分完成。' : '分析进行中。')
        + (ocrUnavailable ? '本机 OCR 未安装或不可用。' : '')
        + (structuredUnavailable ? '结构化财务数据部分不可用。' : '')
        + (structuredEmpty ? '未取得结构化财务数据。' : '')
        + (pdfUnavailable ? 'PDF 内容未能读取，已使用其他可用数据。' : '')
        + (evidenceConflict ? '部分数据来源存在冲突，请核对原文。' : '')
        + (themePlanningFailed ? '详细分析未完成，已保留快速结论。' : '')
        + (visualizationFailed ? '财务结构图未完成，其他分析仍可查看。' : '')
        + (ocrThemeFailed ? '补充证据更新未完成，已保留原分析。' : '')
        + escapeMarkup(pageText) + '</p>';
    }
    var oldRulesNotice = current.needs_financial_recheck
      ? '<p class="analysis-partial-notice" role="status">历史报告未应用最新财务核验规则，建议重新分析并核对原文。</p>' : '';
    var claimNotice = (quickItems.length || sections.length)
      ? '<p class="hint">结论待核：来源核验不代表结论或计算已核验，请结合原文核对。</p>' : '';
    return oldRulesNotice + partialNotice + claimNotice + '<div class="analysis-result-tabs" role="tablist">'
      + '<button type="button" class="analysis-result-tab' + (active === 'quick' ? ' active' : '')
      + '" data-analysis-tab="quick" role="tab" aria-selected="'
      + (active === 'quick' ? 'true' : 'false') + '">01 快速结论（' + quickItems.length + '）</button>'
      + '<span class="analysis-dynamic-tabs">' + tabs + '</span></div>'
      + '<div class="analysis-progressive-body">' + body + '</div>';
  }

  function analysisTerminalBadge(status, hasAnalysis) {
    if (status === 'running' || status === 'pending') {
      return { text: '分析中', className: 'badge badge-warn' };
    }
    if (status === 'failed') {
      return { text: '分析失败', className: 'badge badge-danger' };
    }
    if (status === 'cancelled') {
      return { text: '已停止', className: 'badge badge-warn' };
    }
    if (status === 'partial') {
      return { text: '部分完成', className: 'badge badge-warn' };
    }
    if (status === 'done' || hasAnalysis) {
      return { text: '已分析', className: 'badge badge-purple' };
    }
    return { text: '未分析', className: 'badge badge-warn' };
  }

  function analysisErrorMessage(status, contentType, bodyText) {
    var type = String(contentType || '').toLowerCase();
    if (type.indexOf('application/json') >= 0) {
      try {
        var data = JSON.parse(String(bodyText || '').trim());
        if (data && typeof data === 'object') {
          var detail = data.detail || data.error || data.message;
          if (typeof detail === 'string' && detail.trim()) return detail.trim();
        }
      } catch (_) { /* 忽略解析失败，回退到通用提示 */ }
    }
    var hint = status >= 500 ? '服务暂时不可用，请稍后重试' : '请求失败，请稍后重试';
    return 'HTTP ' + status + '：' + hint;
  }

  function historyDimensionDefaults(available, previous) {
    var availableIds = (available || []).map(function (item) { return String(item.id); });
    var prior = (previous || []).map(String).filter(function (id) {
      return availableIds.indexOf(id) >= 0;
    });
    if (prior.length) return prior;
    return (available || []).filter(function (item) { return !!item.default; })
      .map(function (item) { return String(item.id); });
  }

  function historySelectionIsCurrent(state, target) {
    var selected = state && state.historySelected;
    return !!selected && !!target
      && String(selected.code) === String(target.code)
      && String(selected.period) === String(target.period);
  }

  function reconcileAnalysisTerminal(input) {
    var code = String(input.code);
    var period = String(input.period);
    var reports = (input.reports || []).map(function (report) {
      if (input.status !== 'done' || String(report.period) !== period) return report;
      return Object.assign({}, report, { analyzed: true });
    });
    var selected = input.historySelected || null;
    var latest = null;
    (input.historyItems || []).some(function (item) {
      if (String(item.code) === code && String(item.period) === period) {
        latest = item;
        return true;
      }
      return false;
    });
    if (selected && String(selected.code) === code && String(selected.period) === period) {
      selected = latest || (input.status === 'done'
        ? Object.assign({}, selected, { has_analysis: true }) : selected);
    }
    return {
      reports: reports,
      historySelected: selected,
      badge: analysisTerminalBadge(input.status, !!(selected && selected.has_analysis)),
    };
  }

  function analysisProgressModel(task, dimensionNames) {
    var progress = Number(task && task.progress);
    if (!Number.isFinite(progress)) progress = 0;
    progress = Math.max(0, Math.min(1, progress));
    var dims = task && Array.isArray(task.dims) ? task.dims : [];
    var names = dimensionNames || {};
    var steps = [];
    var current = progress === 0 ? '等待任务开始' : '正在准备财报文件';

    steps.push({
      label: '准备财报文件',
      state: progress >= 0.08 ? 'done' : 'current',
    });
    steps.push({
      label: '构建知识上下文',
      state: progress >= 0.18 ? 'done' : (progress >= 0.08 ? 'current' : 'pending'),
    });
    if (progress >= 0.08 && progress < 0.18) current = '正在构建知识上下文';

    var completedDims = 0;
    if (progress >= 0.8) {
      completedDims = dims.length;
    } else if (progress >= 0.25 && dims.length) {
      completedDims = Math.floor(((progress - 0.25) / 0.55) * dims.length + 1e-9);
      completedDims = Math.max(0, Math.min(dims.length - 1, completedDims));
    }
    dims.forEach(function (dim, index) {
      var state = 'pending';
      if (progress >= 0.8 || index < completedDims) state = 'done';
      else if (progress >= 0.18 && index === completedDims) state = 'current';
      var name = names[dim] || dim;
      steps.push({ label: '分析' + name, state: state });
      if (state === 'current') {
        current = '正在分析' + name + '（' + (index + 1) + '/' + dims.length + '）';
      }
    });

    var metricsState = progress >= 0.94 ? 'done' : (progress >= 0.8 ? 'current' : 'pending');
    steps.push({ label: '提取指标并校验', state: metricsState });
    if (metricsState === 'current') current = '正在提取指标并校验';

    // 该模型只用于 pending/running 卡片；即使进度已写到 100%，在任务终态
    // 返回前仍显示“正在保存”，避免短暂出现 100% 却误报已完成。
    var saveState = progress >= 0.94 ? 'current' : 'pending';
    steps.push({ label: '保存分析结果', state: saveState });
    if (saveState === 'current') current = '正在保存分析结果';

    return {
      percent: Math.round(progress * 100),
      current: current,
      steps: steps,
    };
  }

  return {
    applyAnalysisEvent: applyAnalysisEvent,
    analysisErrorMessage: analysisErrorMessage,
    analysisSectionImportance: analysisSectionImportance,
    analysisTabLabel: analysisTabLabel,
    cleanTableRows: cleanTableRows,
    analysisTerminalBadge: analysisTerminalBadge,
    analysisProgressModel: analysisProgressModel,
    createAnalysisTaskRegistry: createAnalysisTaskRegistry,
    createAnalysisStreamController: createAnalysisStreamController,
    downloadCompletionEffect: downloadCompletionEffect,
    downloadedPdfPreviewUrl: downloadedPdfPreviewUrl,
    evidencePdfPreviewUrl: evidencePdfPreviewUrl,
    goToHistoryReport: goToHistoryReport,
    goToReportChat: goToReportChat,
    historyDimensionDefaults: historyDimensionDefaults,
    historySelectionIsCurrent: historySelectionIsCurrent,
    mergeSnapshot: mergeSnapshot,
    openPendingHistoryReport: openPendingHistoryReport,
    orderAnalysisSections: orderAnalysisSections,
    pdfDownloadFallbackUrl: pdfDownloadFallbackUrl,
    reconcileAnalysisTerminal: reconcileAnalysisTerminal,
    renderProgressiveAnalysis: renderProgressiveAnalysis,
    reportKey: reportKey,
  };
}));
