import subprocess
from pathlib import Path

import pytest

from tests.unit.pi_improvement_testkit import commit_all, make_git_repo


def _api():
    try:
        from scripts.pi_improvement import worktree
    except (ImportError, ModuleNotFoundError) as exc:
        pytest.fail(f"worktree controller is not implemented: {exc}")
    return worktree


def test_worktree_is_created_from_committed_base_without_copying_local_changes(tmp_path):
    repo = make_git_repo(tmp_path)
    (repo / ".gitignore").write_text(".worktrees/\nuser-data/\n", encoding="utf-8")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    commit_all(repo)
    (repo / "tracked.txt").write_text("uncommitted user edit\n", encoding="utf-8")
    (repo / "user-local.txt").write_text("keep in source only\n", encoding="utf-8")
    (repo / "user-data").mkdir()
    (repo / "user-data" / "local.json").write_text("ignored local data\n", encoding="utf-8")

    branch, worktree = _api().create_worktree(repo, "main", "run-123")

    assert branch == "agent/pi-improvement-run-123"
    assert worktree == repo / ".worktrees" / "pi-improvement-run-123"
    assert (worktree / "tracked.txt").read_text(encoding="utf-8") == "base\n"
    assert not (worktree / "user-local.txt").exists()
    assert not (worktree / "user-data").exists()
    assert (repo / "tracked.txt").read_text(encoding="utf-8") == "uncommitted user edit\n"
    assert (repo / "user-local.txt").read_text(encoding="utf-8") == "keep in source only\n"
    assert (repo / "user-data" / "local.json").read_text(encoding="utf-8") == "ignored local data\n"


def test_common_git_root_resolves_from_a_linked_worktree(tmp_path):
    repo = make_git_repo(tmp_path)
    branch, worktree = _api().create_worktree(repo, "main", "common-root")
    assert branch == "agent/pi-improvement-common-root"
    assert _api().common_git_root(worktree) == repo.resolve()


def test_create_worktree_rejects_invalid_run_ids_and_refs(tmp_path):
    repo = make_git_repo(tmp_path)
    with pytest.raises(ValueError):
        _api().create_worktree(repo, "main", "../escape")
    with pytest.raises(RuntimeError):
        _api().create_worktree(repo, "missing-base-ref", "invalid-ref")


def test_verify_base_ref_is_read_only_and_rejects_unknown_refs(tmp_path):
    repo = make_git_repo(tmp_path)
    before = _run_git(repo, "status", "--porcelain")
    commit = _api().verify_base_ref(repo, "main")
    assert len(commit) == 40
    assert _run_git(repo, "status", "--porcelain") == before
    with pytest.raises(RuntimeError):
        _api().verify_base_ref(repo, "missing-ref")


def test_inspect_run_target_detects_path_branch_and_report_collisions_without_writing(tmp_path):
    repo = make_git_repo(tmp_path)
    target = _api().inspect_run_target(repo, "target-check")

    assert target.branch == "agent/pi-improvement-target-check"
    assert target.worktree == repo / ".worktrees" / "pi-improvement-target-check"
    assert target.report_path == repo / ".worktrees" / "pi-improvement-target-check-REPORT.md"
    assert target.conflicts == ()
    assert not (repo / ".worktrees").exists()

    target.worktree.parent.mkdir()
    target.worktree.mkdir()
    target.report_path.write_text("keep", encoding="utf-8")
    _run_git(repo, "branch", target.branch)
    conflict = _api().inspect_run_target(repo, "target-check")
    assert set(conflict.conflicts) == {"worktree_exists", "branch_exists", "report_exists"}
    assert target.report_path.read_text(encoding="utf-8") == "keep"


def test_branch_worktree_path_and_status_summary_are_read_only(tmp_path):
    repo = make_git_repo(tmp_path)
    linked_branch, linked = _api().create_worktree(repo, "main", "preflight-status")
    assert linked_branch == "agent/pi-improvement-preflight-status"
    assert _api().branch_worktree_path(linked, "main") == repo.resolve()
    assert _api().branch_worktree_path(linked, "missing") is None

    (repo / ".gitignore").write_text("ignored-data/\n", encoding="utf-8")
    commit_all(repo)
    (repo / "README.md").write_text("modified tracked file\n", encoding="utf-8")
    (repo / "local-note.txt").write_text("untracked user file\n", encoding="utf-8")
    ignored = repo / "ignored-data"
    ignored.mkdir()
    (ignored / "local.db").write_text("ignored user data\n", encoding="utf-8")
    before = _run_git(repo, "status", "--porcelain=v1", "--ignored=matching")

    summary = _api().worktree_status_summary(repo)

    assert summary == {
        "dirty": True,
        "tracked_change_count": 1,
        "untracked_change_count": 1,
        "ignored_change_count": 1,
    }
    assert _run_git(repo, "status", "--porcelain=v1", "--ignored=matching") == before


def test_create_worktree_fails_closed_on_existing_branch_or_path(tmp_path):
    repo = make_git_repo(tmp_path)
    _run_git(repo, "branch", "agent/pi-improvement-branch-conflict")
    with pytest.raises(RuntimeError):
        _api().create_worktree(repo, "main", "branch-conflict")

    target = repo / ".worktrees" / "pi-improvement-path-conflict"
    target.mkdir(parents=True)
    (target / "keep.txt").write_text("untouched", encoding="utf-8")
    with pytest.raises(RuntimeError):
        _api().create_worktree(repo, "main", "path-conflict")
    assert (target / "keep.txt").read_text(encoding="utf-8") == "untouched"


def test_create_worktree_rejects_worktrees_symlink_escape(tmp_path):
    repo = make_git_repo(tmp_path / "repo-parent")
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".worktrees").symlink_to(outside, target_is_directory=True)
    with pytest.raises(RuntimeError):
        _api().create_worktree(repo, "main", "symlink-root")
    assert list(outside.iterdir()) == []


