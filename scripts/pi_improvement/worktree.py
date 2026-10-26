"""Fixed-argument Git worktree and verified-round commit operations."""

from dataclasses import dataclass
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from typing import Sequence

from .models import MAX_ROUNDS

_RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,50}")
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


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    command = (
        "git",
        "-c",
        "core.hooksPath=/dev/null",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "gc.auto=0",
        "-c",
        "maintenance.auto=false",
        *args,
    )
    result = subprocess.run(
        command,
        cwd=cwd,
        text=True,
        encoding="utf-8",
        errors="surrogateescape",
        capture_output=True,
        check=False,
        shell=False,
    )
    if check and result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "Git command failed"
        raise RuntimeError(f"Git operation failed: {detail[:500]}")
    return result


def common_git_root(repo_root: Path) -> Path:
    repo = Path(repo_root).resolve(strict=True)
    result = _git(repo, "rev-parse", "--git-common-dir")
    common = Path(result.stdout.strip())
    if not common.is_absolute():
        common = repo / common
    try:
        resolved_common = common.resolve(strict=True)
        root = resolved_common.parent.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError("could not resolve the repository's common Git directory") from exc
    top_level = Path(_git(repo, "rev-parse", "--show-toplevel").stdout.strip()).resolve(strict=True)
    if _git(repo, "rev-parse", "--is-bare-repository").stdout.strip() == "true":
        raise RuntimeError("bare repositories are not supported")
    if top_level != repo and not top_level.is_relative_to(root):
        raise RuntimeError("repository root does not match the Git common directory")
    return root


def _assert_no_git_filters(repo_root: Path) -> None:
    result = _git(repo_root, "config", "--get-regexp", r"^filter\.", check=False)
    if result.returncode == 0 and result.stdout.strip():
        raise RuntimeError("custom Git filters are configured; refusing to run checkout or stage files")
    if result.returncode not in (0, 1):
        raise RuntimeError("could not safely inspect Git filter configuration")


def _worktrees_directory(common_root: Path) -> Path:
    directory = common_root / ".worktrees"
    if directory.is_symlink():
        raise RuntimeError("repository .worktrees directory must not be a symlink")
    try:
        directory.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise RuntimeError("could not create repository .worktrees directory") from exc
    try:
        resolved = directory.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise RuntimeError("could not resolve repository .worktrees directory") from exc
    expected = common_root.resolve(strict=True) / ".worktrees"
    if resolved != expected:
        raise RuntimeError("repository .worktrees directory resolves outside the repository")
    if not resolved.is_dir() or not os.access(resolved, os.W_OK | os.X_OK):
        raise RuntimeError("repository .worktrees directory is not writable")
    return resolved


