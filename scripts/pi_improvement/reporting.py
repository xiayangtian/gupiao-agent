"""Redacted Markdown reporting for bounded Pi improvement runs."""

import html
import os
from pathlib import Path
import re
import tempfile
from typing import Sequence

from .models import PiFailureDiagnostic, RunReport, ValidationResult

_SECRET_PATTERNS = (
    re.compile(r"(?i)[\"'][A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD)[\"']\s*:\s*[\"'][^\"']*[\"']"),
    re.compile(r"(?i)\b[A-Z0-9_]*(?:API[_-]?KEY|TOKEN|SECRET|PASSWORD)\b\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
)


def redact_sensitive_text(value: object) -> str:
    """Mask common credential forms before model-authored text is persisted."""
    text = str(value)
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    return html.escape(" ".join(text.split()), quote=False)


def _inline_code(value: object) -> str:
    return "`" + redact_sensitive_text(value).replace("`", "&#96;") + "`"


def render_report(report: RunReport, validation_results: Sequence[ValidationResult]) -> str:
    if not isinstance(report, RunReport):
        raise TypeError("report must be a RunReport")
    if any(not isinstance(result, ValidationResult) for result in validation_results):
        raise TypeError("validation_results must contain ValidationResult values")
    if not isinstance(report.pi_failures, tuple) or any(not isinstance(item, PiFailureDiagnostic) for item in report.pi_failures):
        raise TypeError("report.pi_failures must contain PiFailureDiagnostic values")

    lines = [
        "# Pi Improvement Run Report",
        "",
        "## Run",
        f"- Goal: {redact_sensitive_text(report.goal)}",
        f"- Run ID: {_inline_code(report.run_id)}",
        f"- Branch: {_inline_code(report.branch)}",
        f"- Worktree: {_inline_code(report.worktree)}",
        f"- Stop reason: {redact_sensitive_text(report.stop_reason)}",
        f"- Report: {_inline_code(report.report_path)}",
        "",
        "## Improvement rounds",
    ]

    if not report.rounds:
        lines.append("No Pi round report was produced.")
    for index, round_report in enumerate(report.rounds, start=1):
        lines.extend(
            [
                "",
                f"### Round {index}: {redact_sensitive_text(round_report.title)}",
                f"- Status: {redact_sensitive_text(round_report.status)}",
                f"- Hypothesis: {redact_sensitive_text(round_report.hypothesis)}",
                "- Acceptance:",
            ]
        )
        if round_report.acceptance:
            lines.extend(f"  - {redact_sensitive_text(item)}" for item in round_report.acceptance)
        else:
            lines.append("  - Not applicable")
        lines.append(f"- Summary: {redact_sensitive_text(round_report.summary)}")
        lines.append("- Test paths:")
        if round_report.test_paths:
            lines.extend(f"  - {_inline_code(path)}" for path in round_report.test_paths)
        else:
            lines.append("  - None")
        lines.append("- Changed paths:")
        changed = report.round_changes[index - 1] if index <= len(report.round_changes) else ()
        if changed:
            lines.extend(f"  - {_inline_code(path)}" for path in changed)
        else:
            lines.append("  - None recorded")
        usage = round_report.usage
        if usage.status == "reported":
            lines.append(
                "- Usage (round response): reported; "
                f"input tokens={usage.input_tokens if usage.input_tokens is not None else 'unknown'}, "
                f"output tokens={usage.output_tokens if usage.output_tokens is not None else 'unknown'}, "
                f"cost USD={usage.cost_usd if usage.cost_usd is not None else 'unknown'}"
            )
        else:
            lines.append("- Usage (round response): unknown")
        if index <= len(report.commits):
            lines.append(f"- Verified commit: {_inline_code(report.commits[index - 1])}")
        else:
            lines.append("- Verified commit: none")

    lines.extend(["", "## Remaining uncommitted worktree changes"])
    if report.uncommitted_paths is None:
        lines.append("Not inspected because changed-path safety validation was unavailable.")
    elif report.uncommitted_paths:
        lines.extend(f"- {_inline_code(path)}" for path in report.uncommitted_paths)
    else:
        lines.append("None.")

    lines.extend(["", "## Pi call usage"])
    if not report.pi_usage:
        lines.append("No Pi usage record was available.")
    for index, usage in enumerate(report.pi_usage, start=1):
        if usage.status == "reported":
            lines.append(
                f"- Call {index}: input tokens={usage.input_tokens if usage.input_tokens is not None else 'unknown'}, "
                f"output tokens={usage.output_tokens if usage.output_tokens is not None else 'unknown'}, "
                f"cost USD={usage.cost_usd if usage.cost_usd is not None else 'unknown'}"
            )
        else:
            lines.append(f"- Call {index}: unknown")

    lines.extend([
        "",
        "## Pi failure diagnostics",
        "- Retry policy: extension_error receives at most one automatic retry per round; "
        "retries are same-round Pi calls, and each call's usage is listed above.",
    ])
    if report.pi_failures:
        for failure in report.pi_failures:
            stop_reason = failure.stop_reason if failure.stop_reason is not None else "unknown"
            exit_code = failure.exit_code if failure.exit_code is not None else "unknown"
            stderr_present = "yes" if failure.stderr_present else "no"
            lines.append(
                f"- Round {failure.round_number}: category={failure.category}, "
                f"stop_reason={stop_reason}, exit_code={exit_code}, "
                f"stderr_present={stderr_present}. Raw CLI/provider error text is intentionally not retained."
            )
    else:
        lines.append("None.")

    lines.extend(["", "## Validation attempts"])
    if not validation_results:
        lines.append("No validation was run.")
    for index, result in enumerate(validation_results, start=1):
        status = "PASS" if result.passed and result.exit_code == 0 else "FAIL"
        command = " ".join(result.command)
        lines.extend(
            [
                "",
                f"### Attempt {index}: {status}",
                f"- Exit code: {result.exit_code}",
                f"- Command: {_inline_code(command)}",
                "- Raw test output is intentionally omitted.",
            ]
        )

    lines.extend(
        [
            "",
            "## Review",
            "Inspect the retained worktree and report before manually deciding whether to continue. "
            "This workflow does not merge, push, deploy, restart services, or delete the worktree.",
            "",
        ]
    )
    return "\n".join(lines)


def write_report(worktree: Path, report_path: Path, content: str) -> None:
    """Atomically create the run report beside the worktree, outside sandbox access."""
    root = Path(worktree).resolve(strict=True)
    parent = root.parent.resolve(strict=True)
    target = Path(report_path)
    expected_name = f"{root.name}-REPORT.md"
    if parent.name != ".worktrees" or target.parent.resolve(strict=True) != parent or target.name != expected_name:
        raise ValueError("report path must be the unique run report beside its isolated worktree")
    if target.exists() or target.is_symlink():
        raise FileExistsError("run report path already exists")

    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{root.name}-report-", dir=parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, target)
        temporary.unlink()
    except BaseException:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise
