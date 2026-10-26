"""Immutable value objects shared by the improvement-loop controller."""

from dataclasses import dataclass, field
import math
from pathlib import Path
import re
from typing import Literal, Sequence

MAX_ROUNDS = 20
MAX_GOAL_CHARS = 6_000
DEFAULT_ROUND_TIMEOUT_SECONDS = 1200
RUN_ID_PATTERN = r"[a-z0-9][a-z0-9-]{0,50}"


@dataclass(frozen=True)
class RunConfig:
    goal: str
    base_ref: str = "main"
    context_files: tuple[Path, ...] = ()
    max_rounds: int = MAX_ROUNDS
    round_timeout_seconds: int = DEFAULT_ROUND_TIMEOUT_SECONDS
    run_id: str | None = None

    def __post_init__(self) -> None:
        files: Sequence[Path] = self.context_files
        if (
            not isinstance(self.goal, str)
            or not self.goal.strip()
            or "\x00" in self.goal
            or len(self.goal) > MAX_GOAL_CHARS
        ):
            raise ValueError(f"goal must be non-empty and at most {MAX_GOAL_CHARS} characters")
        if not isinstance(self.base_ref, str) or not self.base_ref.strip():
            raise ValueError("base_ref must not be empty")
        if isinstance(self.max_rounds, bool) or not isinstance(self.max_rounds, int) or not 1 <= self.max_rounds <= MAX_ROUNDS:
            raise ValueError(f"max_rounds must be an integer between 1 and {MAX_ROUNDS}")
        if isinstance(self.round_timeout_seconds, bool) or not isinstance(self.round_timeout_seconds, int) or self.round_timeout_seconds <= 0:
            raise ValueError("round_timeout_seconds must be a positive integer")
        if isinstance(files, (str, bytes)) or not isinstance(files, Sequence) or any(not isinstance(path, Path) for path in files):
            raise ValueError("context_files must contain Path values")
        object.__setattr__(self, "context_files", tuple(files))
        if self.run_id is not None and (not isinstance(self.run_id, str) or re.fullmatch(RUN_ID_PATTERN, self.run_id) is None):
            raise ValueError("run_id has an invalid format")


@dataclass(frozen=True)
class UsageRecord:
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None
    status: Literal["reported", "unknown"]

    def __post_init__(self) -> None:
        for name, value in (("input_tokens", self.input_tokens), ("output_tokens", self.output_tokens)):
            if value is not None and (not isinstance(value, int) or value < 0):
                raise ValueError(f"{name} must be a non-negative integer or None")
        if self.cost_usd is not None and (not isinstance(self.cost_usd, (int, float)) or not math.isfinite(self.cost_usd) or self.cost_usd < 0):
            raise ValueError("cost_usd must be finite and non-negative or None")
        if self.status not in {"reported", "unknown"}:
            raise ValueError("status must be 'reported' or 'unknown'")


@dataclass(frozen=True)
class PiFailureDiagnostic:
    round_number: int
    category: Literal[
        "provider_authentication",
        "provider_quota",
        "provider_rate_limit",
        "model_unavailable",
        "network_error",
        "extension_error",
        "provider_error",
        "pi_cli_exit",
        "pi_aborted",
        "pi_timeout",
        "protocol_error",
        "runner_error",
        "invalid_report",
        "unknown",
    ]
    stop_reason: Literal["pending", "stop", "length", "toolUse", "error", "aborted", "deferred"] | None
    exit_code: int | None
    stderr_present: bool
    usage: UsageRecord = field(default_factory=lambda: UsageRecord(None, None, None, "unknown"))

    def __post_init__(self) -> None:
        if isinstance(self.round_number, bool) or not isinstance(self.round_number, int) or not 1 <= self.round_number <= MAX_ROUNDS:
            raise ValueError("round_number must be between 1 and MAX_ROUNDS")
        if not isinstance(self.category, str) or self.category not in {
            "provider_authentication", "provider_quota", "provider_rate_limit", "model_unavailable",
            "network_error", "extension_error", "provider_error", "pi_cli_exit", "pi_aborted",
            "pi_timeout", "protocol_error", "runner_error", "invalid_report", "unknown",
        }:
            raise ValueError("category is not an allowlisted Pi failure category")
        if self.stop_reason is not None and (
            not isinstance(self.stop_reason, str)
            or self.stop_reason not in {"pending", "stop", "length", "toolUse", "error", "aborted", "deferred"}
        ):
            raise ValueError("stop_reason is not an allowlisted Pi stop reason")
        if self.exit_code is not None and (
            isinstance(self.exit_code, bool) or not isinstance(self.exit_code, int) or not -255 <= self.exit_code <= 255
        ):
            raise ValueError("exit_code must be a bounded integer or None")
        if not isinstance(self.stderr_present, bool):
            raise ValueError("stderr_present must be a bool")
        if not isinstance(self.usage, UsageRecord):
            raise ValueError("usage must be a UsageRecord")


@dataclass(frozen=True)
class RoundReport:
    status: Literal["improved", "no_issue", "blocked"]
    title: str
    hypothesis: str
    acceptance: tuple[str, ...]
    summary: str
    test_paths: tuple[str, ...]
    usage: UsageRecord


@dataclass(frozen=True)
class ValidationResult:
    passed: bool
    command: tuple[str, ...]
    exit_code: int
    output: str


@dataclass(frozen=True)
class RunReport:
    run_id: str
    goal: str
    branch: str
    worktree: Path
    rounds: tuple[RoundReport, ...]
    stop_reason: str
    commits: tuple[str, ...]
    report_path: Path
    round_changes: tuple[tuple[str, ...], ...] = ()
    pi_usage: tuple[UsageRecord, ...] = ()
    uncommitted_paths: tuple[str, ...] | None = None
    pi_failures: tuple[PiFailureDiagnostic, ...] = ()
