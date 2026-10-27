"""Bounded, offline validation for Pi-authored repository changes."""

import argparse
import json
import os
from pathlib import Path, PureWindowsPath
import re
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Sequence

if __package__:
    from .models import ValidationResult
else:
    from models import ValidationResult

SANDBOX_EXECUTABLE = Path("/usr/bin/sandbox-exec")
MAX_TEST_PATHS = 20
MAX_OUTPUT_BYTES = 256 * 1024
# Failed runs print their pytest summary last, so keep a bounded tail as well.
MAX_OUTPUT_HEAD_BYTES = 192 * 1024
MAX_OUTPUT_TAIL_BYTES = MAX_OUTPUT_BYTES - MAX_OUTPUT_HEAD_BYTES
VALIDATION_TIMEOUT_SECONDS = 600
_TEST_PATH = re.compile(r"^tests/unit/test_[A-Za-z0-9_.-]+\.py$")
_SANDBOX_PROTECTED_COMPONENTS = {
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
_SANDBOX_PROTECTED_FILES = {".gitattributes", ".gitignore", ".gitmodules", "pi-improvement-report.md"}


def validate_test_paths(worktree: Path, test_paths: Sequence[str]) -> tuple[Path, ...]:
    """Resolve only existing regular unit-test files inside the isolated worktree."""
    if isinstance(test_paths, (str, bytes)) or not isinstance(test_paths, Sequence):
        raise ValueError("test paths must be a sequence of repository-relative paths")
    if not test_paths or len(test_paths) > MAX_TEST_PATHS:
        raise ValueError(f"select between 1 and {MAX_TEST_PATHS} unit-test paths")
    try:
        root = Path(worktree).resolve(strict=True)
    except (OSError, RuntimeError, TypeError) as exc:
        raise ValueError("worktree must be an existing repository directory") from exc
    if not root.is_dir():
        raise ValueError("worktree must be an existing repository directory")

    resolved_paths: list[Path] = []
    seen: set[str] = set()
    for requested in test_paths:
        if (
            not isinstance(requested, str)
            or not requested
            or "\x00" in requested
            or "\\" in requested
            or requested.startswith("-")
            or PureWindowsPath(requested).is_absolute()
            or _TEST_PATH.fullmatch(requested) is None
        ):
            raise ValueError("test paths must match tests/unit/test_*.py")
        parts = Path(requested).parts
        if ".." in parts or requested in seen:
            raise ValueError("test paths must be unique and stay inside the worktree")
        seen.add(requested)
        candidate = root / requested
        try:
            current = root
            for part in parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError("test paths must not contain symlinks")
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(root)
        except ValueError:
            raise
        except (OSError, RuntimeError) as exc:
            raise ValueError("test path must resolve to an existing file inside the worktree") from exc
        if not resolved.is_file():
            raise ValueError("test path must name a regular unit-test file")
        resolved_paths.append(resolved)
    return tuple(resolved_paths)


def _profile_path(path: Path) -> str:
    return json.dumps(os.path.abspath(os.fspath(path)), ensure_ascii=False)


def _tracked_worktree_paths(worktree: Path, sandbox_home: Path) -> tuple[str, ...]:
    git_executable = shutil.which("git")
    if not git_executable:
        raise RuntimeError("Git is required to inspect protected worktree paths")
    env = {
        "PATH": os.pathsep.join((str(Path(git_executable).resolve().parent), "/usr/bin", "/bin")),
        "HOME": str(sandbox_home),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    try:
        result = subprocess.run(
            (
                git_executable,
                "-c",
                "core.fsmonitor=false",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "gc.auto=0",
                "-c",
                "maintenance.auto=false",
                "ls-files",
                "-z",
                "--",
            ),
            cwd=worktree,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("could not inspect tracked worktree paths") from exc
    if result.returncode != 0:
        raise RuntimeError("could not inspect tracked worktree paths")
    decoded = result.stdout.decode("utf-8", errors="surrogateescape")
    if any(0xDC80 <= ord(character) <= 0xDCFF for character in decoded):
        raise RuntimeError("worktree contains paths that cannot be represented safely")
    return tuple(path for path in decoded.split("\0") if path)


def _pytest_ignore_paths(worktree: Path, sandbox_home: Path) -> tuple[str, ...]:
    root = Path(worktree).resolve(strict=True)
    ignored = {".git", *_SANDBOX_PROTECTED_COMPONENTS, "scripts/pi_improvement"}
    for relative in _tracked_worktree_paths(root, sandbox_home):
        parts = Path(relative).parts
        lowered = tuple(part.lower() for part in parts)
        for index, part in enumerate(lowered):
            if (
                part in _SANDBOX_PROTECTED_COMPONENTS
                or part.startswith(".env")
                or part == "agents.md"
                or part in _SANDBOX_PROTECTED_FILES
            ):
                ignored.add(Path(*parts[: index + 1]).as_posix())
    return tuple(sorted(ignored))


def _protected_sandbox_paths(worktree: Path, sandbox_home: Path) -> tuple[set[Path], set[Path]]:
    root = Path(worktree)
    read_denied = {
        root / component for component in _SANDBOX_PROTECTED_COMPONENTS if component != ".git"
    }
    write_denied = set(read_denied)
    write_denied.update((root / ".git", root / "scripts" / "pi_improvement"))

    for relative in _tracked_worktree_paths(root, sandbox_home):
        parts = Path(relative).parts
        lowered = tuple(part.lower() for part in parts)
        for index, part in enumerate(lowered):
            protected_path = root.joinpath(*parts[: index + 1])
            if part == "agents.md":
                write_denied.add(protected_path)
                continue
            if (
                part in _SANDBOX_PROTECTED_COMPONENTS
                or part.startswith(".env")
                or part in _SANDBOX_PROTECTED_FILES
            ):
                read_denied.add(protected_path)
                write_denied.add(protected_path)
        if len(lowered) >= 2 and lowered[:2] == ("scripts", "pi_improvement"):
            write_denied.add(root / "scripts" / "pi_improvement")
    return read_denied, write_denied


def _existing_executable_candidates(path: Path) -> set[Path]:
    candidates: set[Path] = set()
    for candidate in (path, path.resolve(strict=True)):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            candidates.add(candidate.absolute())
    return candidates


def _runtime_paths(python_executable: Path, sandbox_home: Path) -> tuple[set[Path], set[Path]]:
    read_roots: set[Path] = set()
    executable_paths: set[Path] = set()

    for executable in _existing_executable_candidates(python_executable):
        executable_paths.add(executable)
        read_roots.add(executable.parent.resolve(strict=True))
    for prefix_value in (sys.prefix, sys.base_prefix):
        prefix = Path(prefix_value).resolve(strict=True)
        read_roots.add(prefix)
        app_python = prefix / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
        if app_python.is_file() and os.access(app_python, os.X_OK):
            executable_paths.add(app_python.resolve(strict=True))
            read_roots.add(app_python.parent.resolve(strict=True))

    for name in ("python3", "git", "node", "env"):
        resolved_name = "/usr/bin/env" if name == "env" else shutil.which(name)
        if not resolved_name:
            continue
        path = Path(resolved_name)
        try:
            candidates = _existing_executable_candidates(path)
        except OSError:
            continue
        if name == "git":
            probe_env = {
                "PATH": "/usr/bin:/bin",
                "HOME": str(sandbox_home),
                "TMPDIR": str(sandbox_home.parent),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                "GIT_OPTIONAL_LOCKS": "0",
            }
            try:
                probe = subprocess.run(
                    (str(path), "--exec-path"),
                    cwd=sandbox_home,
                    env=probe_env,
                    shell=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    check=False,
                )
                if probe.returncode == 0 and probe.stdout.strip():
                    git_core = Path(probe.stdout.strip()).resolve(strict=True)
                    backend_candidates = (git_core / "git", git_core.parent.parent / "bin" / "git")
                    for backend in backend_candidates:
                        if backend.is_file() and os.access(backend, os.X_OK):
                            candidates.update(_existing_executable_candidates(backend))
            except (OSError, RuntimeError, subprocess.SubprocessError):
                pass
        executable_paths.update(candidates)
        for executable in candidates:
            read_roots.add(executable.parent.resolve(strict=True))
            if name == "node" and executable.is_relative_to(Path("/opt/homebrew")):
                read_roots.add(Path("/opt/homebrew"))
    return read_roots, executable_paths


def build_sandbox_profile(worktree: Path, sandbox_home: Path, python_executable: Path) -> str:
    """Build a deny-by-default macOS profile with no user-data or network access."""
    root = Path(worktree).resolve(strict=True)
    home = Path(sandbox_home).resolve(strict=True)
    temp_root = home.parent.resolve(strict=True)
    if not root.is_dir() or not home.is_dir() or not temp_root.is_dir():
        raise ValueError("sandbox paths must be existing directories")
    if root == temp_root or root.is_relative_to(temp_root) or temp_root.is_relative_to(root):
        raise ValueError("worktree and validation temp paths must be disjoint")
    read_roots, executable_paths = _runtime_paths(Path(python_executable), home)
    executable_paths.add(Path("/usr/bin/env"))
    try:
        host_home = Path.home().resolve(strict=True)
    except (OSError, RuntimeError):
        host_home = Path.home().absolute()
    if any(path.resolve(strict=False) == host_home for path in read_roots):
        raise ValueError("toolchain root overlaps the host user directory")
    if any(root == path or root.is_relative_to(path) for path in read_roots):
        raise ValueError("worktree overlaps a broad runtime read root")

    read_denied_paths, write_denied_paths = _protected_sandbox_paths(root, home)
    read_paths = {temp_root, home, *read_roots}
    read_filters = " ".join(f"(subpath {_profile_path(path)})" for path in sorted(read_paths, key=str))
    read_denied_filters = " ".join(
        f"(subpath {_profile_path(path)})" for path in sorted(read_denied_paths, key=str)
    )
    write_paths = {temp_root}
    write_filters = " ".join(f"(subpath {_profile_path(path)})" for path in sorted(write_paths, key=str))
    write_denied_filters = " ".join(
        f"(subpath {_profile_path(path)})" for path in sorted(write_denied_paths, key=str)
    )
    worktree_read_filter = (
        f"(require-all (subpath {_profile_path(root)}) "
        f"(require-not (require-any {read_denied_filters})))"
    )
    worktree_write_filter = (
        f"(require-all (subpath {_profile_path(root)}) "
        f"(require-not (require-any {write_denied_filters})))"
    )
    exec_filters = " ".join(
        f"(literal {_profile_path(path)})" for path in sorted(executable_paths, key=str)
    )
    temp_exec_filter = f"(subpath {_profile_path(temp_root)})"

    blocked_read_roots = {
        "/Users",
        "/System/Volumes/Data/Users",
        "/Volumes",
        "/private/var/folders",
        "/var/folders",
        "/private/tmp",
        "/tmp",
        str(Path.home().absolute()),
    }
    try:
        blocked_read_roots.add(str(Path.home().resolve(strict=True)))
    except (OSError, RuntimeError):
        pass
    system_blocked_filters = " ".join(
        f"(subpath {json.dumps(path, ensure_ascii=False)})"
        for path in sorted(blocked_read_roots)
    )
    blocked_filters = f"{system_blocked_filters} {read_denied_filters}"
    metadata_paths = {
        parent
        for path in (root, temp_root, *read_roots)
        for parent in path.parents
    }
    metadata_filters = " ".join(
        f"(literal {_profile_path(path)})" for path in sorted(metadata_paths, key=str)
    )
    # The worktree grants explicitly exclude protected paths; the disposable
    # validation temp root and toolchain are the only other broad read/write roots.
    return "\n".join(
        (
            "(version 1)",
            "(deny default)",
            f"(allow file-read* {read_filters})",
            f"(allow file-read-metadata (subpath {_profile_path(root)}))",
            f"(allow file-read* {worktree_read_filter})",
            "(allow file-read* (require-all (subpath \"/\") "
            f"(require-not (require-any {blocked_filters}))))",
            f"(allow file-write* {write_filters})",
            f"(allow file-write* {worktree_write_filter})",
            f"(allow file-read-metadata {metadata_filters})",
            "(allow file-read* file-write-data (literal \"/dev/null\"))",
            f"(allow process-exec {exec_filters})",
            f"(allow process-exec {temp_exec_filter})",
            "(allow process-fork)",
            "(allow signal (target children))",
            "(allow sysctl-read)",
            "(deny network-outbound)",
            "(deny network-inbound)",
            "(deny network-bind)",
        )
    )


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=1)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass


def _run_bounded_process(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout_seconds: int,
) -> tuple[int, str]:
    try:
        process = subprocess.Popen(
            tuple(argv),
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            shell=False,
            start_new_session=True,
        )
    except OSError as exc:
        return 126, f"validation command could not start ({type(exc).__name__})"

    assert process.stdout is not None
    selector = selectors.DefaultSelector()
    selector.register(process.stdout, selectors.EVENT_READ)
    head = bytearray()
    tail = bytearray()
    dropped = 0
    deadline = time.monotonic() + timeout_seconds

    def _render() -> str:
        if dropped <= 0:
            return head.decode("utf-8", errors="replace")
        marker = f"\n[... validation output truncated: {dropped} bytes omitted ...]\n".encode("utf-8")
        return head.decode("utf-8", errors="replace") + marker.decode("utf-8") + tail.decode(
            "utf-8", errors="replace"
        )

    try:
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                _terminate_process_group(process)
                return 124, "validation command timed out"
            for key, _ in selector.select(timeout=min(0.25, remaining)):
                try:
                    chunk = os.read(key.fileobj.fileno(), 32 * 1024)
                except OSError as exc:
                    _terminate_process_group(process)
                    return 126, f"validation output could not be read ({type(exc).__name__})"
                if not chunk:
                    selector.unregister(key.fileobj)
                    key.fileobj.close()
                    continue
                room = MAX_OUTPUT_HEAD_BYTES - len(head)
                if room > 0:
                    head.extend(chunk[:room])
                    chunk = chunk[room:]
                if not chunk:
                    continue
                tail.extend(chunk)
                if len(tail) > MAX_OUTPUT_TAIL_BYTES:
                    excess = len(tail) - MAX_OUTPUT_TAIL_BYTES
                    del tail[:excess]
                    dropped += excess
        return process.wait(timeout=2), _render()
    except subprocess.TimeoutExpired:
        _terminate_process_group(process)
        return 124, "validation command timed out"
    finally:
        selector.close()
        if process.stdout and not process.stdout.closed:
            process.stdout.close()
        if process.poll() is None:
            _terminate_process_group(process)


def _validation_environment(home: Path, temp_dir: Path) -> dict[str, str]:
    path_parts = [
        str(Path(sys.executable).resolve().parent),
        "/usr/bin",
        "/bin",
    ]
    for name in ("git", "node"):
        executable = shutil.which(name)
        if executable:
            path_parts.insert(1, str(Path(executable).resolve().parent))
    return {
        "PATH": os.pathsep.join(dict.fromkeys(path_parts)),
        "HOME": str(home),
        "TMPDIR": str(temp_dir),
        "XDG_CACHE_HOME": str(temp_dir / "cache"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PI_IMPROVEMENT_VALIDATION_SANDBOXED": "1",
        "PYTHONHASHSEED": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_OPTIONAL_LOCKS": "0",
    }


def _blocked_result(paths: Sequence[str], message: str, exit_code: int = 126) -> ValidationResult:
    command = ("sandbox-exec", "<restricted-profile>", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", *paths)
    return ValidationResult(passed=False, command=command, exit_code=exit_code, output=message)


def run_allowed_validation(worktree: Path, test_paths: Sequence[str]) -> ValidationResult:
    """Run allowlisted tests in an offline OS sandbox, then a fixed Git check."""
    resolved_paths = validate_test_paths(worktree, test_paths)
    root = Path(worktree).resolve(strict=True)
    if sys.platform != "darwin":
        return _blocked_result(test_paths, "blocked: the macOS OS sandbox is unavailable")
    if not SANDBOX_EXECUTABLE.is_file() or not os.access(SANDBOX_EXECUTABLE, os.X_OK):
        return _blocked_result(test_paths, "blocked: sandbox-exec is unavailable")
    git_executable = shutil.which("git")
    if not git_executable:
        return _blocked_result(test_paths, "blocked: the fixed Git validation tool is unavailable")
    python_executable = Path(sys.executable).resolve(strict=True)
    if not python_executable.is_file() or not os.access(python_executable, os.X_OK):
        return _blocked_result(test_paths, "blocked: the Python validation runtime is unavailable")

    with tempfile.TemporaryDirectory(prefix="pi-improvement-validation-") as directory:
        temp_root = Path(directory).resolve(strict=True)
        home = temp_root / "home"
        temp_dir = temp_root / "tmp"
        home.mkdir()
        temp_dir.mkdir()
        (temp_dir / "cache").mkdir()
        env = _validation_environment(home, temp_dir)
        try:
            profile = build_sandbox_profile(root, home, python_executable)
        except (OSError, RuntimeError, ValueError) as exc:
            return _blocked_result(
                test_paths,
                f"blocked: could not build the OS sandbox profile ({type(exc).__name__})",
            )

        relative_paths = tuple(path.relative_to(root).as_posix() for path in resolved_paths)
        ignored_paths = _pytest_ignore_paths(root, home)
        pytest_args = ["-m", "pytest", "-q", "-p", "no:cacheprovider"]
        for ignored_path in ignored_paths:
            pytest_args.extend(("--ignore", ignored_path))
        command = (
            "sandbox-exec",
            "<restricted-profile>",
            "python",
            *pytest_args,
            *relative_paths,
        )
        sandbox_prefix = (str(SANDBOX_EXECUTABLE), "-p", profile, str(python_executable))
        preflight_code, preflight_output = _run_bounded_process(
            (*sandbox_prefix, "-c", "pass"),
            cwd=root,
            env=env,
            timeout_seconds=10,
        )
        if preflight_code != 0:
            message = f"blocked: sandbox profile rejected execution (exit={preflight_code})"
            if preflight_output.strip():
                message += f"\n{preflight_output.strip()}"
            return _blocked_result(test_paths, message[:MAX_OUTPUT_BYTES], preflight_code)

        sandbox_command = (*sandbox_prefix, *pytest_args, *relative_paths)
        test_code, test_output = _run_bounded_process(
            sandbox_command,
            cwd=root,
            env=env,
            timeout_seconds=VALIDATION_TIMEOUT_SECONDS,
        )

        git_command = (
            git_executable,
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "core.pager=cat",
            "diff",
            "--check",
            "--no-ext-diff",
            "--no-textconv",
        )
        diff_code, diff_output = _run_bounded_process(
            git_command,
            cwd=root,
            env=env,
            timeout_seconds=30,
        )

    sections = [f"pytest exit={test_code}", test_output.strip() or "(no output)"]
    sections.extend((f"git diff --check exit={diff_code}", diff_output.strip() or "(no output)"))
    exit_code = test_code if test_code != 0 else diff_code
    return ValidationResult(
        passed=test_code == 0 and diff_code == 0,
        command=command,
        exit_code=exit_code,
        output="\n".join(sections)[:MAX_OUTPUT_BYTES],
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run fixed, sandboxed offline unit-test validation")
    parser.add_argument("--worktree", required=True, type=Path)
    parser.add_argument("--test-path", required=True, action="append", dest="test_paths")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_allowed_validation(args.worktree, args.test_paths)
    except (OSError, RuntimeError, ValueError) as exc:
        result = _blocked_result(args.test_paths, f"blocked: validation input rejected ({type(exc).__name__})")
    sys.stdout.write(json.dumps({
        "passed": result.passed,
        "command": list(result.command),
        "exit_code": result.exit_code,
        "output": result.output,
    }, ensure_ascii=False, separators=(",", ":")) + "\n")
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
