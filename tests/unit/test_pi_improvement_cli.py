import json
from pathlib import Path
import subprocess

import pytest


def _build_parser():
    try:
        from scripts.pi_improvement.cli import build_parser
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"CLI parser is not implemented: {exc}")
    return build_parser()


def _parse_cli_args(argv):
    try:
        from scripts.pi_improvement.cli import parse_cli_args
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"CLI input validation is not implemented: {exc}")
    return parse_cli_args(argv)


def test_max_rounds_is_clamped_to_one_through_twenty():
    parser = _build_parser()
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["--goal", "目标", "--max-rounds", "21"])
    assert exc_info.value.code == 2
    assert parser.parse_args(["--goal", "目标"]).max_rounds == 20
    assert parser.parse_args(["--goal", "目标", "--max-rounds", "20"]).max_rounds == 20


def test_preflight_can_be_parsed_without_a_goal():
    args = _build_parser().parse_args(["--preflight", "--base-ref", "main"])
    assert args.preflight is True
    assert args.goal is None


def test_parser_rejects_zero_rounds_and_nonpositive_timeout():
    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--goal", "目标", "--max-rounds", "0"])
    with pytest.raises(SystemExit):
        parser.parse_args(["--goal", "目标", "--round-timeout-seconds", "0"])


def test_parser_accepts_only_valid_run_id_shape():
    parser = _build_parser()
    assert parser.parse_args(["--goal", "目标", "--run-id", "memory-first-1"]).run_id == "memory-first-1"
    with pytest.raises(SystemExit):
        parser.parse_args(["--goal", "目标", "--run-id", "../escape"])


def test_goal_text_and_goal_file_are_mutually_exclusive():
    parser = _build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--goal", "目标", "--goal-file", "design.md"])


def test_normal_runs_require_nonempty_goal_or_goal_file():
    with pytest.raises(SystemExit):
        _parse_cli_args([])
    with pytest.raises(SystemExit):
        _parse_cli_args(["--goal", "   "])
    assert _parse_cli_args(["--goal-file", "docs/goal.md"]).goal_file == "docs/goal.md"


def test_preflight_rejects_goal_inputs_but_allows_no_goal():
    assert _parse_cli_args(["--preflight"]).preflight is True
    with pytest.raises(SystemExit):
        _parse_cli_args(["--preflight", "--goal", "goal"])
    with pytest.raises(SystemExit):
        _parse_cli_args(["--preflight", "--goal-file", "docs/goal.md"])


def test_context_files_are_repeatable():
    args = _build_parser().parse_args([
        "--goal", "目标", "--context-file", "design.md", "--context-file", "rules.md"
    ])
    assert args.context_file == ["design.md", "rules.md"]


def test_run_config_normalizes_context_files_to_an_immutable_tuple():
    try:
        from scripts.pi_improvement.models import RunConfig
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"RunConfig is not implemented: {exc}")
    path = Path("docs/design.md")
    assert RunConfig(goal="目标", base_ref="main", context_files=[path]).context_files == (path,)
    with pytest.raises(ValueError):
        RunConfig(goal="目标", base_ref="main", context_files=["docs/design.md"])


def test_usage_record_rejects_invalid_measurements():
    try:
        from scripts.pi_improvement.models import UsageRecord
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"UsageRecord is not implemented: {exc}")
    with pytest.raises(ValueError):
        UsageRecord(input_tokens=-1, output_tokens=1, cost_usd=0.0, status="reported")
    with pytest.raises(ValueError):
        UsageRecord(input_tokens=1, output_tokens=1, cost_usd=float("nan"), status="reported")
    with pytest.raises(ValueError):
        UsageRecord(input_tokens=1, output_tokens=1, cost_usd=0.0, status="missing")


