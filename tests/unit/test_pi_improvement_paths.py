from pathlib import Path

from tests.unit.pi_improvement_testkit import resolve_with_node


def test_guard_rejects_parent_absolute_protected_and_escaping_symlink(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("private", encoding="utf-8")
    (root / ".env").write_text("secret", encoding="utf-8")
    (root / "escape.txt").symlink_to(outside)
    (root / "safe.txt").write_text("safe", encoding="utf-8")
    assert resolve_with_node(root, "safe.txt", "read").returncode == 0

    for requested in ("../secret.txt", str(outside), ".git/config", ".env", "escape.txt"):
        result = resolve_with_node(root, requested, "read")
        assert result.returncode != 0, requested


def test_guard_resolves_safe_files_and_new_files_inside_repository(tmp_path):
    root = tmp_path / "worktree"
    nested = root / "src" / "feature"
    nested.mkdir(parents=True)
    source = nested / "module.py"
    source.write_text("safe", encoding="utf-8")

    read_result = resolve_with_node(root, "src/feature/module.py", "read")
    write_result = resolve_with_node(root, "src/feature/new.py", "write")

    assert read_result.returncode == 0
    assert read_result.stdout.strip() == str(source.resolve())
    assert write_result.returncode == 0
    assert write_result.stdout.strip() == str((nested / "new.py").resolve())


def test_guard_rejects_protected_controller_user_data_and_build_paths(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    for path in (
        ".env.local",
        ".gitignore",
        "AGENTS.md",
        "data/portfolio.json",
        "reports/latest.md",
        ".worktrees/run/file.py",
        "dist/bundle.js",
        "scripts/pi_improvement/controller.py",
        "PI-IMPROVEMENT-REPORT.md",
    ):
        result = resolve_with_node(root, path, "write")
        assert result.returncode != 0, path


def test_guard_rejects_symlinked_parent_escape_for_new_file(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "linked").symlink_to(outside, target_is_directory=True)
    result = resolve_with_node(root, "linked/new.txt", "write")
    assert result.returncode != 0


def test_guard_rejects_unknown_operation_and_missing_read_target(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    assert resolve_with_node(root, "file.txt", "delete").returncode != 0
    assert resolve_with_node(root, "missing.txt", "read").returncode != 0