def _verify_ref(repo_root: Path, base_ref: str) -> str:
    if not isinstance(base_ref, str) or not base_ref.strip():
        raise ValueError("base_ref must not be empty")
    result = _git(repo_root, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{base_ref}^{{commit}}", check=False)
    if result.returncode != 0:
        raise RuntimeError("base_ref does not resolve to a committed Git object")
    return result.stdout.strip()


def verify_base_ref(repo_root: Path, base_ref: str) -> str:
    """Read-only verification that a base ref resolves to a committed object."""
    return _verify_ref(Path(repo_root).resolve(strict=True), base_ref)


@dataclass(frozen=True)
class RunTargetInspection:
    branch: str
    worktree: Path
    report_path: Path
    conflicts: tuple[str, ...]


def inspect_run_target(repo_root: Path, run_id: str) -> RunTargetInspection:
    """Inspect future worktree, branch, and sidecar names without creating them."""
    repo = Path(repo_root).resolve(strict=True)
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        raise ValueError("run_id has an invalid format")
    common_root = common_git_root(repo)
    worktrees = common_root / ".worktrees"
    branch = f"agent/pi-improvement-{run_id}"
    target = worktrees / f"pi-improvement-{run_id}"
    report_path = worktrees / f"pi-improvement-{run_id}-REPORT.md"
    conflicts: list[str] = []
    if worktrees.is_symlink() or (worktrees.exists() and not worktrees.is_dir()):
        conflicts.append("worktree_root_invalid")
        return RunTargetInspection(branch, target, report_path, tuple(conflicts))

    if target.exists() or target.is_symlink():
        conflicts.append("worktree_exists")
    branch_check = _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    if branch_check.returncode == 0:
        conflicts.append("branch_exists")
    elif branch_check.returncode != 1:
        raise RuntimeError("could not inspect target implementation branch")
    if report_path.exists() or report_path.is_symlink():
        conflicts.append("report_exists")
    return RunTargetInspection(branch, target, report_path, tuple(conflicts))


def branch_worktree_path(repo_root: Path, branch_name: str) -> Path | None:
    """Return the registered worktree path for a local branch, if checked out."""
    if not isinstance(branch_name, str) or not branch_name or "\x00" in branch_name or branch_name.startswith("-"):
        raise ValueError("branch_name must be a valid local branch name")
    repo = Path(repo_root).resolve(strict=True)
    result = _git(repo, "worktree", "list", "--porcelain")
    expected = f"branch refs/heads/{branch_name}"
    for record in result.stdout.strip().split("\n\n"):
        lines = record.splitlines()
        worktree_line = next((line for line in lines if line.startswith("worktree ")), None)
        if worktree_line and expected in lines:
            try:
                return Path(worktree_line.removeprefix("worktree ")).resolve(strict=True)
            except (OSError, RuntimeError) as exc:
                raise RuntimeError("registered branch worktree path is unavailable") from exc
    return None


def worktree_status_summary(worktree: Path) -> dict[str, bool | int]:
    """Summarize local changes without returning potentially sensitive file names."""
    result = _git(
        Path(worktree).resolve(strict=True),
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--ignored=matching",
        "--no-renames",
    )
    tracked = untracked = ignored = 0
    for entry in result.stdout.split("\0"):
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            raise RuntimeError("Git returned an unrecognized worktree status record")
        status, path = entry[:2], entry[3:]
        if status == "!!":
            if path.rstrip("/") != ".worktrees":
                ignored += 1
        elif status == "??":
            untracked += 1
        else:
            tracked += 1
    return {
        "dirty": bool(tracked or untracked or ignored),
        "tracked_change_count": tracked,
        "untracked_change_count": untracked,
        "ignored_change_count": ignored,
    }


def create_worktree(repo_root: Path, base_ref: str, run_id: str) -> tuple[str, Path]:
    repo = Path(repo_root).resolve(strict=True)
    if not isinstance(run_id, str) or _RUN_ID_RE.fullmatch(run_id) is None:
        raise ValueError("run_id has an invalid format")
    common_root = common_git_root(repo)
    _assert_no_git_filters(repo)
    commit = _verify_ref(repo, base_ref)
    worktrees = _worktrees_directory(common_root)
    branch = f"agent/pi-improvement-{run_id}"
    target = worktrees / f"pi-improvement-{run_id}"

    if target.exists() or target.is_symlink():
        raise RuntimeError("target worktree path already exists")
    branch_check = _git(repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}", check=False)
    if branch_check.returncode == 0:
        raise RuntimeError("target implementation branch already exists")
    if branch_check.returncode not in (0, 1):
        raise RuntimeError("could not inspect target implementation branch")

    _git(common_root, "worktree", "add", "--no-track", "-b", branch, str(target), commit)
    assert_worktree_isolated(target, branch)
    return branch, target


def changed_paths(worktree: Path) -> tuple[str, ...]:
    result = _git(
        Path(worktree),
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--no-renames",
    )
    paths: list[str] = []
    for entry in result.stdout.split("\0"):
        if not entry:
            continue
        if len(entry) < 4 or entry[2] != " ":
            raise RuntimeError("Git returned an unrecognized worktree status record")
        paths.append(entry[3:])
    return tuple(sorted(set(paths)))


def _is_protected_path(path: str) -> bool:
    candidate = PurePosixPath(path)
    if candidate.is_absolute() or not candidate.parts or ".." in candidate.parts:
        return True
    parts = tuple(part.lower() for part in candidate.parts)
    if any(part in _PROTECTED_COMPONENTS_LOWER or part.startswith(".env") or part == "agents.md" for part in parts):
        return True
    if parts[-1] in _PROTECTED_FILES_LOWER:
        return True
    return len(parts) >= 2 and parts[0:2] == ("scripts", "pi_improvement")


def _assert_path_destination_safe(worktree: Path, relative_path: str) -> None:
    root = worktree.resolve(strict=True)
    candidate = worktree / Path(relative_path)
    try:
        resolved = candidate.resolve(strict=False)
        resolved_relative = resolved.relative_to(root).as_posix()
    except (OSError, RuntimeError, ValueError) as exc:
        raise RuntimeError("changed path resolves outside the isolated worktree") from exc
    if _is_protected_path(resolved_relative):
        raise RuntimeError("changed path resolves to a protected path")


def validate_changed_paths(worktree: Path) -> tuple[str, ...]:
    """Return all pending paths only after checking their destination boundaries."""
    root = Path(worktree).resolve(strict=True)
    paths = changed_paths(root)
    for path in paths:
        if _is_protected_path(path):
            raise RuntimeError(f"refusing to process a protected path: {path}")
        _assert_path_destination_safe(root, path)
    return paths


def commit_round(worktree: Path, round_number: int, summary: str) -> str:
    root = Path(worktree).resolve(strict=True)
    branch = _git(root, "branch", "--show-current").stdout.strip()
    if not branch.startswith("agent/pi-improvement-"):
        raise RuntimeError("refusing to commit outside an improvement branch")
    if isinstance(round_number, bool) or not isinstance(round_number, int) or not 1 <= round_number <= MAX_ROUNDS:
        raise ValueError(f"round_number must be an integer between 1 and {MAX_ROUNDS}")
    paths = validate_changed_paths(root)
    if not paths:
        raise RuntimeError("cannot commit a round without changed files")

    _assert_no_git_filters(root)
    _git(root, "add", "--", *paths)
    check = _git(root, "diff", "--cached", "--check", "--no-ext-diff", "--no-textconv", check=False)
    if check.returncode != 0:
        raise RuntimeError("staged round changes failed git diff --check")

    safe_summary = " ".join(str(summary).split())[:120] or "verified change"
    message = f"improvement round {round_number}: {safe_summary}"
    _git(root, "-c", "commit.gpgsign=false", "commit", "-m", message)
    commit = _git(root, "rev-parse", "--verify", "HEAD").stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
        raise RuntimeError("Git returned an invalid commit identifier")
    return commit


def assert_worktree_isolated(worktree: Path, expected_branch: str) -> None:
    target = Path(worktree).resolve(strict=True)
    common_root = common_git_root(target)
    worktrees = common_root / ".worktrees"
    if worktrees.is_symlink() or worktrees.resolve(strict=True).parent != common_root:
        raise RuntimeError("registered worktree root is not an isolated repository child")
    try:
        target.relative_to(worktrees.resolve(strict=True))
    except ValueError as exc:
        raise RuntimeError("worktree is not under the repository .worktrees directory") from exc
    actual_top = Path(_git(target, "rev-parse", "--show-toplevel").stdout.strip()).resolve(strict=True)
    actual_branch = _git(target, "branch", "--show-current").stdout.strip()
    if actual_top != target or actual_branch != expected_branch:
        raise RuntimeError("worktree root or branch does not match the expected isolated run")
    listed = _git(common_root, "worktree", "list", "--porcelain").stdout
    expected_record = f"worktree {target}\nHEAD "
    if expected_record not in listed:
        raise RuntimeError("Git does not report the expected isolated worktree")
