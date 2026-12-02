"""PDF 放大阅读的状态与原 iframe 保留回归。"""
import json
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
NODE = shutil.which('node')
pytestmark = pytest.mark.skipif(NODE is None, reason='需要 Node.js')


def test_expand_exit_and_navigation_preserve_pdf_frame_and_restore_focus():
    script = r'''
    const assert = require('assert');
    const {createController} = require(MODULE);
    const classes = () => { const s = new Set(); return {add:x=>s.add(x),remove:x=>s.delete(x),contains:x=>s.has(x)}; };
    const listeners = {};
    const doc = {body:{classList:classes()}, activeElement:null,
      addEventListener:(kind,fn)=>listeners[kind]=fn};
    function viewer(src) {
      const button = {disabled:false,attrs:{},textContent:'全屏阅读',
        setAttribute(k,v){this.attrs[k]=v;},addEventListener(k,fn){this[k]=fn;},
        focus(){doc.activeElement=this;}};
      const frame = {src, getAttribute:()=>src,addEventListener(){}, focus(){doc.activeElement=this;}};
      const panel = {classList:classes(),querySelector:s=>s==='iframe'?frame:button,
        querySelectorAll:()=>[button,frame],contains:el=>el===button||el===frame};
      return {button,frame,panel};
    }
    const first = viewer('/api/history-pdf/report.pdf?jump=1#page=12');
    const empty = viewer('about:blank');
    doc.querySelectorAll = () => [first.panel,empty.panel];
    const controller = createController(doc);
    assert(empty.button.disabled);
    first.button.focus(); first.button.click();
    assert(first.panel.classList.contains('pdf-expanded'));
    assert(doc.body.classList.contains('pdf-reading-open'));
    assert.equal(first.button.textContent,'退出全屏');
    assert.equal(first.button.attrs['aria-expanded'],'true');
    assert.equal(first.frame.src,'/api/history-pdf/report.pdf?jump=1#page=12');
    let prevented = false;
    listeners.keydown({key:'Escape',preventDefault:()=>prevented=true});
    assert(prevented);
    assert(!first.panel.classList.contains('pdf-expanded'));
    assert(!doc.body.classList.contains('pdf-reading-open'));
    assert.equal(doc.activeElement, first.button);
    first.button.click(); controller.exit(false);
    assert(!first.panel.classList.contains('pdf-expanded'));
    assert.equal(first.frame.src,'/api/history-pdf/report.pdf?jump=1#page=12');
    assert.equal(first.button.textContent,'全屏阅读');
    console.log(JSON.stringify({ok:true}));
    '''.replace('MODULE', json.dumps(str(ROOT / 'webapp/static/pdf_viewer.js')))
    result = subprocess.run([NODE, '-e', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
