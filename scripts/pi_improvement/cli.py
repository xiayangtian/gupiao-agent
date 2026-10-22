"""Argument parser and trusted prompt-file validation for the CLI."""

import argparse
from datetime import datetime, timezone
from pathlib import Path, PureWindowsPath
import re
import secrets
from typing import Sequence

from .models import DEFAULT_ROUND_TIMEOUT_SECONDS, MAX_ROUNDS, RUN_ID_PATTERN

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
