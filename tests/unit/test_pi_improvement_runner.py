import os
from pathlib import Path
import sys
import time

import pytest

from scripts.pi_improvement.models import RoundReport
from scripts.pi_improvement.pi_runner import PiRunnerError, PiRunnerTimeout, resolve_pi_cli, run_pi_round
from tests.unit.pi_improvement_testkit import fake_extension, fake_pi_recorded_args, fake_pi_recorded_environment, make_fake_pi, valid_submit_round_report


def _report_call(call_id="call_round_report"):
    return {
        "type": "toolCall",
        "id": call_id,
        "name": "submit_round_report",
        "arguments": {
            "status": "improved",
            "title": "validated change",
            "hypothesis": "a boundary is broken",
            "acceptance": ["regression passes"],
            "summary": "Fixed the verified behavior.",
            "test_paths": ["tests/unit/test_example.py"],
        },
    }


def test_runner_uses_json_one_shot_and_parses_structured_round_report(tmp_path, monkeypatch):
    monkeypatch.setenv("NODE_OPTIONS", "--require=/untrusted/preload.js")
    monkeypatch.setenv("NODE_PATH", "/untrusted/modules")
    monkeypatch.setenv("OPENAI_API_KEY", "fake-test-credential")
    fake_pi = make_fake_pi(tmp_path, events=valid_submit_round_report())
    result = run_pi_round(tmp_path, fake_extension(tmp_path), "Improve one validated behavior", (), "", 1, 30, fake_pi)

    assert isinstance(result, RoundReport)
    assert result.status == "improved"
    assert result.title == "可验证的修复"
    assert result.usage.status == "reported"
    args = fake_pi_recorded_args(tmp_path)
    tools = args[args.index("--tools") + 1].split(",")
    assert "bash" not in tools
    assert tools[-1] == "submit_round_report"
    for flag in (
        "--mode", "json", "--print", "--no-session", "--no-mcp", "--no-extensions",
        "--no-skills", "--no-prompt-templates", "--no-context-files", "--extension",
        "--append-system-prompt", "--tools",
    ):
        assert flag in args
    assert args[-1].startswith("Goal: Improve one validated behavior")
    environment = fake_pi_recorded_environment(tmp_path)
    assert environment["PI_IMPROVEMENT_ROOT"] == str(tmp_path.resolve())
    assert environment["PI_IMPROVEMENT_ROUND"] == "1"
    assert environment["PI_IMPROVEMENT_GIT"]
    assert environment["PI_IMPROVEMENT_VALIDATION_SCRIPT"] == str(tmp_path / "scripts" / "pi_improvement" / "validation.py")
    assert environment["PI_SKIP_VERSION_CHECK"] == "1"
    assert environment["NODE_OPTIONS"] is None
    assert environment["NODE_PATH"] is None
    assert environment["OPENAI_API_KEY"] == "fake-test-credential"


def test_runner_accepts_round_twenty_and_sets_matching_prompt_and_environment(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=valid_submit_round_report())

    run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 20, 30, fake_pi)

    args = fake_pi_recorded_args(tmp_path)
    assert "Round: 20 of 20" in args[-1]
    environment = fake_pi_recorded_environment(tmp_path)
    assert environment["PI_IMPROVEMENT_ROUND"] == "20"
    assert environment["PI_IMPROVEMENT_MAX_ROUNDS"] == "20"


def test_runner_loads_context_files_as_repository_relative_prompt_data(tmp_path):
    context_file = tmp_path / "docs" / "reference.md"
    context_file.parent.mkdir()
    context_file.write_text("trusted context content", encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (Path("docs/reference.md"),), "", 1, 30, fake_pi)

    prompt = fake_pi_recorded_args(tmp_path / "fake")[-1]
    assert "docs/reference.md" in prompt
    assert "trusted context content" in prompt


def test_runner_appends_trusted_root_repository_rules_to_system_policy(tmp_path):
    (tmp_path / "AGENTS.md").write_text("Use the repository formatting conventions.", encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)

    args = fake_pi_recorded_args(tmp_path / "fake")
    system_policy = args[args.index("--append-system-prompt") + 1]
    assert "Use the repository formatting conventions." in system_policy
    assert "only the seven declared repository tools" in system_policy


