"""Reusable local-only fixtures for improvement-loop tests."""

import json
from pathlib import Path
import re
import subprocess
from typing import Sequence


def _run(command: Sequence[str], cwd: Path) -> str:
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, check=True)
    return result.stdout.strip()


def make_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _run(("git", "init", "--quiet", "--initial-branch=main"), repo)
    _run(("git", "config", "user.name", "Pi Loop Tests"), repo)
    _run(("git", "config", "user.email", "pi-loop-tests@example.invalid"), repo)
    (repo / "README.md").write_text("temporary test repository\n", encoding="utf-8")
    commit_all(repo)
    return repo


def commit_all(repo: Path) -> str:
    _run(("git", "add", "-A"), repo)
    _run(("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", "commit", "-m", "test fixture"), repo)
    return _run(("git", "rev-parse", "HEAD"), repo)


def resolve_with_node(root: Path, requested: str, operation: str) -> subprocess.CompletedProcess[str]:
    repository = Path(__file__).resolve().parents[2]
    module = repository / "scripts" / "pi_improvement" / "repo_path_guard.mjs"
    script = (
        "import { pathToFileURL } from 'node:url'; "
        "const moduleUrl = pathToFileURL(process.argv[1]); "
        "const { resolveRepoPath } = await import(moduleUrl.href); "
        "try { console.log(resolveRepoPath(process.argv[2], process.argv[3], process.argv[4])); } "
        "catch (error) { console.error(error.message); process.exitCode = 1; }"
    )
    return subprocess.run(
        ("node", "--input-type=module", "-e", script, str(module), str(root), requested, operation),
        cwd=repository,
        text=True,
        capture_output=True,
        check=False,
    )


def make_fake_pi(
    tmp_path: Path,
    events: list[dict],
    exit_code: int = 0,
    sleep_seconds: float = 0,
    stderr_text: str = "",
) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    args_path = tmp_path / "fake-pi-argv.json"
    env_path = tmp_path / "fake-pi-env.json"
    event_json = json.dumps(events, ensure_ascii=False)
    script = tmp_path / "fake-pi"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        f"events = json.loads({event_json!r})\n"
        f"args_path = {str(args_path)!r}\n"
        f"env_path = {str(env_path)!r}\n"
        f"sleep_seconds = {sleep_seconds!r}\n"
        f"exit_code = {exit_code!r}\n"
        f"stderr_text = {stderr_text!r}\n"
        "with open(args_path, 'w', encoding='utf-8') as stream:\n"
        "    json.dump(sys.argv[1:], stream)\n"
        "with open(env_path, 'w', encoding='utf-8') as stream:\n"
        "    json.dump({key: os.environ.get(key) for key in ('PI_IMPROVEMENT_ROOT', 'PI_IMPROVEMENT_ROUND', 'PI_IMPROVEMENT_MAX_ROUNDS', 'PI_IMPROVEMENT_PYTHON', 'PI_IMPROVEMENT_GIT', 'PI_IMPROVEMENT_VALIDATION_SCRIPT', 'PI_SKIP_VERSION_CHECK', 'NODE_OPTIONS', 'NODE_PATH', 'OPENAI_API_KEY')}, stream)\n"
        "for event in events:\n"
        "    print(json.dumps(event, ensure_ascii=False, separators=(',', ':')), flush=True)\n"
        "if stderr_text:\n"
        "    sys.stderr.write(stderr_text)\n"
        "    sys.stderr.flush()\n"
        "if sleep_seconds:\n"
        "    time.sleep(sleep_seconds)\n"
        "sys.exit(exit_code)\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return script


def fake_extension(tmp_path: Path) -> Path:
    extension = tmp_path / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True, exist_ok=True)
    extension.write_text("// test fixture\n", encoding="utf-8")
    return extension


def fake_pi_recorded_args(tmp_path: Path) -> list[str]:
    return json.loads((tmp_path / "fake-pi-argv.json").read_text(encoding="utf-8"))


def fake_pi_recorded_environment(tmp_path: Path) -> dict[str, str | None]:
    return json.loads((tmp_path / "fake-pi-env.json").read_text(encoding="utf-8"))


def valid_submit_round_report() -> list[dict]:
    call_id = "call_round_report"
    return [
        {
            "type": "message_end",
            "message": {
                "role": "assistant",
                "content": [
                    {
                        "type": "toolCall",
                        "id": call_id,
                        "name": "submit_round_report",
                        "arguments": {
                            "status": "improved",
                            "title": "可验证的修复",
                            "hypothesis": "该边界会导致配置被错误接受。",
                            "acceptance": ["无效配置被拒绝"],
                            "summary": "增加参数范围校验。",
                            "test_paths": ["tests/unit/test_example.py"],
                        },
                    }
                ],
                "usage": {
                    "input": 25,
                    "output": 12,
                    "cacheRead": 0,
                    "cacheWrite": 0,
                    "totalTokens": 37,
                    "cost": {"input": 0.01, "output": 0.01, "cacheRead": 0, "cacheWrite": 0, "total": 0.02},
                },
                "stopReason": "toolUse",
            },
        },
        {
            "type": "tool_execution_end",
            "toolCallId": call_id,
            "toolName": "submit_round_report",
            "isError": False,
            "result": {"content": [{"type": "text", "text": "Round report accepted"}]},
        },
    ]


