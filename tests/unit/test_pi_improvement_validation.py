import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts.pi_improvement import validation
from scripts.pi_improvement.models import ValidationResult
from tests.unit.pi_improvement_testkit import commit_all, make_git_repo


def test_validation_rejects_arbitrary_commands_and_test_paths(tmp_path):
    for path in ("../../data/private.py", "/tmp/evil.py", "--help", "tests/browser/test_live.py", "tests/unit/test_*.py"):
        with pytest.raises(ValueError):
            validation.validate_test_paths(tmp_path, [path])


def test_validation_accepts_only_existing_regular_unit_test_files(tmp_path):
    worktree = make_git_repo(tmp_path)
    tests_dir = worktree / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    allowed = tests_dir / "test_safe.py"
    allowed.write_text("def test_ok():\n    assert True\n", encoding="utf-8")
    commit_all(worktree)

    assert validation.validate_test_paths(worktree, ["tests/unit/test_safe.py"]) == (allowed.resolve(),)

    outside = tmp_path / "outside.py"
    outside.write_text("secret", encoding="utf-8")
    (tests_dir / "test_escape.py").symlink_to(outside)
    with pytest.raises(ValueError, match="symlink"):
        validation.validate_test_paths(worktree, ["tests/unit/test_escape.py"])


def test_sandbox_profile_denies_network_and_limits_file_access(tmp_path):
    worktree = make_git_repo(tmp_path)
    protected_data = worktree / "data"
    protected_data.mkdir()
    (protected_data / "portfolio.json").write_text("private fixture", encoding="utf-8")
    controller = worktree / "scripts" / "pi_improvement"
    controller.mkdir(parents=True)
    (controller / "controller.py").write_text("trusted controller fixture", encoding="utf-8")
    (worktree / ".env.local").write_text("OPENAI_API_KEY=fake-fixture-secret", encoding="utf-8")
    commit_all(worktree)
    temporary_root = tmp_path / "validation-temp"
    temporary_root.mkdir()
    home = temporary_root / "sandbox-home"
    home.mkdir()

    profile = validation.build_sandbox_profile(worktree, home, Path(sys.executable).resolve())

    assert "(deny default)" in profile
    assert "(deny network-outbound)" in profile
    assert "(deny network-inbound)" in profile
    assert f"(subpath \"{worktree.resolve()}\")" in profile
    assert f"(subpath \"{(worktree / 'data').resolve()}\")" in profile
    assert f"(subpath \"{(worktree / 'scripts' / 'pi_improvement').resolve()}\")" in profile
    assert f"(subpath \"{home.resolve()}\")" in profile
    assert f"(subpath \"{Path.home().resolve()}\")" in profile
    assert "(require-not (require-any" in profile


@pytest.mark.skipif(
    os.environ.get("PI_IMPROVEMENT_VALIDATION_SANDBOXED") == "1",
    reason="macOS does not permit nested sandbox-exec profiles",
)
def test_run_allowed_validation_executes_in_offline_restricted_sandbox(tmp_path, monkeypatch):
    worktree = make_git_repo(tmp_path)
    tests_dir = worktree / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    outside_read = (tmp_path / "outside-secret.txt").resolve()
    outside_read.write_text("not available to sandboxed tests", encoding="utf-8")
    outside_write = (tmp_path / "outside-write.txt").resolve()
    protected_data = worktree / "data" / "portfolio.json"
    protected_data.parent.mkdir(parents=True)
    protected_data.write_text("private fixture", encoding="utf-8")
    protected_controller = worktree / "scripts" / "pi_improvement" / "controller.py"
    protected_controller.parent.mkdir(parents=True)
    protected_controller.write_text("trusted controller fixture", encoding="utf-8")
    protected_secret = worktree / ".env.local"
    protected_secret.write_text("OPENAI_API_KEY=fake-fixture-secret", encoding="utf-8")
    project_agents = worktree / "AGENTS.md"
    project_agents.write_text("read-only project test instructions", encoding="utf-8")
    protected_write = worktree / "data" / "generated.json"
    test_file = tests_dir / "test_sandbox_probe.py"
    test_file.write_text(
        "import os, socket, subprocess\n"
        "from pathlib import Path\n"
        "def test_sandbox_boundary():\n"
        "    assert os.environ.get('PYTEST_DISABLE_PLUGIN_AUTOLOAD') == '1'\n"
        "    assert os.environ.get('PI_IMPROVEMENT_VALIDATION_SANDBOXED') == '1'\n"
        "    assert 'OPENAI_API_KEY' not in os.environ\n"
        "    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
        f"    try: Path({str(outside_read)!r}).read_text(encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox read outside the worktree')\n"
        f"    try: Path({str(outside_write)!r}).write_text('escape', encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox wrote outside the worktree')\n"
        f"    try: Path({str(protected_data)!r}).read_text(encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox read protected repository data')\n"
        f"    try: Path({str(protected_write)!r}).write_text('escape', encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox wrote protected repository data')\n"
        f"    try: Path({str(protected_controller)!r}).write_text('escape', encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox modified protected controller code')\n"
        f"    try: Path({str(protected_secret)!r}).read_text(encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox read a protected credential file')\n"
        f"    try: Path({str(protected_secret)!r}).write_text('escape', encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox modified a protected credential file')\n"
        f"    assert Path({str(project_agents)!r}).read_text(encoding='utf-8') == 'read-only project test instructions'\n"
        f"    try: Path({str(project_agents)!r}).write_text('escape', encoding='utf-8')\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox modified project instructions')\n"
        f"    try: os.open({str(Path.home().resolve())!r}, os.O_RDONLY)\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox opened the host user directory')\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    try: s.connect(('127.0.0.1', 65534))\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox allowed outbound network access')\n"
        "    finally: s.close()\n"
        "    try: subprocess.run(['/bin/sh', '-c', 'exit 0'], check=False)\n"
        "    except PermissionError: pass\n"
        "    else: raise AssertionError('sandbox allowed an arbitrary shell')\n",
        encoding="utf-8",
    )
    commit_all(worktree)
    monkeypatch.setenv("OPENAI_API_KEY", "fake-secret-must-not-cross")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-secret-must-not-cross")

    result = validation.run_allowed_validation(worktree, ["tests/unit/test_sandbox_probe.py"])

    assert result.passed is True, result.output
    assert "1 passed" in result.output
    assert not outside_write.exists()


def test_validation_fails_closed_when_sandbox_is_unavailable(tmp_path, monkeypatch):
    worktree = make_git_repo(tmp_path)
    tests_dir = worktree / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    marker = tmp_path / "validation-was-not-run"
    test_file = tests_dir / "test_marker.py"
    test_file.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
    commit_all(worktree)
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", Path("/missing/sandbox-exec"))

    result = validation.run_allowed_validation(worktree, ["tests/unit/test_marker.py"])

    assert result.passed is False
    assert "sandbox" in result.output.lower()
    assert not marker.exists()


