"""Bounded state machine for isolated, verified Pi improvement rounds."""

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Callable, Sequence

from .models import (
    MAX_ROUNDS,
    RUN_ID_PATTERN,
    PiFailureDiagnostic,
    RoundReport,
    RunConfig,
    RunReport,
    UsageRecord,
    ValidationResult,
)
from .pi_runner import MAX_PREVIOUS_RESULT_CHARS, PiRunnerError, PiRunnerTimeout
from .reporting import redact_sensitive_text, render_report, write_report
from .validation import validate_test_paths
from .worktree import assert_worktree_isolated, validate_changed_paths

_TEST_PATH_PATTERN = re.compile(r"tests/unit/test_[A-Za-z0-9_]+\.py")
_MAX_TITLE_CHARS = 200
_MAX_HYPOTHESIS_CHARS = 1_000
_MAX_SUMMARY_CHARS = 3_000
_MAX_ACCEPTANCE_ITEMS = 12
_MAX_TEST_PATHS = 20
_MAX_ACCEPTANCE_CHARS = 500


@dataclass(frozen=True)
class LoopDependencies:
    resolve_pi_cli: Callable[[], Path]
    create_worktree: Callable[[Path, str, str], tuple[str, Path]]
    run_pi_round: Callable[[Path, Path, str, Sequence[Path], str, int, int, Path], RoundReport]
    run_allowed_validation: Callable[[Path, Sequence[str]], ValidationResult]
    commit_round: Callable[[Path, int, str], str]
    make_run_id: Callable[[], str]


def _validate_round_report(report: object) -> RoundReport:
    if not isinstance(report, RoundReport):
        raise ValueError("Pi did not return a structured round report")
    if report.status not in {"improved", "no_issue", "blocked"}:
        raise ValueError("Pi round report has an unsupported status")
    for name, value, limit in (
        ("title", report.title, _MAX_TITLE_CHARS),
        ("hypothesis", report.hypothesis, _MAX_HYPOTHESIS_CHARS),
        ("summary", report.summary, _MAX_SUMMARY_CHARS),
    ):
        if not isinstance(value, str) or not value.strip() or "\x00" in value or len(value) > limit:
            raise ValueError(f"Pi round report has an invalid {name}")
    if not isinstance(report.acceptance, tuple) or len(report.acceptance) > _MAX_ACCEPTANCE_ITEMS:
        raise ValueError("Pi round report has invalid acceptance criteria")
    if any(
        not isinstance(item, str) or not item.strip() or "\x00" in item or len(item) > _MAX_ACCEPTANCE_CHARS
        for item in report.acceptance
    ):
        raise ValueError("Pi round report has invalid acceptance criteria")
    if not isinstance(report.test_paths, tuple) or len(report.test_paths) > _MAX_TEST_PATHS:
        raise ValueError("Pi round report has invalid test paths")
    if any(not isinstance(path, str) or _TEST_PATH_PATTERN.fullmatch(path) is None for path in report.test_paths):
        raise ValueError("Pi round report has invalid test paths")
    if len(set(report.test_paths)) != len(report.test_paths):
        raise ValueError("Pi round report has duplicate test paths")
    if report.status == "improved" and (not report.acceptance or not report.test_paths):
        raise ValueError("an improved report requires acceptance criteria and tests")
    if not isinstance(report.usage, UsageRecord):
        raise ValueError("Pi round report has invalid usage metadata")
    return report


def _invoke_pi(
    dependencies: LoopDependencies,
    worktree: Path,
    extension: Path,
    config: RunConfig,
    previous_result: str,
    round_number: int,
    pi_executable: Path,
) -> tuple[RoundReport | None, str | None, PiFailureDiagnostic | None]:
    try:
        result = dependencies.run_pi_round(
            worktree,
            extension,
            config.goal,
            config.context_files,
            previous_result,
            round_number,
            config.round_timeout_seconds,
            pi_executable,
        )
    except PiRunnerTimeout as exc:
        diagnostic = exc.diagnostic or PiFailureDiagnostic(round_number, "pi_timeout", None, None, False)
        return None, "pi_timeout", diagnostic
    except Exception as exc:
        diagnostic = getattr(exc, "diagnostic", None)
        if not isinstance(diagnostic, PiFailureDiagnostic):
            category = "runner_error" if isinstance(exc, PiRunnerError) else "unknown"
            diagnostic = PiFailureDiagnostic(round_number, category, None, None, False)
        return None, "pi_error", diagnostic
    try:
        return _validate_round_report(result), None, None
    except (TypeError, ValueError):
        diagnostic = PiFailureDiagnostic(round_number, "invalid_report", None, None, False)
        return None, "invalid_report", diagnostic


def _validate_result_shape(result: object) -> ValidationResult:
    if not isinstance(result, ValidationResult):
        raise ValueError("validation tool returned an invalid result")
    if isinstance(result.exit_code, bool) or not isinstance(result.exit_code, int) or not 0 <= result.exit_code <= 255:
        raise ValueError("validation result has an invalid exit code")
    if not isinstance(result.passed, bool) or not isinstance(result.output, str):
        raise ValueError("validation result has an invalid shape")
    if not isinstance(result.command, tuple) or any(not isinstance(part, str) for part in result.command):
        raise ValueError("validation result has an invalid command")
    if result.passed != (result.exit_code == 0):
        raise ValueError("validation result status and exit code disagree")
    return result


def _run_validation(
    dependencies: LoopDependencies,
    worktree: Path,
    test_paths: Sequence[str],
) -> tuple[ValidationResult | None, str | None]:
    try:
        validate_test_paths(worktree, test_paths)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None, "invalid_report"
    try:
        result = _validate_result_shape(dependencies.run_allowed_validation(worktree, test_paths))
    except Exception:
        return None, "validation_error"
    return result, None


def _is_validation_blocked(result: ValidationResult) -> bool:
    first_line = result.output.lstrip().splitlines()[0].lower() if result.output.strip() else ""
    return first_line.startswith("blocked:") or result.exit_code in {125, 126}


def _retry_context(report: RoundReport, result: ValidationResult) -> str:
    paths = ", ".join(report.test_paths)
    failure = redact_sensitive_text(result.output)[:2_000]
    if not failure:
        failure = "No failure output was retained."
    acceptance = "\n".join(f"- {redact_sensitive_text(item)}" for item in report.acceptance)
    return (
        "上一验证未通过；本轮只允许进行一次修复。必须保持以下原验收条件完全不变：\n"
        f"{acceptance}\n"
        f"原测试路径：{paths}\n"
        f"验证退出码：{result.exit_code}\n"
        f"脱敏后的失败摘要（截断）：{failure}\n"
        "只修改当前隔离 worktree 中必要的代码/测试，不得放宽或删除验收条件。"
    )


def _extension_retry_context(previous_result: str) -> str:
    instruction = (
        "上一 Pi 调用因 extension_error 未提交结构化轮次报告。这是本改进轮唯一一次自动重试。"
        "先检查当前隔离 worktree（可能含上次留下的未验证改动）；不要重置或覆盖。"
        "继续原目标，只提交通过固定验证的改动；若无法安全继续，请报告 blocked 或 no_issue。"
    )
    safe_instruction = redact_sensitive_text(instruction)
    previous = redact_sensitive_text(previous_result.strip())
    context_budget = max(0, MAX_PREVIOUS_RESULT_CHARS - len(safe_instruction) - 2)
    if len(previous) > context_budget:
        previous = previous[-context_budget:] if context_budget else ""
    return f"{safe_instruction}\n\n{previous}"


def _success_context(report: RoundReport, commit: str) -> str:
    acceptance = "; ".join(redact_sensitive_text(item) for item in report.acceptance)
    summary = redact_sensitive_text(report.summary)
    return (
        f"上一改进轮已验证并提交（{commit}）。"
        f"标题：{redact_sensitive_text(report.title)}；摘要：{summary}；"
        f"验收条件：{acceptance}。请寻找另一个独立、可验证的问题，不要重复上一轮。"
    )


def _finish(
    config: RunConfig,
    run_id: str,
    branch: str,
    worktree: Path,
    rounds: list[RoundReport],
    stop_reason: str,
    commits: list[str],
    round_changes: list[tuple[str, ...]],
    pi_usage: list[UsageRecord],
    validation_results: list[ValidationResult],
    pi_failures: list[PiFailureDiagnostic],
) -> RunReport:
    report_path = worktree.parent / f"{worktree.name}-REPORT.md"
    pending_paths = _pending_paths(worktree)
    uncommitted_paths = None if pending_paths is None else tuple(pending_paths)
    report = RunReport(
        run_id=run_id,
        goal=config.goal,
        branch=branch,
        worktree=worktree,
        rounds=tuple(rounds),
        stop_reason=stop_reason,
        commits=tuple(commits),
        report_path=report_path,
        round_changes=tuple(round_changes),
        pi_usage=tuple(pi_usage),
        uncommitted_paths=uncommitted_paths,
        pi_failures=tuple(pi_failures),
    )
    write_report(worktree, report_path, render_report(report, validation_results))
    return report


def _pending_paths(worktree: Path) -> tuple[str, ...] | None:
    try:
        return validate_changed_paths(worktree)
    except (OSError, RuntimeError, ValueError):
        return None


def run_improvement_loop(config: RunConfig, repo_root: Path, dependencies: LoopDependencies) -> RunReport:
    if not isinstance(config, RunConfig):
        raise TypeError("config must be a RunConfig")
    required_dependencies = (
        "resolve_pi_cli",
        "create_worktree",
        "run_pi_round",
        "run_allowed_validation",
        "commit_round",
        "make_run_id",
    )
    if any(not callable(getattr(dependencies, name, None)) for name in required_dependencies):
        raise TypeError("dependencies do not satisfy the LoopDependencies contract")
    if config.max_rounds > MAX_ROUNDS:
        raise ValueError(f"max_rounds cannot exceed {MAX_ROUNDS}")

    root = Path(repo_root).resolve(strict=True)
    pi_executable = dependencies.resolve_pi_cli()
    if not isinstance(pi_executable, Path):
        raise TypeError("Pi CLI resolver must return a Path")
    run_id = config.run_id or dependencies.make_run_id()
    if not isinstance(run_id, str) or re.fullmatch(RUN_ID_PATTERN, run_id) is None:
        raise ValueError("run_id has an invalid format")

    branch, worktree_value = dependencies.create_worktree(root, config.base_ref, run_id)
    worktree = Path(worktree_value).resolve(strict=True)
    assert_worktree_isolated(worktree, branch)
    report_path = worktree.parent / f"{worktree.name}-REPORT.md"
    if report_path.exists() or report_path.is_symlink():
        raise RuntimeError("run report path already exists")

    extension = worktree / "scripts" / "pi_improvement" / "pi_tools.ts"
    rounds: list[RoundReport] = []
    commits: list[str] = []
    round_changes: list[tuple[str, ...]] = []
    pi_usage: list[UsageRecord] = []
    validation_results: list[ValidationResult] = []
    pi_failures: list[PiFailureDiagnostic] = []

    def record_round(report: RoundReport, paths: Sequence[str]) -> None:
        rounds.append(report)
        round_changes.append(tuple(paths))

    def record_pi_attempt(report: RoundReport | None, diagnostic: PiFailureDiagnostic | None) -> None:
        if diagnostic is not None:
            pi_failures.append(diagnostic)
        if report is not None:
            pi_usage.append(report.usage)
        elif diagnostic is not None:
            pi_usage.append(diagnostic.usage)
        else:
            pi_usage.append(UsageRecord(None, None, None, "unknown"))

    extension_retry_round: int | None = None

    def invoke_pi_with_recovery(
        previous_result: str, round_number: int
    ) -> tuple[RoundReport | None, str | None, PiFailureDiagnostic | None]:
        nonlocal extension_retry_round
        report, error, diagnostic = _invoke_pi(
            dependencies, worktree, extension, config, previous_result, round_number, pi_executable
        )
        record_pi_attempt(report, diagnostic)
        if (
            report is not None
            or error != "pi_error"
            or diagnostic is None
            or diagnostic.category != "extension_error"
            or extension_retry_round == round_number
        ):
            return report, error, diagnostic
        if _pending_paths(worktree) is None:
            return None, "protected_path_change", diagnostic

        extension_retry_round = round_number
        retry_report, retry_error, retry_diagnostic = _invoke_pi(
            dependencies,
            worktree,
            extension,
            config,
            _extension_retry_context(previous_result),
            round_number,
            pi_executable,
        )
        record_pi_attempt(retry_report, retry_diagnostic)
        return retry_report, retry_error, retry_diagnostic

    previous_result = ""
    stop_reason = "max_rounds"

    for round_number in range(1, config.max_rounds + 1):
        first_report, invoke_error, _ = invoke_pi_with_recovery(previous_result, round_number)
        if invoke_error:
            stop_reason = "protected_path_change" if _pending_paths(worktree) is None else invoke_error
            break
        assert first_report is not None

        pending = _pending_paths(worktree)
        if pending is None:
            record_round(first_report, ())
            stop_reason = "protected_path_change"
            break
        if first_report.status == "no_issue":
            record_round(first_report, pending)
            stop_reason = "unexpected_diff_on_no_issue" if pending else "no_issue"
            break
        if first_report.status == "blocked":
            record_round(first_report, pending)
            stop_reason = "pi_blocked"
            break
        if not pending:
            record_round(first_report, pending)
            stop_reason = "empty_diff"
            break

        test_paths = first_report.test_paths
        initial_validation, validation_error = _run_validation(dependencies, worktree, test_paths)
        if validation_error:
            record_round(first_report, pending)
            stop_reason = validation_error
            break
        assert initial_validation is not None
        validation_results.append(initial_validation)
        pending_after_validation = _pending_paths(worktree)
        if pending_after_validation is None:
            record_round(first_report, pending)
            stop_reason = "protected_path_change"
            break
        if not pending_after_validation:
            record_round(first_report, ())
            stop_reason = "empty_diff"
            break
        if initial_validation.passed:
            try:
                commit = dependencies.commit_round(
                    worktree, round_number, redact_sensitive_text(first_report.title)
                )
            except Exception:
                record_round(first_report, pending_after_validation)
                stop_reason = "commit_error"
                break
            if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
                record_round(first_report, pending_after_validation)
                stop_reason = "commit_error"
                break
            commits.append(commit)
            record_round(first_report, pending_after_validation)
            previous_result = _success_context(first_report, commit)
            continue
        if _is_validation_blocked(initial_validation):
            record_round(first_report, pending_after_validation)
            stop_reason = "validation_blocked"
            break

        retry_context = _retry_context(first_report, initial_validation)
        retry_report, retry_error, _ = invoke_pi_with_recovery(retry_context, round_number)
        if retry_error:
            retry_pending = _pending_paths(worktree)
            record_round(first_report, pending_after_validation if retry_pending is None else retry_pending)
            stop_reason = "protected_path_change" if retry_pending is None else retry_error
            break
        assert retry_report is not None
        pending = _pending_paths(worktree)
        if pending is None:
            record_round(retry_report, pending_after_validation)
            stop_reason = "protected_path_change"
            break
        if retry_report.status != "improved":
            record_round(retry_report, pending)
            stop_reason = "retry_no_issue" if retry_report.status == "no_issue" else "retry_blocked"
            break
        if retry_report.acceptance != first_report.acceptance:
            record_round(first_report, pending)
            stop_reason = "retry_acceptance_changed"
            break

        if not pending:
            record_round(retry_report, pending)
            stop_reason = "empty_diff"
            break
        retry_test_paths = tuple(dict.fromkeys((*first_report.test_paths, *retry_report.test_paths)))
        retry_validation, validation_error = _run_validation(dependencies, worktree, retry_test_paths)
        if validation_error:
            record_round(retry_report, pending)
            stop_reason = validation_error
            break
        assert retry_validation is not None
        validation_results.append(retry_validation)
        pending_after_retry = _pending_paths(worktree)
        if pending_after_retry is None:
            record_round(retry_report, pending)
            stop_reason = "protected_path_change"
            break
        if not pending_after_retry:
            record_round(retry_report, ())
            stop_reason = "empty_diff"
            break
        record_round(retry_report, pending_after_retry)
        if not retry_validation.passed:
            stop_reason = "validation_blocked" if _is_validation_blocked(retry_validation) else "validation_failed"
            break

        try:
            commit = dependencies.commit_round(worktree, round_number, redact_sensitive_text(retry_report.title))
        except Exception:
            stop_reason = "commit_error"
            break
        if not isinstance(commit, str) or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit):
            stop_reason = "commit_error"
            break
        commits.append(commit)
        previous_result = _success_context(retry_report, commit)

    return _finish(
        config,
        run_id,
        branch,
        worktree,
        rounds,
        stop_reason,
        commits,
        round_changes,
        pi_usage,
        validation_results,
        pi_failures,
    )
