import pathlib
import subprocess


def test_unavailable_states_do_not_claim_rag_disabled():
    js = pathlib.Path('webapp/static/app.js').read_text()
    start = js.index('function ragStatusMessage(')
    end = js.index('\nfunction renderRagPage(', start)
    program = js[start:end] + '''\nconsole.log(ragStatusMessage({enabled:true,snapshot_mode:"legacy_readonly",writable:false,model_state:"unknown"}));\nconsole.log(ragStatusMessage({enabled:true,snapshot_mode:"active",writable:true,model_state:"missing"}));\nconsole.log(ragStatusMessage({enabled:false}));'''
    lines = subprocess.check_output(['node', '-e', program], text=True).splitlines()
    assert '旧' in lines[0] and '未启用' not in lines[0]
    assert '模型' in lines[1]
    assert '未启用' in lines[2]