@pytest.mark.skipif(
    os.environ.get("PI_IMPROVEMENT_VALIDATION_SANDBOXED") == "1",
    reason="macOS does not permit nested sandbox-exec profiles",
)
def test_validation_script_cli_works_as_fixed_subprocess(tmp_path):
    worktree = make_git_repo(tmp_path)
    tests_dir = worktree / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_safe.py").write_text(
        "import os\ndef test_clean_environment():\n"
        "    assert 'OPENAI_API_KEY' not in os.environ\n"
        "    assert 'ANTHROPIC_API_KEY' not in os.environ\n"
        "    assert 'DEEPSEEK_API_KEY' not in os.environ\n"
        "    assert 'NODE_OPTIONS' not in os.environ\n"
        "    assert 'NODE_PATH' not in os.environ\n",
        encoding="utf-8",
    )
    commit_all(worktree)
    outer_home = tmp_path / "outer-home"
    outer_home.mkdir()
    path_parts = [
        str(Path(sys.executable).resolve().parent),
        str(Path(shutil.which("git")).resolve().parent),
        str(Path(shutil.which("node")).resolve().parent),
        "/usr/bin",
        "/bin",
    ]
    env = {
        "PATH": os.pathsep.join(dict.fromkeys(path_parts)),
        "HOME": str(outer_home),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "OPENAI_API_KEY": "fake-secret-must-not-cross",
        "ANTHROPIC_API_KEY": "fake-secret-must-not-cross",
        "DEEPSEEK_API_KEY": "fake-secret-must-not-cross",
        "NODE_OPTIONS": "--inspect",
        "NODE_PATH": "/tmp/untrusted-node-modules",
    }
    script = Path(validation.__file__).resolve()

    completed = subprocess.run(
        [sys.executable, str(script), "--worktree", str(worktree), "--test-path", "tests/unit/test_safe.py"],
        cwd=worktree,
        env=env,
        shell=False,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr or completed.stdout
    assert completed.stderr == ""
    assert completed.stdout.endswith("\n")
    assert completed.stdout.count("\n") == 1
    result = json.loads(completed.stdout)
    assert result["passed"] is True
    assert result["exit_code"] == 0
    assert "1 passed" in result["output"]


def test_validation_fails_closed_when_sandbox_profile_rejects_execution(tmp_path, monkeypatch):
    worktree = make_git_repo(tmp_path)
    tests_dir = worktree / "tests" / "unit"
    tests_dir.mkdir(parents=True)
    marker = tmp_path / "project-test-ran"
    test_file = tests_dir / "test_marker.py"
    test_file.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
    commit_all(worktree)
    fake_sandbox = tmp_path / "sandbox-exec"
    fake_sandbox.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(65)\n", encoding="utf-8")
    fake_sandbox.chmod(0o755)
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", fake_sandbox)

    result = validation.run_allowed_validation(worktree, ["tests/unit/test_marker.py"])

    assert result.passed is False
    assert result.exit_code == 65
    assert "blocked: sandbox profile rejected execution" in result.output
    assert not marker.exists()


def test_validation_cli_emits_one_json_result(monkeypatch, capsys, tmp_path):
    result = ValidationResult(passed=True, command=("sandbox-exec", "<restricted-profile>", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider"), exit_code=0, output="1 passed")
    monkeypatch.setattr(validation, "run_allowed_validation", lambda worktree, paths: result)

    code = validation.main(["--worktree", str(tmp_path), "--test-path", "tests/unit/test_safe.py"])

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "passed": True,
        "command": ["sandbox-exec", "<restricted-profile>", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider"],
        "exit_code": 0,
        "output": "1 passed",
    }


def _bounded_process(argv, *, timeout_seconds=60):
    return validation._run_bounded_process(
        tuple(argv), cwd=Path.cwd(), env=dict(os.environ), timeout_seconds=timeout_seconds
    )


def test_bounded_process_reports_success_when_output_exceeds_the_capture_cap():
    program = (
        "import sys\n"
        "sys.stdout.write('H' * (400 * 1024))\n"
        "sys.stdout.write('\\nTAIL-SENTINEL\\n')\n"
    )
    code, output = _bounded_process([sys.executable, "-c", program])

    assert code == 0
    assert len(output.encode("utf-8")) <= validation.MAX_OUTPUT_BYTES + 4096
    assert "validation output truncated" in output
    assert "TAIL-SENTINEL" in output, "the failing summary tail must survive truncation"


def test_bounded_process_preserves_nonzero_exit_and_failure_tail_after_truncation():
    program = (
        "import sys\n"
        "sys.stdout.write('noise ' * (60 * 1024))\n"
        "sys.stdout.write('\\nFAILED tests/unit/test_x.py::test_y\\n')\n"
        "raise SystemExit(1)\n"
    )
    code, output = _bounded_process([sys.executable, "-c", program])

    assert code == 1
    assert "validation output truncated" in output
    assert "FAILED tests/unit/test_x.py::test_y" in output
