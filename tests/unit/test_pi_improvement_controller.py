from dataclasses import replace
import pytest

from scripts.pi_improvement.controller import LoopDependencies, run_improvement_loop
from scripts.pi_improvement.models import PiFailureDiagnostic, UsageRecord, ValidationResult
from scripts.pi_improvement.pi_runner import PiRunnerError, PiRunnerTimeout
from scripts.pi_improvement.reporting import render_report
from tests.unit.pi_improvement_testkit import (
    config,
    improved_report,
    make_fake_dependencies,
    passed,
    success_report,
)


def _failed(exit_code=1, output="tests failed"):
    return ValidationResult(
        passed=False,
        command=("sandbox-exec", "<restricted-profile>", "python", "-m", "pytest", "-q"),
        exit_code=exit_code,
        output=output,
    )


def _no_issue_report():
    return replace(improved_report(0), status="no_issue", acceptance=(), test_paths=())


def _extension_error(round_number=1, input_tokens=11):
    usage = UsageRecord(input_tokens, 3, 0.01, "reported")
    return PiFailureDiagnostic(round_number, "extension_error", "error", 1, True, usage)


def test_controller_commits_only_verified_rounds_and_stops_after_five(tmp_path):
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        pi_reports=[improved_report(index) for index in range(6)],
        validation_results=[passed() for _ in range(6)],
    )

    report = run_improvement_loop(config(max_rounds=5), repo, dependencies)

    assert len(report.rounds) == 5
    assert len(report.commits) == 5
    assert dependencies.pi_invocations == 5
    assert dependencies.validation_invocations == 5
    assert dependencies.commit_count == 5
    assert dependencies.events.count("commit") == 5
    assert report.stop_reason == "max_rounds"
    assert report.report_path.is_file()
    assert report.report_path.parent == dependencies.worktree.parent
    report_text = report.report_path.read_text(encoding="utf-8")
    assert "Goal: 目标" in report_text
    assert "Usage (round response): unknown" in report_text
    assert "Call 1: unknown" in report_text
    assert "fixture-change.txt" in report_text
    assert "tests/unit/test_example.py" in report_text
    assert "Raw test output is intentionally omitted." in report_text
    assert dependencies.worktree.is_dir()


def test_controller_runs_twenty_rounds_with_at_most_one_repair_each(tmp_path):
    pi_reports = [
        improved_report(index)
        for round_number in range(1, 21)
        for index in (round_number * 2 - 1, round_number * 2)
    ]
    validation_results = [result for _ in range(20) for result in (_failed(), passed())]
    repo, dependencies = make_fake_dependencies(tmp_path, pi_reports, validation_results)

    report = run_improvement_loop(config(), repo, dependencies)

    assert len(report.rounds) == 20
    assert len(report.commits) == 20
    assert dependencies.pi_invocations == 40
    assert dependencies.validation_invocations == 40
    assert [call["round_number"] for call in dependencies.round_calls] == [
        round_number for round_number in range(1, 21) for _ in range(2)
    ]
    assert report.stop_reason == "max_rounds"


def test_controller_stops_without_validation_or_commit_when_no_issue_exists(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [_no_issue_report()], [])

    report = run_improvement_loop(config(), repo, dependencies)

    assert report.stop_reason == "no_issue"
    assert len(report.rounds) == 1
    assert dependencies.pi_invocations == 1
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0
    assert report.report_path.is_file()


def test_controller_retries_a_failed_validation_once_with_same_acceptance(tmp_path):
    first_failure = _failed(output="OPENAI_API_KEY=sk-test-secret: assertion failed")
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        [improved_report(1), replace(improved_report(2), test_paths=("tests/unit/test_repair.py",))],
        [first_failure, passed()],
    )

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "max_rounds"
    assert len(report.rounds) == 1
    assert report.rounds[0].title == "可验证的改进 2"
    assert [usage.status for usage in report.pi_usage] == ["unknown", "unknown"]
    assert len(report.commits) == 1
    assert dependencies.pi_invocations == 2
    assert dependencies.validation_invocations == 2
    assert dependencies.validation_calls == [
        ("tests/unit/test_example.py",),
        ("tests/unit/test_example.py", "tests/unit/test_repair.py"),
    ]
    assert [call["round_number"] for call in dependencies.round_calls] == [1, 1]
    retry_prompt = dependencies.round_calls[1]["previous_result"]
    assert "验收" in retry_prompt
    assert "验证退出码：1" in retry_prompt
    assert "sk-test-secret" not in retry_prompt
    assert dependencies.events.index("validate") < dependencies.events.index("commit")


