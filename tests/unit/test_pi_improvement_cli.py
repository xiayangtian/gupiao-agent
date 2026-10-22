from pathlib import Path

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


def test_max_rounds_is_clamped_to_one_through_five():
    parser = _build_parser()
    with pytest.raises(SystemExit) as exc_info:
        parser.parse_args(["--goal", "目标", "--max-rounds", "6"])
    assert exc_info.value.code == 2
    assert parser.parse_args(["--goal", "目标"]).max_rounds == 5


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
    with pytest.raises(ValueError):
        RunConfig(goal="目标", base_ref="main", max_rounds=6)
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
