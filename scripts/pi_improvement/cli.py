"""Bounded Pi improvement CLI, argument parser, and trusted prompt-file validation."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path, PureWindowsPath
import re
import secrets
import shutil
import sys
from typing import Sequence

from .models import DEFAULT_ROUND_TIMEOUT_SECONDS, MAX_GOAL_CHARS, MAX_ROUNDS, RUN_ID_PATTERN, RunConfig

_PROTECTED_COMPONENTS = {
    ".git",
    ".worktrees",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".cache",
    "data",
    "reports",
    "cache",
    "build",
    "dist",
    "node_modules",
}
_PROTECTED_FILES = {".gitattributes", ".gitignore", ".gitmodules", "PI-IMPROVEMENT-REPORT.md"}
_PROTECTED_COMPONENTS_LOWER = frozenset(value.lower() for value in _PROTECTED_COMPONENTS)
_PROTECTED_FILES_LOWER = frozenset(value.lower() for value in _PROTECTED_FILES)

# A module-level seam allows tests to inject a controller without importing Pi.
run_improvement_loop = None


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be an integer") from exc
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _run_id(value: str) -> str:
    if re.fullmatch(RUN_ID_PATTERN, value) is None:
        raise argparse.ArgumentTypeError("must match [a-z0-9][a-z0-9-]{0,50}")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a bounded Pi code-improvement loop in an isolated worktree.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--goal", help="explicit improvement goal")
    target.add_argument("--goal-file", help="repository-relative file containing the goal")
    parser.add_argument(
        "--context-file",
        action="append",
        default=[],
        help="repository-relative context file; may be repeated",
    )
    parser.add_argument("--base-ref", default="main", help="committed Git base ref")
    parser.add_argument(
        "--max-rounds",
        type=int,
        choices=range(1, MAX_ROUNDS + 1),
        default=MAX_ROUNDS,
        help="maximum improvement rounds",
    )
    parser.add_argument(
        "--round-timeout-seconds",
        type=_positive_int,
        default=DEFAULT_ROUND_TIMEOUT_SECONDS,
        help="per-round timeout in seconds",
    )
    parser.add_argument("--run-id", type=_run_id, help="unique lowercase run identifier")
    parser.add_argument(
        "--preflight",
        action="store_true",
        help="check local prerequisites without creating a worktree or invoking a model",
    )
    return parser


def parse_cli_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.preflight:
        if args.goal is not None or args.goal_file is not None:
            parser.error("--preflight cannot be combined with --goal or --goal-file")
    elif args.goal is None and args.goal_file is None:
        parser.error("a non-empty --goal or --goal-file is required")
    elif args.goal is not None and not args.goal.strip():
        parser.error("--goal must not be empty")
    elif args.goal_file is not None and not args.goal_file.strip():
        parser.error("--goal-file must not be empty")
    return args


def create_default_dependencies():
    """Assemble production dependencies without executing any of them."""
    from .controller import LoopDependencies
    from .pi_runner import resolve_pi_cli, run_pi_round
    from .validation import run_allowed_validation
    from .worktree import commit_round, create_worktree

    def make_run_id() -> str:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        return f"{timestamp}-{secrets.token_hex(4)}"

    return LoopDependencies(
        resolve_pi_cli=resolve_pi_cli,
        create_worktree=create_worktree,
        run_pi_round=run_pi_round,
        run_allowed_validation=run_allowed_validation,
        commit_round=commit_round,
        make_run_id=make_run_id,
    )


def resolve_prompt_file(repo_root: Path, requested: str) -> Path:
    """Resolve a prompt/context file without allowing protected or escaping paths."""
    if not isinstance(requested, str) or not requested or "\x00" in requested or "\\" in requested:
        raise ValueError("prompt file must be a non-empty repository-relative path")
    relative = Path(requested)
    if relative.is_absolute() or PureWindowsPath(requested).is_absolute() or ".." in relative.parts:
        raise ValueError("prompt file must be a repository-relative path without parent traversal")

    try:
        root = repo_root.resolve(strict=True)
        resolved = (root / relative).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("prompt file does not resolve to an existing repository file") from exc

    try:
        parts = resolved.relative_to(root).parts
    except ValueError as exc:
        raise ValueError("prompt file resolves outside the repository") from exc

    for index, part in enumerate(parts):
        lowered = part.lower()
        if (
            lowered in _PROTECTED_COMPONENTS_LOWER
            or lowered in _PROTECTED_FILES_LOWER
            or lowered == "agents.md"
            or lowered.startswith(".env")
            or (index == 0 and tuple(value.lower() for value in parts[:2]) == ("scripts", "pi_improvement"))
        ):
            raise ValueError("prompt file resolves to a protected path")
    if not resolved.is_file():
        raise ValueError("prompt file must be a regular file")
    return resolved


def resolve_context_files(repo_root: Path, requested_paths: Sequence[str]) -> tuple[Path, ...]:
    """Validate context inputs at the CLI root but pass portable relative paths to the target worktree."""
    root = repo_root.resolve(strict=True)
    resolved: list[Path] = []
    for requested in requested_paths:
        source = resolve_prompt_file(root, requested)
        resolved.append(source.relative_to(root))
    return tuple(resolved)


def _emit_json(payload: dict, stream) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True), file=stream)


def _preflight(
    repo_root: Path, base_ref: str, run_id: str | None, dependencies
) -> list[dict[str, object]]:
    checks: list[dict[str, object]] = []

    def check(name: str, operation) -> object | None:
        try:
            value = operation()
        except Exception as exc:
            checks.append({"name": name, "ok": False, "error": type(exc).__name__})
            return None
        checks.append({"name": name, "ok": True})
        return value

    git_executable = check("git", lambda: shutil.which("git"))
    if not git_executable:
        if checks[-1]["ok"]:
            checks[-1] = {"name": "git", "ok": False, "error": "not_found"}
        common_root = None
    else:
        from .worktree import common_git_root

        common_root = check("git_repository", lambda: common_git_root(repo_root))
    if common_root is None:
        checks.append({"name": "base_ref", "ok": False, "error": "repository_unavailable"})
        checks.append({"name": "main_worktree_status", "ok": False, "checked": False, "error": "repository_unavailable"})
        checks.append({"name": "run_target", "ok": False, "checked": False, "error": "repository_unavailable"})
    else:
        from .worktree import branch_worktree_path, inspect_run_target, verify_base_ref, worktree_status_summary

        check("base_ref", lambda: verify_base_ref(repo_root, base_ref))
        try:
            main_worktree = branch_worktree_path(repo_root, "main")
            if main_worktree is None:
                checks.append({
                    "name": "main_worktree_status",
                    "ok": True,
                    "checked": False,
                    "reason": "main_branch_not_checked_out",
                })
            else:
                checks.append({
                    "name": "main_worktree_status",
                    "ok": True,
                    "checked": True,
                    "worktree": str(main_worktree),
                    **worktree_status_summary(main_worktree),
                })
        except Exception as exc:
            checks.append({"name": "main_worktree_status", "ok": False, "checked": False, "error": type(exc).__name__})

        if run_id is None:
            checks.append({"name": "run_target", "ok": True, "checked": False, "reason": "run_id_not_provided"})
        else:
            try:
                target = inspect_run_target(repo_root, run_id)
            except Exception as exc:
                checks.append({"name": "run_target", "ok": False, "checked": True, "error": type(exc).__name__})
            else:
                checks.append({
                    "name": "run_target",
                    "ok": not target.conflicts,
                    "checked": True,
                    "branch": target.branch,
                    "worktree": str(target.worktree),
                    "report_path": str(target.report_path),
                    "conflicts": list(target.conflicts),
                })

    python_path = Path(sys.executable)
    check("python", lambda: python_path if python_path.is_file() and os.access(python_path, os.X_OK) else _raise("not_executable"))
    node_executable = check("node", lambda: shutil.which("node"))
    if not node_executable and checks[-1]["ok"]:
        checks[-1] = {"name": "node", "ok": False, "error": "not_found"}

    from .validation import SANDBOX_EXECUTABLE

    check(
        "sandbox_exec",
        lambda: SANDBOX_EXECUTABLE
        if SANDBOX_EXECUTABLE.is_file() and os.access(SANDBOX_EXECUTABLE, os.X_OK)
        else _raise("not_executable"),
    )

    extension = repo_root / "scripts" / "pi_improvement" / "pi_tools.ts"

    def trusted_extension():
        root = repo_root.resolve(strict=True)
        if any((root / part).is_symlink() for part in ("scripts", "scripts/pi_improvement", "scripts/pi_improvement/pi_tools.ts")):
            raise ValueError("trusted extension path contains a symlink")
        resolved = extension.resolve(strict=True)
        if not resolved.is_file() or not resolved.is_relative_to(root):
            raise ValueError("trusted extension is unavailable")
        return resolved

    check("trusted_extension", trusted_extension)

    validation_script = repo_root / "scripts" / "pi_improvement" / "validation.py"

    def trusted_validation_script():
        root = repo_root.resolve(strict=True)
        if any((root / part).is_symlink() for part in ("scripts", "scripts/pi_improvement", "scripts/pi_improvement/validation.py")):
            raise ValueError("validation script path contains a symlink")
        resolved = validation_script.resolve(strict=True)
        if not resolved.is_file() or not resolved.is_relative_to(root):
            raise ValueError("offline validation script is unavailable")
        return resolved

    check("validation_script", trusted_validation_script)

    def pi_cli():
        resolved = Path(dependencies.resolve_pi_cli()).resolve(strict=True)
        if not resolved.is_file() or not os.access(resolved, os.X_OK):
            raise RuntimeError("Pi CLI is not executable")
        return resolved

    check("pi_cli_version", pi_cli)
    return checks


def _raise(message: str):
    raise RuntimeError(message)


def _error_detail(exc: Exception) -> str:
    from .reporting import redact_sensitive_text

    return redact_sensitive_text(str(exc))[:1_000]


def main(argv: Sequence[str] | None = None, *, repo_root: Path | None = None, dependencies=None) -> int:
    """Run one bounded loop or perform a no-model local prerequisite check."""
    args = parse_cli_args(argv)
    try:
        root = Path(repo_root if repo_root is not None else Path.cwd()).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("repository root must be a directory")
    except (OSError, RuntimeError, ValueError) as exc:
        _emit_json({"error": "repository_root_invalid", "detail": _error_detail(exc)}, sys.stderr)
        return 2

    try:
        active_dependencies = dependencies if dependencies is not None else create_default_dependencies()
        if args.preflight:
            checks = _preflight(root, args.base_ref, args.run_id, active_dependencies)
            ok = all(check["ok"] is True for check in checks)
            _emit_json({"preflight": True, "ok": ok, "checks": checks}, sys.stdout)
            return 0 if ok else 1

        if args.goal_file is not None:
            goal_path = resolve_prompt_file(root, args.goal_file)
            if goal_path.stat().st_size > MAX_GOAL_CHARS * 4:
                raise ValueError(f"goal file exceeds {MAX_GOAL_CHARS} characters")
            goal = goal_path.read_text(encoding="utf-8")
        else:
            goal = args.goal
        context_files = resolve_context_files(root, args.context_file)
        config = RunConfig(
            goal=goal,
            base_ref=args.base_ref,
            context_files=context_files,
            max_rounds=args.max_rounds,
            round_timeout_seconds=args.round_timeout_seconds,
            run_id=args.run_id,
        )
    except (OSError, UnicodeError, ValueError) as exc:
        _emit_json({"error": "invalid_request", "detail": _error_detail(exc)}, sys.stderr)
        return 2

    try:
        runner = run_improvement_loop
        if runner is None:
            from .controller import run_improvement_loop as runner
        report = runner(config, root, active_dependencies)
    except Exception as exc:
        _emit_json({"error": "improvement_loop_failed", "detail": _error_detail(exc)}, sys.stderr)
        return 1

    _emit_json(
        {
            "run_id": report.run_id,
            "branch": report.branch,
            "worktree": str(report.worktree),
            "report_path": str(report.report_path),
            "stop_reason": report.stop_reason,
            "rounds": len(report.rounds),
            "commits": list(report.commits),
        },
        sys.stdout,
    )
    return 0 if report.stop_reason in {"no_issue", "max_rounds"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