def test_controller_stops_after_second_validation_failure_without_commit(tmp_path):
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        [improved_report(1), improved_report(2)],
        [_failed(), _failed()],
    )

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "validation_failed"
    assert len(report.rounds) == 1
    assert report.rounds[0].title == "可验证的改进 2"
    assert report.commits == ()
    assert dependencies.pi_invocations == 2
    assert dependencies.validation_invocations == 2
    assert dependencies.commit_count == 0


def test_controller_retries_extension_error_once_and_continues_the_loop(tmp_path):
    repo, dependencies = make_fake_dependencies(
        tmp_path, [improved_report(1), improved_report(2)], [passed(), passed()]
    )
    diagnostic = _extension_error()
    run_fake_round = dependencies.run_pi_round
    attempts = []

    def fail_once_then_report(*args):
        attempts.append(args)
        if len(attempts) == 1:
            (args[0] / "partial-attempt.txt").write_text("kept for retry inspection", encoding="utf-8")
            raise PiRunnerError("unretained extension detail", diagnostic=diagnostic)
        if len(attempts) == 2:
            assert args[5] == 1
            assert "extension_error" in args[4]
            assert "自动重试" in args[4]
            assert (args[0] / "partial-attempt.txt").is_file()
        return run_fake_round(*args)

    dependencies.run_pi_round = fail_once_then_report

    report = run_improvement_loop(config(max_rounds=2), repo, dependencies)

    assert len(attempts) == 3
    assert [attempt[5] for attempt in attempts] == [1, 1, 2]
    assert report.stop_reason == "max_rounds"
    assert len(report.rounds) == 2
    assert report.pi_failures == (diagnostic,)
    assert report.pi_usage == (diagnostic.usage, report.rounds[0].usage, report.rounds[1].usage)
    assert len(report.commits) == 2
    assert dependencies.validation_invocations == 2
    assert dependencies.commit_count == 2
    report_text = report.report_path.read_text(encoding="utf-8")
    assert "Call 1: input tokens=11" in report_text
    assert "Retry policy: extension_error receives at most one automatic retry per round" in report_text
    assert "unretained extension detail" not in report_text


def test_controller_stops_after_one_extension_error_retry_also_fails(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])
    diagnostics = (_extension_error(input_tokens=11), _extension_error(input_tokens=17))
    attempts = []

    def always_fail(*args):
        attempts.append(args)
        raise PiRunnerError("unretained extension detail", diagnostic=diagnostics[len(attempts) - 1])

    dependencies.run_pi_round = always_fail

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert len(attempts) == 2
    assert [attempt[5] for attempt in attempts] == [1, 1]
    assert report.stop_reason == "pi_error"
    assert report.rounds == ()
    assert report.pi_failures == diagnostics
    assert report.pi_usage == tuple(diagnostic.usage for diagnostic in diagnostics)
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0
    assert report.uncommitted_paths == ()


def test_controller_does_not_retry_extension_error_after_protected_change(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])
    diagnostic = _extension_error()
    attempts = []

    def fail_after_protected_change(*args):
        attempts.append(args)
        protected = args[0] / "scripts" / "pi_improvement" / "controller.py"
        protected.parent.mkdir(parents=True, exist_ok=True)
        protected.write_text("must not be retried", encoding="utf-8")
        raise PiRunnerError("unretained extension detail", diagnostic=diagnostic)

    dependencies.run_pi_round = fail_after_protected_change

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert len(attempts) == 1
    assert report.stop_reason == "protected_path_change"
    assert report.pi_failures == (diagnostic,)
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0


