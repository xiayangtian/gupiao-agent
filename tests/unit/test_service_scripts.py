"""服务脚本的静态安全契约。"""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
START_SCRIPT = ROOT / "start.sh"
WINDOWS_SCRIPT = ROOT / "service.bat"


def test_start_script_leaves_ai_configuration_to_application() -> None:
    """启动脚本不解析、覆盖或回显 AI API Key。"""
    script = START_SCRIPT.read_text(encoding="utf-8")

    assert "CFG_AI_KEY" not in script
    assert "AI_API_KEY:0:" not in script
    assert "AI_API_KEY: -" not in script
    assert 'export AI_API_KEY="$CFG_AI_KEY"' not in script


def test_start_script_prefers_project_venv_and_respects_override() -> None:
    script = START_SCRIPT.read_text(encoding="utf-8")
    assert 'if [[ -z "${PYTHON:-}" ]]' in script
    assert '"$SCRIPT_DIR/.venv/bin/python"' in script
    assert 'PYTHON="python3"' in script


def test_windows_service_script_has_safe_lifecycle_commands() -> None:
    """Windows 控制脚本覆盖完整生命周期，并在停止前校验进程命令行。"""
    script = WINDOWS_SCRIPT.read_text(encoding="utf-8")

    for command in ("start", "stop", "restart", "status", "logs"):
        assert f'if /i "%~1"=="{command}"' in script
    assert "Get-CimInstance Win32_Process" in script
    assert "webapp\\.server:app" in script
    assert "taskkill /pid" in script
    assert "AI_API_KEY" not in script


def test_start_refuses_existing_service_without_owned_pid(tmp_path):
    import os
    import subprocess
    script = tmp_path / 'start.sh'
    script.write_text(START_SCRIPT.read_text())
    script.chmod(0o755)
    bins = tmp_path / 'bin'
    bins.mkdir()
    curl = bins / 'curl'
    curl.write_text('#!/bin/sh\nexit 0\n')
    curl.chmod(0o755)
    python = bins / 'fake-python'
    python.write_text(f'#!/bin/sh\necho invoked > "{tmp_path / "started"}"\nexit 1\n')
    python.chmod(0o755)
    env = {**os.environ, 'PATH': f'{bins}:/usr/bin:/bin', 'PYTHON': str(python)}
    result = subprocess.run([str(script), '-f'], env=env, text=True, capture_output=True, timeout=5)
    assert result.returncode != 0
    assert not (tmp_path / 'started').exists()
    assert not (tmp_path / 'logs/app.pid').exists()


def test_restart_does_not_start_when_stop_fails(tmp_path):
    import subprocess
    script = tmp_path / 'restart.sh'
    script.write_text((ROOT / 'restart.sh').read_text())
    script.chmod(0o755)
    for name, body in [('stop.sh', 'exit 1'), ('start.sh', f'touch "{tmp_path / "started"}"')]:
        path = tmp_path / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
    result = subprocess.run([str(script)], capture_output=True, text=True, timeout=5)
    assert result.returncode != 0
    assert not (tmp_path / 'started').exists()


def test_foreground_exit_does_not_delete_another_service_pid(tmp_path):
    import os
    import subprocess
    script = tmp_path / 'start.sh'
    script.write_text(START_SCRIPT.read_text()); script.chmod(0o755)
    bins = tmp_path / 'bin'; bins.mkdir()
    curl = bins / 'curl'
    counter = tmp_path / 'health-called'
    curl.write_text(f'#!/bin/sh\nif [ ! -e "{counter}" ]; then touch "{counter}"; exit 1; fi\nprintf \'{{"process_id":%s}}\' "$(cat logs/app.pid)"\n')
    curl.chmod(0o755)
    python = bins / 'fake-python'
    python.write_text('#!/bin/sh\nsleep 0.2\nprintf "999999\\n" > logs/app.pid\nsleep 0.1\nexit 0\n')
    python.chmod(0o755)
    env = {**os.environ, 'PATH': f'{bins}:/usr/bin:/bin', 'PYTHON': str(python)}
    subprocess.run([str(script), '-f'], env=env, text=True, capture_output=True, timeout=5)
    assert (tmp_path / 'logs/app.pid').read_text().strip() == '999999'


def test_health_reports_actual_process_id(monkeypatch):
    import os
    from types import SimpleNamespace
    import webapp.server as server
    monkeypatch.setattr(server, 'ai_client', SimpleNamespace(api_key=''))
    monkeypatch.setattr(server, 'stock_index', SimpleNamespace(is_ready=False))
    assert server.health()['process_id'] == os.getpid()


def test_start_rejects_health_response_from_different_process(tmp_path):
    import os
    import subprocess
    script = tmp_path / 'start.sh'
    script.write_text(START_SCRIPT.read_text()); script.chmod(0o755)
    bins = tmp_path / 'bin'; bins.mkdir()
    counter = tmp_path / 'health-called'
    curl = bins / 'curl'
    curl.write_text(f'#!/bin/sh\nif [ ! -e "{counter}" ]; then touch "{counter}"; exit 1; fi\nprintf \'{{"process_id":999999}}\'\n')
    curl.chmod(0o755)
    python = bins / 'fake-python'
    python.write_text('#!/bin/sh\nsleep 0.2\nexit 1\n'); python.chmod(0o755)
    env = {**os.environ, 'PATH': f'{bins}:/usr/bin:/bin', 'PYTHON': str(python)}
    result = subprocess.run([str(script), '-f'], env=env, text=True, capture_output=True, timeout=5)
    assert result.returncode != 0
    assert '服务就绪' not in result.stdout
    assert not (tmp_path / 'logs/app.pid').exists()


def test_status_does_not_claim_other_instances_code_is_current(tmp_path):
    import os
    import subprocess
    script = tmp_path / 'status.sh'
    script.write_text((ROOT/'status.sh').read_text()); script.chmod(0o755)
    bins = tmp_path / 'bin'; bins.mkdir()
    curl = bins / 'curl'
    curl.write_text('#!/bin/sh\nprintf \'{"process_id":999999,"started_ts":4102444800,"started_at":"future"}\'\n')
    curl.chmod(0o755)
    result = subprocess.run([str(script)], env={**os.environ,'PATH':f'{bins}:/usr/bin:/bin'},
                            text=True,capture_output=True,timeout=5)
    assert result.returncode != 0
    assert '无法确认' in result.stdout
    assert '服务为最新代码' not in result.stdout


def test_status_accepts_matching_managed_process(tmp_path):
    import os
    import subprocess
    script=tmp_path/'status.sh';script.write_text((ROOT/'status.sh').read_text());script.chmod(0o755)
    (tmp_path/'logs').mkdir();(tmp_path/'logs/app.pid').write_text('12345\n')
    bins=tmp_path/'bin';bins.mkdir();curl=bins/'curl'
    curl.write_text('#!/bin/sh\nprintf \'{"process_id":12345,"started_ts":4102444800,"started_at":"future"}\'\n');curl.chmod(0o755)
    result=subprocess.run([str(script)],env={**os.environ,'PATH':f'{bins}:/usr/bin:/bin'},text=True,capture_output=True,timeout=5)
    assert result.returncode == 0
    assert '服务为最新代码' in result.stdout