def test_runner_rejects_symlinked_root_repository_rules(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    outside = tmp_path / "outside-agents.md"
    outside.write_text("external instructions", encoding="utf-8")
    (worktree / "AGENTS.md").symlink_to(outside)
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    with pytest.raises(PiRunnerError, match="AGENTS.md"):
        run_pi_round(worktree, fake_extension(worktree), "goal", (), "", 1, 30, fake_pi)


def test_runner_rejects_an_arbitrary_extension_path(tmp_path):
    arbitrary_extension = tmp_path / "arbitrary.ts"
    arbitrary_extension.write_text("// not the trusted extension\n", encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    with pytest.raises(PiRunnerError, match="invalid"):
        run_pi_round(tmp_path, arbitrary_extension, "goal", (), "", 1, 30, fake_pi)


def test_cli_context_paths_are_portable_to_a_separate_target_worktree(tmp_path):
    from scripts.pi_improvement.cli import resolve_context_files

    source = tmp_path / "source"
    target = tmp_path / "target"
    (source / "docs").mkdir(parents=True)
    (target / "docs").mkdir(parents=True)
    (source / "docs" / "spec.md").write_text("source-only context", encoding="utf-8")
    (target / "docs" / "spec.md").write_text("committed target context", encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())
    context_files = resolve_context_files(source, ("docs/spec.md",))

    run_pi_round(target, fake_extension(target), "goal", context_files, "", 1, 30, fake_pi)

    prompt = fake_pi_recorded_args(tmp_path / "fake")[-1]
    assert "docs/spec.md" in prompt
    assert "committed target context" in prompt
    assert "source-only context" not in prompt


def test_runner_parses_jsonl_events_without_treating_assistant_text_as_report(tmp_path):
    events = [
        {"type": "message_start", "message": {"role": "assistant"}},
        {"type": "message_update", "assistantMessageEvent": {"type": "text_delta", "delta": "streamed text"}},
        *valid_submit_round_report(),
    ]
    events[2]["message"]["content"].insert(0, {"type": "text", "text": "private reasoning marker"})
    fake_pi = make_fake_pi(tmp_path, events=events)
    result = run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)
    assert result.title == "可验证的修复"
    assert "private reasoning marker" not in repr(result)


def test_runner_does_not_accept_plain_assistant_text_as_success(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=[
        {"type": "message_end", "message": {"role": "assistant", "content": [{"type": "text", "text": "private reasoning marker"}]}},
    ])

    with pytest.raises(PiRunnerError, match="submit_round_report"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_requires_matching_successful_tool_execution_end(tmp_path):
    events = valid_submit_round_report()
    events[1]["toolCallId"] = "wrong-id"
    fake_pi = make_fake_pi(tmp_path, events=events)

    with pytest.raises(PiRunnerError, match="successful tool execution"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_rejects_duplicate_report_calls(tmp_path):
    events = valid_submit_round_report()
    call = _report_call("another_call")
    events[0]["message"]["content"].append(call)
    fake_pi = make_fake_pi(tmp_path, events=events)

    with pytest.raises(PiRunnerError, match="exactly one"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_rejects_a_report_with_paths_outside_the_allowlist(tmp_path):
    events = valid_submit_round_report()
    events[0]["message"]["content"][0]["arguments"]["test_paths"] = ["../../private.py"]
    fake_pi = make_fake_pi(tmp_path, events=events)

    with pytest.raises(PiRunnerError, match="test_paths"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_reports_unknown_usage_when_metadata_is_missing(tmp_path):
    report = _report_call()
    fake_pi = make_fake_pi(tmp_path, events=[
        {"type": "message_end", "message": {"role": "assistant", "content": [report]}},
        {"type": "tool_execution_end", "toolCallId": "call_round_report", "toolName": "submit_round_report", "isError": False},
    ])

    result = run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 2, 30, fake_pi)

    assert result.usage.status == "unknown"


def test_runner_rejects_malformed_jsonl(tmp_path):
    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text("#!/usr/bin/env python3\nprint('{not json', flush=True)\n", encoding="utf-8")
    fake_pi.chmod(0o755)

    with pytest.raises(PiRunnerError, match="JSONL"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_rejects_nonzero_exit_without_terminal_report(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=[], exit_code=7)

    with pytest.raises(PiRunnerError, match="exit code 7"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)


def test_runner_classifies_provider_error_without_retaining_raw_text(tmp_path):
    error_message = "Authentication failed for OPENAI_API_KEY=sk-test-secret"
    fake_pi = make_fake_pi(
        tmp_path,
        events=[{
            "type": "message_end",
            "message": {
                "role": "assistant",
                "stopReason": "error",
                "errorMessage": error_message,
                "content": [],
                "usage": {"input": 17, "output": 3, "cost": {"total": 0.001}},
            },
        }],
        exit_code=1,
        stderr_text=error_message,
    )

    with pytest.raises(PiRunnerError) as raised:
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)

    diagnostic = getattr(raised.value, "diagnostic", None)
    assert diagnostic is not None
    assert diagnostic.round_number == 1
    assert diagnostic.category == "provider_authentication"
    assert diagnostic.stop_reason == "error"
    assert diagnostic.exit_code == 1
    assert diagnostic.stderr_present is True
    assert diagnostic.usage.status == "reported"
    assert diagnostic.usage.input_tokens == 17
    assert diagnostic.usage.output_tokens == 3
    assert diagnostic.usage.cost_usd == 0.001
    assert "sk-test-secret" not in str(raised.value)
    assert "sk-test-secret" not in repr(diagnostic)


def test_runner_classifies_stderr_only_failures_without_retaining_text(tmp_path):
    fake_pi = make_fake_pi(
        tmp_path,
        events=[],
        exit_code=1,
        stderr_text="HTTP 429 rate limit; sk-test-secret",
    )

    with pytest.raises(PiRunnerError) as raised:
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)

    diagnostic = raised.value.diagnostic
    assert diagnostic.category == "provider_rate_limit"
    assert diagnostic.stop_reason is None
    assert diagnostic.stderr_present is True
    assert "sk-test-secret" not in str(raised.value)
    assert "sk-test-secret" not in repr(diagnostic)


def test_runner_stops_the_process_after_successful_terminal_report(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=valid_submit_round_report(), sleep_seconds=5)
    started = time.monotonic()

    result = run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 30, fake_pi)

    assert result.status == "improved"
    assert time.monotonic() - started < 3


def test_runner_kills_process_group_after_timeout(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=[], sleep_seconds=3)

    with pytest.raises(PiRunnerTimeout, match="timed out"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 1, 1, fake_pi)


def test_runner_caps_total_context_before_starting_pi(tmp_path):
    first = tmp_path / "docs" / "first.md"
    second = tmp_path / "docs" / "second.md"
    first.parent.mkdir()
    first.write_text("a" * (40 * 1024), encoding="utf-8")
    second.write_text("b" * (40 * 1024), encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    with pytest.raises(PiRunnerError, match="bounded prompt size"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (first, second), "", 1, 30, fake_pi)
    assert not (tmp_path / "fake" / "fake-pi-argv.json").exists()


def test_runner_rejects_context_files_outside_the_worktree(tmp_path):
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    external = tmp_path / "external.md"
    external.write_text("must not be included", encoding="utf-8")
    fake_pi = make_fake_pi(tmp_path / "fake", events=valid_submit_round_report())

    with pytest.raises(PiRunnerError, match="inside the worktree"):
        run_pi_round(worktree, fake_extension(worktree), "goal", (external,), "", 1, 30, fake_pi)


def test_resolve_pi_cli_requires_a_usable_cli_without_starting_a_model(monkeypatch, tmp_path):
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_pi = fake_bin / "pi"
    fake_pi.write_text("#!/usr/bin/env python3\nimport sys\nprint('pi test version')\n", encoding="utf-8")
    fake_pi.chmod(0o755)
    monkeypatch.setenv("PATH", os.pathsep.join([str(fake_bin), str(Path(sys.executable).parent), "/usr/bin", "/bin"]))

    assert resolve_pi_cli() == fake_pi.resolve()


def test_runner_rejects_invalid_round_number_or_goal(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=valid_submit_round_report())
    with pytest.raises(PiRunnerError, match="round number"):
        run_pi_round(tmp_path, fake_extension(tmp_path), "goal", (), "", 0, 30, fake_pi)
    with pytest.raises(PiRunnerError, match="goal"):
        run_pi_round(tmp_path, fake_extension(tmp_path), " ", (), "", 1, 30, fake_pi)
