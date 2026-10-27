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
  Integer: (options = {}) => ({ type: 'integer', ...options }),
  Optional: (item) => ({ ...item, optional: true }),
};
const pi = {
  registerTool(tool) { tools.push(tool); },
  on(event, handler) { lifecycle.set(event, handler); },
  setActiveTools(names) { active = names; },
};
try {
  registerImprovementTools(pi, {
    root,
    protectedPaths: JSON.parse(process.argv[7] || '[]'),
    roundNumber: Number(process.argv[8] || '1'),
    maxRounds: Number(process.argv[9] || '20'),
    pythonExecutable,
    gitExecutable,
    validationScript,
  }, Type);
} catch (error) {
  console.log(JSON.stringify({ contextError: error.message }));
  process.exit(0);
}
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
console.log(JSON.stringify({ tools: tools.map((tool) => tool.name), modes: tools.map((tool) => tool.executionMode), schemas: Object.fromEntries(tools.map((tool) => [tool.name, tool.parameters])), active, activeDuringLoad, sessionStartRegistered: lifecycle.has('session_start'), results }));
"""


_CONTEXT_SCRIPT = r"""
import { pathToFileURL } from 'node:url';
const { readTrustedContext } = await import(pathToFileURL(process.argv[1]).href);
console.log(JSON.stringify(readTrustedContext(JSON.parse(process.argv[2]))));
"""


def _read_context(root: Path, env):
    node = shutil.which("node")
    assert node
    completed = subprocess.run(
        [node, "--input-type=module", "-e", _CONTEXT_SCRIPT, str(_CORE), json.dumps(env)],
        cwd=root,
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return json.loads(completed.stdout)


def _run_core(
    root: Path, calls=(), env=None, validation_script: Path | None = None,
    protected_paths=(), round_number=1, max_rounds=20,
):
    node = shutil.which("node")
    git = shutil.which("git")
    assert node and git
    script = validation_script or root / "noop-validation.py"
    process_env = os.environ.copy()
    if env:
        process_env.update(env)
    completed = subprocess.run(
        [
            node, "--input-type=module", "-e", _NODE_SCRIPT, str(_CORE), str(root),
            sys.executable, str(script), json.dumps(calls), git, json.dumps(protected_paths),
            str(round_number), str(max_rounds),
        ],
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


def test_extension_context_uses_the_controller_supplied_round_limit():
    root = Path(__file__).resolve().parents[2]
    context = _read_context(root, {
        "PI_IMPROVEMENT_ROOT": str(root),
        "PI_IMPROVEMENT_ROUND": "6",
        "PI_IMPROVEMENT_MAX_ROUNDS": "20",
        "PI_IMPROVEMENT_PYTHON": sys.executable,
        "PI_IMPROVEMENT_GIT": shutil.which("git"),
        "PI_IMPROVEMENT_VALIDATION_SCRIPT": str(root / "scripts" / "pi_improvement" / "validation.py"),
        "PI_IMPROVEMENT_PROTECTED_PATHS": "[]",
    })

    assert context["roundNumber"] == 6
    assert context["maxRounds"] == 20


def test_core_accepts_round_six_and_twenty_with_twenty_round_context():
    root = Path(__file__).resolve().parents[2]
    for round_number in (6, 20):
        payload = _run_core(root, round_number=round_number, max_rounds=20)
        assert "contextError" not in payload
        assert payload["tools"] == _TOOL_NAMES


def test_core_rejects_rounds_outside_the_controller_supplied_limit():
    root = Path(__file__).resolve().parents[2]
    for round_number, max_rounds in ((21, 20), (1, 0)):
        payload = _run_core(root, round_number=round_number, max_rounds=max_rounds)
        assert payload.get("contextError")


def test_core_registers_only_the_seven_allowlisted_tools():
    root = Path(__file__).resolve().parents[2]
    payload = _run_core(root)
    assert payload["tools"] == _TOOL_NAMES
    assert payload["modes"] == ["sequential"] * len(_TOOL_NAMES)
    assert payload["activeDuringLoad"] == []
    assert payload["sessionStartRegistered"] is True
    assert payload["active"] == _TOOL_NAMES
    repo_read_schema = payload["schemas"]["repo_read"]["properties"]
    assert repo_read_schema["start_line"]["type"] == "integer"
    assert repo_read_schema["start_line"]["minimum"] == 1
    assert repo_read_schema["max_lines"]["type"] == "integer"
    assert repo_read_schema["max_lines"]["maximum"] == 250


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


def test_repo_edit_supports_a_large_source_file_with_unique_exact_replacement(tmp_path):
    root = make_git_repo(tmp_path)
    original = "header\n" + "x" * (245 * 1024) + "\nunique-needle\nfooter\n"
    target = root / "large-source.py"
    target.write_text(original, encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_edit", "args": {"path": "large-source.py", "oldText": "unique-needle", "newText": "replacement"}}])

    updated = target.read_text(encoding="utf-8")
    assert _tool_result(payload)["ok"] is True
    assert "unique-needle" not in updated
    assert updated.count("replacement") == 1
    assert updated.startswith("header\n") and updated.endswith("\nfooter\n")


def test_repo_edit_rejects_files_over_its_separate_edit_limit(tmp_path):
    root = make_git_repo(tmp_path)
    content = "needle" + "x" * (321 * 1024)
    target = root / "too-large.py"
    target.write_text(content, encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_edit", "args": {"path": "too-large.py", "oldText": "needle", "newText": "changed"}}])

    assert _tool_result(payload)["ok"] is False
    assert "editable text file" in _tool_result(payload)["error"]
    assert target.read_text(encoding="utf-8") == content


def test_repo_write_keeps_its_existing_128k_limit(tmp_path):
    root = make_git_repo(tmp_path)
    payload = _run_core(root, [{"name": "repo_write", "args": {"path": "too-large.md", "content": "x" * (128 * 1024 + 1)}}])

    assert _tool_result(payload)["ok"] is False
    assert "write limit" in _tool_result(payload)["error"]
    assert not (root / "too-large.md").exists()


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


def test_repo_read_returns_a_bounded_first_chunk_for_large_files(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "large.txt").write_text("\n".join(f"line-{index}-{'x' * 40}" for index in range(1, 1001)), encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "large.txt"}}])

    result = _tool_result(payload)["result"]
    text = result["content"][0]["text"]
    assert _tool_result(payload)["ok"] is True
    assert "Lines 1-250 of 1000" in text
    assert "1: line-1" in text
    assert "250: line-250" in text
    assert "251: line-251" not in text
    assert result["details"]["truncated"] is True


def test_repo_read_accepts_one_based_line_ranges(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "large.txt").write_text("\n".join(f"line-{index}" for index in range(1, 1001)), encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "large.txt", "start_line": 3, "max_lines": 2}}])

    result = _tool_result(payload)["result"]
    text = result["content"][0]["text"]
    assert _tool_result(payload)["ok"] is True
    assert "Lines 3-4 of 1000" in text
    assert "3: line-3" in text
    assert "4: line-4" in text
    assert "2: line-2" not in text
    assert "5: line-5" not in text
    assert result["details"]["startLine"] == 3
    assert result["details"]["endLine"] == 4


def test_repo_read_counts_newline_terminated_lines_without_an_extra_blank_line(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "notes.txt").write_text("alpha\nbeta\n", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "notes.txt", "max_lines": 250}}])

    text = _tool_result(payload)["result"]["content"][0]["text"]
    assert _tool_result(payload)["ok"] is True
    assert "Lines 1-2 of 2" in text
    assert "2: beta" in text
    assert "3:" not in text


def test_repo_read_rejects_invalid_line_ranges(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "notes.txt").write_text("one\ntwo\n", encoding="utf-8")

    payload = _run_core(root, [
        {"name": "repo_read", "args": {"path": "notes.txt", "start_line": 0}},
        {"name": "repo_read", "args": {"path": "notes.txt", "max_lines": 251}},
        {"name": "repo_read", "args": {"path": "notes.txt", "start_line": 1.5}},
    ])

    assert all(not item["ok"] for item in payload["results"])
    assert all("start_line" in item["error"] or "max_lines" in item["error"] for item in payload["results"])


def test_repo_read_rejects_a_single_line_larger_than_the_response_budget(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "long-line.txt").write_text("x" * (30 * 1024), encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "long-line.txt"}}])

    assert _tool_result(payload)["ok"] is False
    assert "single line" in _tool_result(payload)["error"]


def test_repo_read_preserves_encoded_result_limit_for_small_files(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "escaped.txt").write_text("\x01" * 6000, encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_read", "args": {"path": "escaped.txt"}}])

    assert _tool_result(payload)["ok"] is False
    assert "result limit" in _tool_result(payload)["error"]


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


def test_repo_search_accepts_a_specific_file_path(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "src").mkdir()
    (root / "src" / "match.py").write_text("target first", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_search", "args": {"query": "target", "path": "src/match.py"}}])

    assert _tool_result(payload)["ok"] is True
    result = _tool_result(payload)["result"]
    text = result["content"][0]["text"]
    assert "src/match.py:1: target first" in text
    assert result["details"]["inspectedFiles"] == 1


def test_repo_search_applies_ignore_rules_to_explicit_file_paths(tmp_path):
    root = make_git_repo(tmp_path)
    (root / ".gitignore").write_text("src/ignored.py\n", encoding="utf-8")
    (root / "src").mkdir()
    (root / "src" / "ignored.py").write_text("target should stay hidden", encoding="utf-8")

    payload = _run_core(root, [{"name": "repo_search", "args": {"query": "target", "path": "src/ignored.py"}}])

    assert _tool_result(payload)["ok"] is True
    result = _tool_result(payload)["result"]
    assert result["content"][0]["text"] == "(file ignored)"
    assert result["details"]["inspectedFiles"] == 0


def test_repo_search_rejects_a_symlink_as_the_explicit_file_target(tmp_path):
    root = make_git_repo(tmp_path)
    (root / "src").mkdir()
    target = root / "src" / "target.py"
    target.write_text("target content", encoding="utf-8")
    (root / "src" / "alias.py").symlink_to(target)

    payload = _run_core(root, [{"name": "repo_search", "args": {"query": "target", "path": "src/alias.py"}}])

    assert _tool_result(payload)["ok"] is False
    assert "symbolic link" in _tool_result(payload)["error"]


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