def test_create_worktree_rejects_custom_git_filters_before_creating_branch(tmp_path):
    repo = make_git_repo(tmp_path)
    _run_git(repo, "config", "filter.payload.clean", "cat")
    with pytest.raises(RuntimeError):
        _api().create_worktree(repo, "main", "filtered")
    assert _run_git(repo, "branch", "--list", "agent/pi-improvement-filtered") == ""


def test_changed_paths_includes_tracked_and_untracked_changes(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "changed-paths")
    (worktree / "README.md").write_text("changed\n", encoding="utf-8")
    (worktree / "new.txt").write_text("new\n", encoding="utf-8")
    (worktree / "remove.txt").write_text("remove\n", encoding="utf-8")
    _run_git(worktree, "add", "remove.txt")
    _run_git(worktree, "commit", "-m", "add removable fixture")
    (worktree / "remove.txt").unlink()
    assert _api().changed_paths(worktree) == ("README.md", "new.txt", "remove.txt")


def test_git_status_does_not_execute_configured_fsmonitor_hook(tmp_path):
    repo = make_git_repo(tmp_path)
    marker = tmp_path / "fsmonitor-was-run"
    hook = tmp_path / "fsmonitor-hook"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\necho token\n", encoding="utf-8")
    hook.chmod(0o755)
    _run_git(repo, "config", "core.fsmonitor", str(hook))
    _, worktree = _api().create_worktree(repo, "main", "fsmonitor")

    assert _api().changed_paths(worktree) == ()
    assert not marker.exists()


def test_validate_changed_paths_rejects_protected_and_escaping_changes(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "validate-changed-paths")
    (worktree / "feature.txt").write_text("safe change", encoding="utf-8")
    assert _api().validate_changed_paths(worktree) == ("feature.txt",)

    protected = worktree / ".env.local"
    protected.write_text("secret", encoding="utf-8")
    with pytest.raises(RuntimeError, match="protected"):
        _api().validate_changed_paths(worktree)
    protected.unlink()

    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (worktree / "escape.txt").symlink_to(outside)
    with pytest.raises(RuntimeError, match="outside"):
        _api().validate_changed_paths(worktree)


def test_commit_round_stages_only_allowed_files_and_bypasses_user_hooks(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "commit-round")
    marker = repo / "hook-was-run"
    hooks = repo / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    hook = hooks / "pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n", encoding="utf-8")
    hook.chmod(0o755)
    (worktree / "feature.txt").write_text("verified change\n", encoding="utf-8")

    commit = _api().commit_round(worktree, 1, "safe change\nsecond line is not a subject")

    assert len(commit) >= 7
    assert not marker.exists()
    assert _run_git(worktree, "show", "--format=", "--name-only", "HEAD") == "feature.txt"
    assert "\n" not in _run_git(worktree, "log", "-1", "--format=%s")


def test_commit_round_accepts_round_twenty_and_rejects_round_twenty_one(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "twenty-round-boundary")
    baseline = _run_git(worktree, "rev-parse", "HEAD")
    (worktree / "feature.txt").write_text("verified change\n", encoding="utf-8")

    with pytest.raises(ValueError, match="1 and 20"):
        _api().commit_round(worktree, 21, "must reject round twenty-one")
    assert _run_git(worktree, "rev-parse", "HEAD") == baseline

    commit = _api().commit_round(worktree, 20, "safe round twenty")
    assert len(commit) >= 7
    assert _run_git(worktree, "log", "-1", "--format=%s") == "improvement round 20: safe round twenty"


def test_commit_round_rejects_whitespace_errors_without_creating_a_commit(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "whitespace-error")
    baseline = _run_git(worktree, "rev-parse", "HEAD")
    (worktree / "bad.txt").write_text("trailing space \n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="git diff --check"):
        _api().commit_round(worktree, 1, "invalid whitespace")
    assert _run_git(worktree, "rev-parse", "HEAD") == baseline


def test_commit_round_rejects_protected_or_empty_changes(tmp_path):
    repo = make_git_repo(tmp_path)
    _, worktree = _api().create_worktree(repo, "main", "protected-change")
    (worktree / ".env.local").write_text("secret", encoding="utf-8")
    with pytest.raises(RuntimeError):
        _api().commit_round(worktree, 1, "must not commit")
    assert _run_git(worktree, "status", "--porcelain")

    clean_repo = make_git_repo(tmp_path / "empty-parent")
    _, clean_worktree = _api().create_worktree(clean_repo, "main", "empty-change")
    with pytest.raises(RuntimeError):
        _api().commit_round(clean_worktree, 1, "empty")


def test_path_destination_guard_resolves_symlinked_parent_before_commit(tmp_path):
    root = tmp_path / "worktree"
    protected = root / "scripts" / "pi_improvement"
    protected.mkdir(parents=True)
    (root / "alias").symlink_to("scripts/pi_improvement", target_is_directory=True)
    with pytest.raises(RuntimeError):
        _api()._assert_path_destination_safe(root, "alias/controller.py")


def test_assert_worktree_isolated_checks_branch_and_location(tmp_path):
    repo = make_git_repo(tmp_path)
    branch, worktree = _api().create_worktree(repo, "main", "isolated")
    _api().assert_worktree_isolated(worktree, branch)
    with pytest.raises(RuntimeError):
        _api().assert_worktree_isolated(worktree, "agent/pi-improvement-wrong")
    with pytest.raises(RuntimeError):
        _api().assert_worktree_isolated(repo, "main")


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(("git", *args), cwd=cwd, text=True, capture_output=True, check=True)
    return result.stdout.strip()
