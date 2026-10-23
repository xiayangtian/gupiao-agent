import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from tests.unit.pi_improvement_testkit import make_git_repo

_REPOSITORY = Path(__file__).resolve().parents[2]
_CORE = _REPOSITORY / "scripts" / "pi_improvement" / "pi_tools_core.mjs"
_TOOL_NAMES = [
    "repo_list",
    "repo_search",
    "repo_read",
    "repo_edit",
    "repo_write",
    "run_validation",
    "submit_round_report",
]

_NODE_SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const { registerImprovementTools } = await import(pathToFileURL(process.argv[1]).href);
const root = process.argv[2];
const pythonExecutable = process.argv[3];
const validationScript = process.argv[4];
const gitExecutable = process.argv[6];
const tools = [];
let active = [];
const lifecycle = new Map();
const Type = {
  Object: (properties, options = {}) => ({ type: 'object', properties, ...options }),
  String: (options = {}) => ({ type: 'string', ...options }),
  Array: (items, options = {}) => ({ type: 'array', items, ...options }),
  Optional: (item) => ({ ...item, optional: true }),
};
const pi = {
  registerTool(tool) { tools.push(tool); },
  on(event, handler) { lifecycle.set(event, handler); },
  setActiveTools(names) { active = names; },
};
registerImprovementTools(pi, {
  root,
  protectedPaths: JSON.parse(process.argv[7] || '[]'),
  roundNumber: 1,
  pythonExecutable,
  gitExecutable,
  validationScript,
}, Type);
const activeDuringLoad = [...active];
const sessionStart = lifecycle.get('session_start');
if (sessionStart) await sessionStart({}, {});
const calls = JSON.parse(process.argv[5] || '[]');
const results = [];
for (const call of calls) {
  const tool = tools.find((item) => item.name === call.name);
  try {
    results.push({ ok: true, result: await tool.execute('test-call', call.args, undefined, undefined, {}) });
  } catch (error) {
    results.push({ ok: false, error: error.message });
  }
}
console.log(JSON.stringify({ tools: tools.map((tool) => tool.name), modes: tools.map((tool) => tool.executionMode), active, activeDuringLoad, sessionStartRegistered: lifecycle.has('session_start'), results }));
"""


def _run_core(root: Path, calls=(), env=None, validation_script: Path | None = None, protected_paths=()):
    node = shutil.which("node")
    git = shutil.which("git")
    assert node and git
    script = validation_script or root / "noop-validation.py"
    process_env = os.environ.copy()
    if env:
        process_env.update(env)
    completed = subprocess.run(
        [node, "--input-type=module", "-e", _NODE_SCRIPT, str(_CORE), str(root), sys.executable, str(script), json.dumps(calls), git, json.dumps(protected_paths)],
        cwd=root,
        env=process_env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _tool_result(payload, index=0):
    return payload["results"][index]


def test_core_registers_only_the_seven_allowlisted_tools():
    root = Path(__file__).resolve().parents[2]
    payload = _run_core(root)
    assert payload["tools"] == _TOOL_NAMES
    assert payload["modes"] == ["sequential"] * len(_TOOL_NAMES)
    assert payload["activeDuringLoad"] == []
    assert payload["sessionStartRegistered"] is True
    assert payload["active"] == _TOOL_NAMES


def test_controller_protected_path_policy_applies_to_all_file_tools(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "private.md").write_text("controller-only", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "private.md"}}], protected_paths=["private.md"])

    assert _tool_result(payload)["ok"] is False
    assert "protected" in _tool_result(payload)["error"]


def test_tool_arguments_cannot_replace_the_controller_supplied_root(tmp_path):
    root = make_git_repo(tmp_path / "inside")
    (root / "note.md").write_text("inside root", encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "note.md").write_text("outside secret", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "note.md", "root": str(outside)}}])

    assert _tool_result(payload)["ok"] is True
    assert _tool_result(payload)["result"]["content"][0]["text"] == "inside root"


def test_repo_list_hides_protected_and_gitignored_entries(tmp_path):
    root = make_git_repo(tmp_path)
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (root / "ignored").mkdir()
    (root / "ignored" / "private.txt").write_text("ignored", encoding="utf-8")
    (root / ".env").write_text("secret", encoding="utf-8")
    (root / "safe.txt").write_text("safe", encoding="utf-8")
    from tests.unit.pi_improvement_testkit import commit_all
    commit_all(root)

    payload = _run_core(root, [{"name": "repo_list", "args": {}}])

    assert _tool_result(payload)["ok"] is True
    listing = _tool_result(payload)["result"]["content"][0]["text"]
    assert "safe.txt" in listing
    assert "ignored/" not in listing
    assert ".env" not in listing
    assert ".git" not in listing


def test_repo_edit_requires_exactly_one_old_text_match(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "notes.md").write_text("repeat and repeat", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_edit", "args": {"path": "notes.md", "oldText": "repeat", "newText": "changed"}}])

    assert _tool_result(payload)["ok"] is False
    assert "exactly one" in _tool_result(payload)["error"]
    assert (root / "notes.md").read_text(encoding="utf-8") == "repeat and repeat"


def test_repo_edit_rejects_overlapping_old_text_matches(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "overlap.txt").write_text("aaa", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_edit", "args": {"path": "overlap.txt", "oldText": "aa", "newText": "b"}}])

    assert _tool_result(payload)["ok"] is False
    assert "exactly one" in _tool_result(payload)["error"]
    assert (root / "overlap.txt").read_text(encoding="utf-8") == "aaa"


def test_repo_read_and_write_reject_protected_files(tmp_path):
    root = make_git_repo(tmp_path)
    (root / ".env").write_text("secret", encoding="utf-8")

    payload = _run_core(root, [
        {"name": "repo_read", "args": {"path": ".env"}},
        {"name": "repo_write", "args": {"path": ".env", "content": "overwritten"}},
    ])

    assert all(not item["ok"] for item in payload["results"])
    assert (root / ".env").read_text(encoding="utf-8") == "secret"


def test_repo_write_atomically_creates_nested_files_and_rejects_ignored_paths(tmp_path):
    root = make_git_repo(tmp_path)
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "ignored").mkdir()
    from tests.unit.pi_improvement_testkit import commit_all
    commit_all(root)

    payload = _run_core(root, [
        {"name": "repo_write", "args": {"path": "src/new.md", "content": "created safely"}},
        {"name": "repo_write", "args": {"path": "ignored/new.md", "content": "must not write"}},
    ])

    assert _tool_result(payload, 0)["ok"] is True
    assert (root / "src" / "new.md").read_text(encoding="utf-8") == "created safely"
    assert _tool_result(payload, 1)["ok"] is False
    assert not (root / "ignored" / "new.md").exists()


def test_repo_read_rejects_files_over_the_tool_result_limit(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "large.txt").write_text("line\n" * 10_000, encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "large.txt"}}])

    assert _tool_result(payload)["ok"] is False
    assert "limit" in _tool_result(payload)["error"]


def test_repo_read_rejects_invalid_utf8(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "invalid.txt").write_bytes(b"\xff\xfe")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "invalid.txt"}}])

    assert _tool_result(payload)["ok"] is False
    assert "UTF-8" in _tool_result(payload)["error"]


def test_repo_search_skips_ignored_protected_oversized_and_symlinked_files(tmp_path):
    root = make_git_repo(tmp_path)
    (root / ".gitignore").write_text("ignored/\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "ignored").mkdir()
    (root / "src" / ".gitignore").write_text("nestedignored/\n", encoding="utf-8")
    (root / "src" / "nestedignored").mkdir()
    (root / "src" / "nestedignored" / "nested.py").write_text("target nested ignored", encoding="utf-8")
    (root / "src" / "match.py").write_text("target is here", encoding="utf-8")
    (root / "ignored" / "skip.py").write_text("target ignored", encoding="utf-8")
    (root / "data").mkdir()
    (root / "data" / "private.py").write_text("target private", encoding="utf-8")
    (root / "src" / "large.py").write_text("target" + "x" * 600_000, encoding="utf-8")
    (root / "src" / "z-many-hits.py").write_text(("target " + "x" * 400 + "\n") * 50, encoding="utf-8")
    outside = tmp_path / "outside.py"
    outside.write_text("target outside", encoding="utf-8")
    (root / "src" / "link.py").symlink_to(outside)
    from tests.unit.pi_improvement_testkit import commit_all
    commit_all(root)

    payload = _run_core(root, [{"name": "repo_search", "args": {"query": "target"}}])

    assert _tool_result(payload)["ok"] is True
    text = _tool_result(payload)["result"]["content"][0]["text"]
    assert "src/match.py" in text
    assert "ignored/skip.py" not in text
    assert "src/nestedignored/nested.py" not in text
    assert "data/private.py" not in text
    assert "src/large.py" not in text
    assert "src/link.py" not in text
    assert len(text.encode("utf-8")) <= 16 * 1024


def test_run_validation_rejects_non_allowlisted_paths_before_launching_script(tmp_path):
    root = make_git_repo(tmp_path)
    marker = tmp_path / "validation-was-run"
    validation_script = tmp_path / "trusted-validation.py"
    validation_script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")

    payload = _run_core(
        root,
        [{"name": "run_validation", "args": {"test_paths": ["../../secret.py"]}}],
        validation_script=validation_script,
    )

    assert _tool_result(payload)["ok"] is False
    assert "tests/unit/test_*.py" in _tool_result(payload)["error"]
    assert not marker.exists()


def test_run_validation_uses_fixed_script_and_minimal_environment(tmp_path):
    root = make_git_repo(tmp_path)
    validation_script = tmp_path / "trusted-validation.py"
    validation_script.write_text(
        "import json, os, sys\n"
        "print(json.dumps({'has_provider_key': 'OPENAI_API_KEY' in os.environ, 'args': sys.argv[1:], 'path': os.environ.get('PATH')}))\n",
        encoding="utf-8",
    )

    payload = _run_core(
        root,
        [{"name": "run_validation", "args": {"test_paths": ["tests/unit/test_safe.py"]}}],
        env={"OPENAI_API_KEY": "must-not-leak"},
        validation_script=validation_script,
    )

    assert _tool_result(payload)["ok"] is True
    validation_text = _tool_result(payload)["result"]["content"][0]["text"]
    output = json.loads(validation_text.split("\n", 1)[1])
    assert "Validation passed" in validation_text
    assert output["has_provider_key"] is False
    assert output["args"] == ["--worktree", str(root), "--test-path", "tests/unit/test_safe.py"]
    allowed_path = list(dict.fromkeys([str(Path(sys.executable).parent), str(Path(shutil.which("git")).parent), str(Path(shutil.which("node")).resolve().parent), "/usr/bin", "/bin"]))
    assert output["path"] == os.pathsep.join(allowed_path)


def test_submit_no_issue_report_can_finish_without_test_paths(tmp_path):
    root = make_git_repo(tmp_path)
    report = {
        "status": "no_issue",
        "title": "no verifiable issue",
        "hypothesis": "the reviewed boundary behaves as specified",
        "acceptance": [],
        "summary": "No additional change is justified.",
        "test_paths": [],
    }
    payload = _run_core(root, [{"name": "submit_round_report", "args": report}])
    assert _tool_result(payload)["ok"] is True
    assert _tool_result(payload)["result"]["terminate"] is True


def test_submit_round_report_blocks_subsequent_tool_actions(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "note.md").write_text("unchanged", encoding="utf-8")
    report = {
        "status": "no_issue",
        "title": "review complete",
        "hypothesis": "no reproducible defect found",
        "acceptance": [],
        "summary": "No change is required.",
        "test_paths": [],
    }

    payload = _run_core(root, [
        {"name": "submit_round_report", "args": report},
        {"name": "repo_write", "args": {"path": "note.md", "content": "must not be written"}},
    ])

    assert _tool_result(payload, 0)["ok"] is True
    assert _tool_result(payload, 1)["ok"] is False
    assert "no further tool calls" in _tool_result(payload, 1)["error"]
    assert (root / "note.md").read_text(encoding="utf-8") == "unchanged"


def test_submit_round_report_terminates_and_accepts_only_one_report(tmp_path):
    root = make_git_repo(tmp_path)
    report = {
        "status": "improved",
        "title": "validated",
        "hypothesis": "a real behavior is wrong",
        "acceptance": ["regression passes"],
        "summary": "fixed the behavior",
        "test_paths": ["tests/unit/test_safe.py"],
    }
    payload = _run_core(root, [
        {"name": "submit_round_report", "args": report},
        {"name": "submit_round_report", "args": report},
    ])

    assert _tool_result(payload, 0)["ok"] is True
    assert _tool_result(payload, 0)["result"]["terminate"] is True
    assert _tool_result(payload, 1)["ok"] is False
    assert "already submitted" in _tool_result(payload, 1)["error"]