def test_run_config_rejects_invalid_round_limits_and_empty_goal():
    try:
        from scripts.pi_improvement.models import RunConfig
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"RunConfig is not implemented: {exc}")
    assert RunConfig(goal="目标", base_ref="main", max_rounds=20).max_rounds == 20
    with pytest.raises(ValueError):
        RunConfig(goal="目标", base_ref="main", max_rounds=21)
    with pytest.raises(ValueError):
        RunConfig(goal="  ", base_ref="main")
    with pytest.raises(ValueError):
        RunConfig(goal="目标", base_ref="main", round_timeout_seconds=0)
    with pytest.raises(ValueError):
        RunConfig(goal="目标", base_ref="main", run_id="../escape")
    with pytest.raises(ValueError):
        RunConfig(goal="x" * 6_001, base_ref="main")
    with pytest.raises(ValueError):
        RunConfig(goal="目标\x00extra", base_ref="main")


def test_prompt_file_resolution_rejects_parent_and_symlink_escape(tmp_path):
    try:
        from scripts.pi_improvement.cli import resolve_prompt_file
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"Prompt-file path guard is not implemented: {exc}")
    root = tmp_path / "repo"
    root.mkdir()
    safe = root / "design.md"
    safe.write_text("approved", encoding="utf-8")
    outside = tmp_path / "secret.md"
    outside.write_text("secret", encoding="utf-8")
    (root / "escape.md").symlink_to(outside)
    (root / ".env").write_text("secret", encoding="utf-8")
    (root / "AGENTS.md").write_text("rules", encoding="utf-8")
    controller = root / "scripts" / "pi_improvement"
    controller.mkdir(parents=True)
    (controller / "controller.py").write_text("internal", encoding="utf-8")
    assert resolve_prompt_file(root, "design.md") == safe.resolve()
    with pytest.raises(ValueError):
        resolve_prompt_file(root, "../secret.md")
    with pytest.raises(ValueError):
        resolve_prompt_file(root, "escape.md")
    with pytest.raises(ValueError):
        resolve_prompt_file(root, ".env")
    with pytest.raises(ValueError):
        resolve_prompt_file(root, "agents.md")
    with pytest.raises(ValueError):
        resolve_prompt_file(root, "scripts/pi_improvement/controller.py")


def test_cli_help_and_invalid_arguments_exit_before_dependency_creation(monkeypatch):
    from scripts.pi_improvement import cli

    monkeypatch.setattr(cli, "create_default_dependencies", lambda: pytest.fail("parser created runtime dependencies"))
    with pytest.raises(SystemExit) as help_result:
        cli.main(["--help"])
    assert help_result.value.code == 0
    with pytest.raises(SystemExit) as invalid_result:
        cli.main(["--goal", "goal", "--max-rounds", "21"])
    assert invalid_result.value.code == 2


def test_cli_passes_goal_and_limit_to_controller_without_live_provider(monkeypatch, tmp_path, capsys):
    from scripts.pi_improvement import cli
    from tests.unit.pi_improvement_testkit import success_report

    captured = {}
    monkeypatch.setattr(
        cli,
        "run_improvement_loop",
        lambda config, repo_root, dependencies: captured.update(goal=config.goal, rounds=config.max_rounds)
        or success_report(),
    )
    monkeypatch.setattr(cli, "create_default_dependencies", lambda: object())

    assert cli.main(["--goal", "修复CLI参数校验", "--max-rounds", "5"], repo_root=tmp_path) == 0
    assert captured == {"goal": "修复CLI参数校验", "rounds": 5}
    assert '"run_id": "test-run-1"' in capsys.readouterr().out


def test_cli_passes_validated_context_files_relative_to_target_worktree(monkeypatch, tmp_path):
    from scripts.pi_improvement import cli
    from tests.unit.pi_improvement_testkit import success_report

    (tmp_path / "goal.md").write_text("Review the CLI boundary", encoding="utf-8")
    (tmp_path / "context.md").write_text("Approved context", encoding="utf-8")
    captured = {}

    def fake_controller(config, repo_root, dependencies):
        captured["goal"] = config.goal
        captured["context_files"] = config.context_files
        captured["repo_root"] = repo_root
        return success_report()

    monkeypatch.setattr(cli, "run_improvement_loop", fake_controller)
    monkeypatch.setattr(cli, "create_default_dependencies", lambda: object())

    assert cli.main(
        ["--goal-file", "goal.md", "--context-file", "context.md", "--context-file", "context.md"],
        repo_root=tmp_path,
    ) == 0
    assert captured["goal"] == "Review the CLI boundary"
    assert captured["context_files"] == (Path("context.md"), Path("context.md"))
    assert captured["repo_root"] == tmp_path