def test_controller_retries_extension_error_during_validation_repair(tmp_path):
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        [improved_report(1), improved_report(2)],
        [_failed(), passed()],
    )
    diagnostic = _extension_error()
    run_fake_round = dependencies.run_pi_round
    attempts = []

    def fail_during_repair(*args):
        attempts.append(args)
        if len(attempts) == 2:
            raise PiRunnerError("unretained extension detail", diagnostic=diagnostic)
        return run_fake_round(*args)

    dependencies.run_pi_round = fail_during_repair

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert len(attempts) == 3
    assert [attempt[5] for attempt in attempts] == [1, 1, 1]
    assert report.stop_reason == "max_rounds"
    assert report.rounds[0].title == "可验证的改进 2"
    assert report.pi_failures == (diagnostic,)
    assert len(report.pi_usage) == 3
    assert dependencies.validation_invocations == 2
    assert dependencies.commit_count == 1


def test_controller_stops_if_repair_changes_original_acceptance_criteria(tmp_path):
    changed_acceptance = replace(improved_report(2), acceptance=("完全不同的目标",))
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        [improved_report(1), changed_acceptance],
        [_failed()],
    )

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "retry_acceptance_changed"
    assert report.commits == ()
    assert dependencies.pi_invocations == 2
    assert dependencies.validation_invocations == 1
    assert dependencies.commit_count == 0


def test_controller_stops_when_improved_report_has_no_diff(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [improved_report(1)], [passed()])
    dependencies.run_pi_round = lambda *args: improved_report(1)

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "empty_diff"
    assert report.commits == ()
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0


def test_controller_blocks_protected_changes_before_running_validation(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [improved_report(1)], [passed()])
    run_fake_round = dependencies.run_pi_round

    def add_protected_change(worktree, extension, goal, context_files, previous_result, round_number, timeout, pi_executable):
        report = run_fake_round(worktree, extension, goal, context_files, previous_result, round_number, timeout, pi_executable)
        protected = worktree / "scripts" / "pi_improvement" / "controller.py"
        protected.parent.mkdir(parents=True, exist_ok=True)
        protected.write_text("must not be validated or committed", encoding="utf-8")
        return report

    dependencies.run_pi_round = add_protected_change

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "protected_path_change"
    assert report.commits == ()
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0
    assert dependencies.worktree.joinpath("scripts/pi_improvement/controller.py").exists()


def test_controller_blocks_protected_changes_created_during_validation(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [improved_report(1)], [passed()])
    run_validation = dependencies.run_allowed_validation

    def validation_with_protected_change(worktree, test_paths):
        result = run_validation(worktree, test_paths)
        protected = worktree / "scripts" / "pi_improvement" / "controller.py"
        protected.parent.mkdir(parents=True, exist_ok=True)
        protected.write_text("test attempted to alter controller", encoding="utf-8")
        return result

    dependencies.run_allowed_validation = validation_with_protected_change

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "protected_path_change"
    assert report.commits == ()
    assert dependencies.pi_invocations == 1
    assert dependencies.commit_count == 0
    assert report.report_path.is_file()
    assert report.report_path.parent == dependencies.worktree.parent


def test_controller_stops_on_pi_timeout_and_preserves_worktree(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])

    def timeout(*args):
        (args[0] / "partial-change.txt").write_text("uncommitted timeout fixture", encoding="utf-8")
        raise PiRunnerTimeout("bounded fake timeout")

    dependencies.run_pi_round = timeout
    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "pi_timeout"
    assert report.commits == ()
    assert report.report_path.is_file()
    assert report.uncommitted_paths == ("partial-change.txt",)
    assert dependencies.worktree.is_dir()


def test_controller_does_not_retry_when_validation_is_blocked(tmp_path):
    blocked = _failed(exit_code=126, output="blocked: sandbox-exec unavailable")
    repo, dependencies = make_fake_dependencies(tmp_path, [improved_report(1)], [blocked])

    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "validation_blocked"
    assert dependencies.pi_invocations == 1
    assert dependencies.validation_invocations == 1
    assert dependencies.commit_count == 0