def config(**overrides):
    from scripts.pi_improvement.models import RunConfig

    values = {
        "goal": "目标",
        "base_ref": "main",
        "context_files": (),
        "max_rounds": 20,
        "round_timeout_seconds": 1200,
        "run_id": None,
    }
    values.update(overrides)
    return RunConfig(**values)


def improved_report(index: int):
    from scripts.pi_improvement.models import RoundReport, UsageRecord

    return RoundReport(
        status="improved",
        title=f"可验证的改进 {index}",
        hypothesis="该边界存在可重复的问题。",
        acceptance=("回归用例通过",),
        summary=f"修复问题 {index}。",
        test_paths=("tests/unit/test_example.py",),
        usage=UsageRecord(input_tokens=None, output_tokens=None, cost_usd=None, status="unknown"),
    )


def passed():
    from scripts.pi_improvement.models import ValidationResult

    return ValidationResult(passed=True, command=("python3", "-m", "pytest"), exit_code=0, output="1 passed")


def success_report():
    from scripts.pi_improvement.models import RunReport

    return RunReport(
        run_id="test-run-1",
        goal="目标",
        branch="agent/pi-improvement-test-run-1",
        worktree=Path("/tmp/pi-improvement-test-run-1"),
        rounds=(improved_report(1),),
        stop_reason="max_rounds",
        commits=("0123456789abcdef",),
        report_path=Path("/tmp/pi-improvement-test-run-1/PI-IMPROVEMENT-REPORT.md"),
    )


class FakeLoopDependencies:
    """Queue-driven controller dependencies; Pi/provider operations stay fake."""

    def __init__(self, repo_root: Path, pi_reports: list, validation_results: list):
        self.repo_root = repo_root
        self.pi_reports = list(pi_reports)
        self.validation_results = list(validation_results)
        self.pi_invocations = 0
        self.validation_invocations = 0
        self.commit_count = 0
        self.round_calls = []
        self.validation_calls = []
        self.events = []
        self.worktree = None

    def resolve_pi_cli(self) -> Path:
        return Path("/fake/pi")

    def create_worktree(self, repo_root: Path, base_ref: str, run_id: str):
        from scripts.pi_improvement.worktree import create_worktree

        branch, worktree = create_worktree(repo_root, base_ref, run_id)
        self.worktree = worktree
        return branch, worktree

    def run_pi_round(self, worktree: Path, extension: Path, goal: str, context_files, previous_result: str, round_number: int, timeout_seconds: int, pi_executable: Path):
        if not self.pi_reports:
            raise AssertionError("unexpected Pi round invocation")
        self.round_calls.append({
            "worktree": worktree,
            "extension": extension,
            "goal": goal,
            "context_files": tuple(context_files),
            "previous_result": previous_result,
            "round_number": round_number,
            "timeout_seconds": timeout_seconds,
            "pi_executable": pi_executable,
        })
        self.events.append("pi")
        report = self.pi_reports.pop(0)
        self.pi_invocations += 1
        if report.status == "improved":
            changed = worktree / "fixture-change.txt"
            with changed.open("a", encoding="utf-8") as stream:
                stream.write(f"round {self.pi_invocations}\n")
            for test_path in report.test_paths:
                if not isinstance(test_path, str) or re.fullmatch(r"tests/unit/test_[A-Za-z0-9_]+\.py", test_path) is None:
                    continue
                test_file = worktree / test_path
                if not test_file.resolve(strict=False).is_relative_to(worktree.resolve()) or test_file.is_symlink():
                    continue
                test_file.parent.mkdir(parents=True, exist_ok=True)
                if not test_file.exists():
                    test_file.write_text("def test_fake_round():\n    assert True\n", encoding="utf-8")
        return report

    def run_allowed_validation(self, worktree: Path, test_paths):
        if not self.validation_results:
            raise AssertionError("unexpected validation invocation")
        self.events.append("validate")
        self.validation_calls.append(tuple(test_paths))
        self.validation_invocations += 1
        return self.validation_results.pop(0)

    def commit_round(self, worktree: Path, round_number: int, summary: str) -> str:
        from scripts.pi_improvement.worktree import commit_round

        commit = commit_round(worktree, round_number, summary)
        self.events.append("commit")
        self.commit_count += 1
        return commit

    def make_run_id(self) -> str:
        return "test-run-1"


def make_fake_dependencies(tmp_path: Path, pi_reports: list, validation_results: list):
    repo = make_git_repo(tmp_path)
    dependencies = FakeLoopDependencies(repo, pi_reports, validation_results)
    return repo, dependencies