def test_cli_preflight_is_read_only_and_never_dispatches_controller(monkeypatch, tmp_path, capsys):
    import sys

    from scripts.pi_improvement import cli, validation
    from tests.unit.pi_improvement_testkit import make_git_repo

    repo = make_git_repo(tmp_path)
    extension = repo / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text("// trusted fixture\n", encoding="utf-8")
    validation_script = extension.with_name("validation.py")
    validation_script.write_text("# test-only validator fixture\n", encoding="utf-8")
    fake_sandbox = tmp_path / "sandbox-exec"
    fake_sandbox.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_sandbox.chmod(0o755)
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", fake_sandbox)
    before = subprocess.run(("git", "status", "--porcelain"), cwd=repo, text=True, capture_output=True, check=True).stdout

    class Dependencies:
        def resolve_pi_cli(self):
            return Path(sys.executable)

    dependencies = Dependencies()
    monkeypatch.setattr(cli, "create_default_dependencies", lambda: dependencies)
    monkeypatch.setattr(cli, "run_improvement_loop", lambda *args: pytest.fail("preflight invoked controller"))

    assert cli.main(["--preflight", "--base-ref", "main", "--run-id", "preflight-check"], repo_root=repo) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["preflight"] is True
    assert output["ok"] is True
    checks = {item["name"]: item for item in output["checks"]}
    assert set(checks) == {
        "git", "git_repository", "base_ref", "python", "node", "sandbox_exec", "trusted_extension",
        "validation_script", "pi_cli_version", "run_target", "main_worktree_status",
    }
    assert all(item["ok"] for item in checks.values())
    assert checks["run_target"]["branch"] == "agent/pi-improvement-preflight-check"
    assert checks["run_target"]["worktree"].endswith(".worktrees/pi-improvement-preflight-check")
    assert checks["run_target"]["report_path"].endswith(".worktrees/pi-improvement-preflight-check-REPORT.md")
    assert checks["main_worktree_status"]["dirty"] is True
    assert checks["main_worktree_status"]["untracked_change_count"] == 2
    assert "pi_tools.ts" not in json.dumps(checks["main_worktree_status"])
    assert not (repo / ".worktrees").exists()
    after = subprocess.run(("git", "status", "--porcelain"), cwd=repo, text=True, capture_output=True, check=True).stdout
    assert after == before


def test_cli_preflight_fails_closed_when_run_target_already_exists(monkeypatch, tmp_path, capsys):
    import sys

    from scripts.pi_improvement import cli, validation
    from tests.unit.pi_improvement_testkit import make_git_repo

    repo = make_git_repo(tmp_path)
    extension = repo / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text("// trusted fixture\n", encoding="utf-8")
    (extension.parent / "validation.py").write_text("# validator fixture\n", encoding="utf-8")
    fake_sandbox = tmp_path / "sandbox-exec"
    fake_sandbox.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_sandbox.chmod(0o755)
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", fake_sandbox)

    class Dependencies:
        def resolve_pi_cli(self):
            return Path(sys.executable)

    target = repo / ".worktrees" / "pi-improvement-preflight-collision"
    target.parent.mkdir()
    target.mkdir()
    (target.parent / "pi-improvement-preflight-collision-REPORT.md").write_text("preserve", encoding="utf-8")
    subprocess.run(("git", "branch", "agent/pi-improvement-preflight-collision"), cwd=repo, check=True, capture_output=True)
    monkeypatch.setattr(cli, "create_default_dependencies", lambda: Dependencies())

    assert cli.main(["--preflight", "--run-id", "preflight-collision"], repo_root=repo) == 1
    output = json.loads(capsys.readouterr().out)
    check = next(item for item in output["checks"] if item["name"] == "run_target")
    assert check["ok"] is False
    assert set(check["conflicts"]) == {"worktree_exists", "branch_exists", "report_exists"}
    assert (target.parent / "pi-improvement-preflight-collision-REPORT.md").read_text(encoding="utf-8") == "preserve"


