/* Expand the existing PDF panel without reloading or reparenting its iframe. */
(function (root) {
  'use strict';

  function createController(doc) {
    var active = null;
    var restoreFocus = null;

    function exit(restore) {
      if (!active) return;
      active.panel.classList.remove('pdf-expanded');
      active.button.textContent = '全屏阅读';
      active.button.setAttribute('aria-expanded', 'false');
      doc.body.classList.remove('pdf-reading-open');
      active = null;
      var target = restoreFocus;
      restoreFocus = null;
      if (restore !== false && target && target.focus) target.focus();
    }

    doc.querySelectorAll('[data-pdf-viewer]').forEach(function (panel) {
      var frame = panel.querySelector('iframe');
      var button = panel.querySelector('[data-pdf-expand]');
      if (!frame || !button) return;
      function sync() {
        var src = frame.getAttribute('src');
        button.disabled = !src || src === 'about:blank';
        if (button.disabled && active && active.panel === panel) exit();
      }
      sync();
      frame.addEventListener('load', sync);
      if (typeof MutationObserver !== 'undefined') {
        new MutationObserver(sync).observe(frame, { attributes: true, attributeFilter: ['src'] });
      }
      button.addEventListener('click', function () {
        if (active && active.panel === panel) { exit(); return; }
        sync();
        if (button.disabled) return;
        exit(false);
        restoreFocus = doc.activeElement;
        active = { panel: panel, button: button };
        panel.classList.add('pdf-expanded');
        doc.body.classList.add('pdf-reading-open');
        button.textContent = '退出全屏';
        button.setAttribute('aria-expanded', 'true');
        button.focus();
      });
    });

    doc.addEventListener('keydown', function (event) {
      if (!active) return;
      if (event.key === 'Escape') { event.preventDefault(); exit(); return; }
      if (event.key !== 'Tab') return;
      var controls = active.panel.querySelectorAll('button:not(:disabled), a[href], iframe');
      var first = controls[0], last = controls[controls.length - 1];
      if (event.shiftKey && doc.activeElement === first) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && doc.activeElement === last) {
        event.preventDefault(); first.focus();
      }
    });
    return { exit: exit };
  }

  var api = { createController: createController };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.PdfViewer = api;
})(typeof window !== 'undefined' ? window : this);