def test_controller_stops_on_blocked_or_invalid_round_reports(tmp_path):
    blocked = replace(improved_report(1), status="blocked", acceptance=(), test_paths=())
    repo, dependencies = make_fake_dependencies(tmp_path / "blocked", [blocked], [])

    blocked_run = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert blocked_run.stop_reason == "pi_blocked"
    assert dependencies.validation_invocations == 0
    assert dependencies.commit_count == 0

    invalid = replace(improved_report(1), acceptance=())
    invalid_repo, invalid_dependencies = make_fake_dependencies(tmp_path / "invalid", [invalid], [])

    invalid_run = run_improvement_loop(config(max_rounds=1), invalid_repo, invalid_dependencies)

    assert invalid_run.stop_reason == "invalid_report"
    assert invalid_dependencies.validation_invocations == 0
    assert invalid_dependencies.commit_count == 0


def test_controller_stops_on_pi_protocol_error_and_preserves_report(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])

    def protocol_error(*args):
        raise PiRunnerError("fake malformed JSONL")

    dependencies.run_pi_round = protocol_error
    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "pi_error"
    assert report.rounds == ()
    assert report.report_path.is_file()
    assert dependencies.worktree.is_dir()


def test_pi_failure_diagnostic_rejects_untrusted_categories():
    with pytest.raises(ValueError, match="allowlisted"):
        PiFailureDiagnostic(1, "raw-provider-error", None, 1, True)


def test_controller_includes_only_allowlisted_pi_failure_diagnostic_in_report(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])
    diagnostic = PiFailureDiagnostic(
        round_number=1,
        category="provider_authentication",
        stop_reason="error",
        exit_code=1,
        stderr_present=True,
        usage=UsageRecord(11, 3, 0.01, "reported"),
    )

    def fail_with_safe_diagnostic(*args):
        raise PiRunnerError("provider failure", diagnostic=diagnostic)

    dependencies.run_pi_round = fail_with_safe_diagnostic
    report = run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert report.stop_reason == "pi_error"
    assert report.pi_failures == (diagnostic,)
    assert report.pi_usage == (diagnostic.usage,)
    report_text = report.report_path.read_text(encoding="utf-8")
    assert "provider_authentication" in report_text
    assert "stop_reason=error" in report_text
    assert "stderr_present=yes" in report_text
    assert "input tokens=11" in report_text
    assert "cost USD=0.01" in report_text
    assert "Authentication failed" not in report_text
    assert "provider failure" not in report_text


def test_controller_does_not_overwrite_an_existing_sidecar_report(tmp_path):
    repo, dependencies = make_fake_dependencies(tmp_path, [], [])
    existing_report = repo / ".worktrees" / "pi-improvement-test-run-1-REPORT.md"
    existing_report.parent.mkdir()
    existing_report.write_text("user file to preserve", encoding="utf-8")

    with pytest.raises(RuntimeError, match="report path already exists"):
        run_improvement_loop(config(max_rounds=1), repo, dependencies)

    assert existing_report.read_text(encoding="utf-8") == "user file to preserve"
    assert dependencies.pi_invocations == 0


def test_reporting_redacts_secrets_and_excludes_validation_transcripts():
    report = success_report()
    leaked_round = replace(
        report.rounds[0],
        summary='修复使用 sk-test-secret; {"OPENAI_API_KEY": "not-a-prefix-secret"}',
    )
    report = replace(report, rounds=(leaked_round,))
    validation = _failed(output="OPENAI_API_KEY=sk-test-secret\nfull test transcript")

    rendered = render_report(report, [validation])

    assert "sk-test-secret" not in rendered
    assert "not-a-prefix-secret" not in rendered
    assert "OPENAI_API_KEY" not in rendered
    assert "full test transcript" not in rendered
    assert "Usage" in rendered
    assert "unknown" in rendered


def test_dependency_contract_is_a_frozen_dataclass():
    assert LoopDependencies.__dataclass_params__.frozen is True


def test_default_dependencies_are_assembled_lazily_without_resolving_pi():
    from scripts.pi_improvement.cli import create_default_dependencies

    dependencies = create_default_dependencies()

    assert isinstance(dependencies, LoopDependencies)
    assert callable(dependencies.resolve_pi_cli)
    assert callable(dependencies.run_pi_round)
