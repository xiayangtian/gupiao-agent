/* Safe semantic Markdown presentation for chat answers. */
(function (root, factory) {
  var api = factory(typeof module === 'object' && module.exports
    ? require('./vendor/markdown-it.min.js')
    : root.markdownit);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.ChatAnswerPresentation = api;
}(typeof window !== 'undefined' ? window : globalThis, function (markdownit) {
  'use strict';

  var CONCLUSION = ['核心判断', '核心结论', '研究结论', '综合结论', '结论'];
  var COMPARISON = ['对比', '比较', '同业比较'];
  var RISK = ['反向信号', '风险', '风险与限制', '限制', '限制与未解事项', '未知与未解事项'];
  var ANALYSIS = ['关键数据', '支持证据', '研究范围与问题', '子问题与证据'];
  var DIMENSIONS = ['指标', '项目', '维度', '科目', '期间', '情景'];

  function textOf(token) {
    return (token.children || []).map(function (child) {
      return child.type === 'text' || child.type === 'code_inline' ? child.content : '';
    }).join('').trim().replace(/：$/, ':').replace(/:$/, '').trim();
  }
  function category(label) {
    if (CONCLUSION.indexOf(label) >= 0) return 'conclusion';
    if (COMPARISON.indexOf(label) >= 0) return 'comparison';
    if (RISK.indexOf(label) >= 0) return 'risk';
    if (ANALYSIS.indexOf(label) >= 0) return 'analysis';
    return '';
  }
  function addClass(token, value) {
    var attrs = token.attrGet('class') || '';
    token.attrSet('class', (attrs ? attrs + ' ' : '') + value);
  }
  function makeSection(type, opening) {
    var token = { type: opening ? 'chat_answer_section_open' : 'chat_answer_section_close',
      tag: opening ? 'section' : 'section', attrs: null, map: null, nesting: opening ? 1 : -1,
      level: 0, children: null, content: '', markup: '', info: '', meta: null, block: true,
      hidden: false };
    if (opening) token.attrs = [['class', 'chat-answer-section chat-answer-section--' + type]];
    return token;
  }
  function addAttr(token, key, value) {
    if (!token.attrs) token.attrs = [];
    token.attrs.push([key, value]);
  }
  function render(markdown) {
    if (typeof markdownit !== 'function') throw new Error('markdown-it is unavailable');
    var md = markdownit({ html: false, linkify: true });
    var tokens = md.parse(String(markdown == null ? '' : markdown), {});
    var output = [];
    var section = null;
    var headingLevel = null;
    var inTable = false;
    var inHeader = false;
    var headers = [];
    var cellIndex = 0;
    var tableToken = null;

    function closeSection() {
      if (section) output.push(makeSection(section.type, false));
      section = null;
      headingLevel = null;
    }
    tokens.forEach(function (token, index) {
      var nextSection = '';
      var nextHeadingLevel = null;
      if (token.type === 'heading_open') {
        var inline = tokens[index + 1];
        nextSection = category(inline ? textOf(inline) : '');
        nextHeadingLevel = Number(token.tag.slice(1));
      } else if (token.type === 'paragraph_open' && tokens[index + 1] && tokens[index + 1].type === 'inline') {
        var label = textOf(tokens[index + 1]);
        nextSection = category(label);
        if (nextSection) nextHeadingLevel = 7;
      }
      var headingBoundary = token.type === 'heading_open' && headingLevel !== null && nextHeadingLevel <= headingLevel;
      var recognizedSectionBoundary = token.type === 'heading_open' && nextSection
        && section && nextSection !== section.type;
      var paragraphBoundary = nextSection && nextHeadingLevel === 7;
      if (section && (headingBoundary || recognizedSectionBoundary || paragraphBoundary)) closeSection();
      if (nextSection && !section) {
        section = { type: nextSection };
        headingLevel = nextHeadingLevel;
        output.push(makeSection(section.type, true));
      }

      if (token.type === 'table_open') {
        inTable = true; inHeader = false; headers = []; cellIndex = 0; tableToken = token;
      } else if (token.type === 'thead_open') {
        inHeader = true; cellIndex = 0;
      } else if (token.type === 'tr_open') {
        cellIndex = 0;
      } else if (token.type === 'th_open' || token.type === 'td_open') {
        if (inHeader) {
          var headerInline = tokens[index + 1];
          var headerText = headerInline && headerInline.type === 'inline' ? textOf(headerInline) : '';
          headers[cellIndex] = headerText;
          addAttr(token, 'data-label', headerText);
        } else if (headers[cellIndex]) addAttr(token, 'data-label', headers[cellIndex]);
        cellIndex += 1;
      } else if (token.type === 'tbody_open') {
        var dimension = DIMENSIONS.indexOf(headers[0]) >= 0;
        if (tableToken) {
          addClass(tableToken, 'chat-answer-table');
          if ((section && section.type === 'comparison') || (dimension && headers.length >= 3)) addClass(tableToken, 'chat-answer-table--comparison');
        }
      } else if (token.type === 'thead_close') inHeader = false;
      else if (token.type === 'table_close') { inTable = false; tableToken = null; }

      output.push(token);
    });
    if (section) closeSection();
    return md.renderer.render(output, md.options, {});
  }
  return { render: render };
}));