def test_cli_preflight_fails_closed_when_pi_cli_is_unavailable(monkeypatch, tmp_path, capsys):
    from scripts.pi_improvement import cli, validation
    from tests.unit.pi_improvement_testkit import make_git_repo

    repo = make_git_repo(tmp_path)
    extension = repo / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text("// trusted fixture\n", encoding="utf-8")
    fake_sandbox = tmp_path / "sandbox-exec"
    fake_sandbox.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    fake_sandbox.chmod(0o755)
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", fake_sandbox)

    class Dependencies:
        def resolve_pi_cli(self):
            raise RuntimeError("not installed")

    monkeypatch.setattr(cli, "create_default_dependencies", lambda: Dependencies())
    monkeypatch.setattr(cli, "run_improvement_loop", lambda *args: pytest.fail("failed preflight invoked controller"))

    assert cli.main(["--preflight"], repo_root=repo) == 1
    output = json.loads(capsys.readouterr().out)
    assert output["ok"] is False
    assert next(item for item in output["checks"] if item["name"] == "pi_cli_version")["ok"] is False
    assert not (repo / ".worktrees").exists()


def test_cli_preflight_fails_closed_when_sandbox_executable_is_missing(monkeypatch, tmp_path, capsys):
    import sys

    from scripts.pi_improvement import cli, validation
    from tests.unit.pi_improvement_testkit import make_git_repo

    repo = make_git_repo(tmp_path)
    extension = repo / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text("// trusted fixture\n", encoding="utf-8")
    monkeypatch.setattr(validation, "SANDBOX_EXECUTABLE", tmp_path / "missing-sandbox-exec")

    class Dependencies:
        def resolve_pi_cli(self):
            return Path(sys.executable)

    monkeypatch.setattr(cli, "create_default_dependencies", lambda: Dependencies())
    monkeypatch.setattr(cli, "run_improvement_loop", lambda *args: pytest.fail("failed preflight invoked controller"))

    assert cli.main(["--preflight"], repo_root=repo) == 1
    output = json.loads(capsys.readouterr().out)
    assert next(item for item in output["checks"] if item["name"] == "sandbox_exec")["ok"] is False
    assert next(item for item in output["checks"] if item["name"] == "pi_cli_version")["ok"] is True
    assert not (repo / ".worktrees").exists()


def test_cli_runs_bounded_controller_end_to_end_with_fake_pi_dependencies(tmp_path, capsys):
    from scripts.pi_improvement import cli
    from tests.unit.pi_improvement_testkit import FakeLoopDependencies, commit_all, improved_report, make_git_repo, passed

    repo = make_git_repo(tmp_path)
    extension = repo / "scripts" / "pi_improvement" / "pi_tools.ts"
    extension.parent.mkdir(parents=True)
    extension.write_text("// test-only extension fixture\n", encoding="utf-8")
    commit_all(repo)
    dependencies = FakeLoopDependencies(repo, [improved_report(1)], [passed()])

    assert cli.main(
        ["--goal", "Review a CLI boundary safely", "--max-rounds", "1", "--run-id", "cli-e2e"],
        repo_root=repo,
        dependencies=dependencies,
    ) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["run_id"] == "cli-e2e"
    assert output["branch"] == "agent/pi-improvement-cli-e2e"
    assert output["stop_reason"] == "max_rounds"
    assert len(output["commits"]) == 1
    assert Path(output["report_path"]).is_file()
    assert dependencies.pi_invocations == 1
    assert dependencies.validation_invocations == 1
