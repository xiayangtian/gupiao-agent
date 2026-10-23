# Pi CLI 有界代码改进闭环实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 实现一个显式启动、最多五轮、只在隔离 Git worktree 内工作的 Pi CLI 改进控制器；用户审查前不合并、推送或重启服务。

**Architecture:** Python 控制器拥有 Git、超时、验证和报告权限；显式加载的 Pi JavaScript/TypeScript 扩展只暴露路径受限的仓库文件工具、结构化轮次报告工具和固定离线验证工具。Pi 以 JSON CLI 子进程运行，控制器在验证通过后才提交单轮结果。

**Tech Stack:** Python 标准库（`dataclasses`、`argparse`、`subprocess`、`pathlib`、`typing`）、现有 pytest 环境、Node.js 与本机 Pi CLI；不新增运行时依赖。macOS 验证进程使用 `/usr/bin/sandbox-exec`，缺少可用 OS 沙箱时 fail closed。

**Spec:** `docs/superpowers/specs/2026-10-22-pi-improvement-loop-design.md`（§2–§7）

## 实施工作区（计划获批后）

- Branch: `feat/pi-improvement-loop`
- Worktree: 主仓库根目录 `.worktrees/pi-improvement-loop`
- 起点为已批准设计/计划文档分支 `docs/pi-improvement-memory-design` 的提交；阶段 1 代码保持独立分支，用户审查前不合入 `main`。
- 计划获批且创建实施 worktree 前，将阶段 1 设计台账状态改为 `实施中` 并记录分支名；同步更新全局任务台账。阶段 1 完成但未合入时不得标为 `已实现`。

## Global Constraints

- 最多 5 个改进轮次；每轮最多 1 次修复重试；无可验证问题、超时、工具协议异常或修复失败时停止。
- Pi 不得使用任意 shell、MCP、自动发现的扩展或任意网络工具；Git/提交/验证由外层控制器执行。
- Pi 文件工具只读写已创建 worktree 中受允许的路径；拒绝 `.git`、密钥、用户数据、控制器安全代码和符号链接越界。
- 验证仅运行 `tests/unit/` 下显式选择的 pytest 文件及固定静态检查；移除 Provider/生产凭据、网络访问和生产配置。
- 不可用 OS 沙箱时不得运行项目测试；不启动项目服务、不调用项目 Provider。
- 保留隔离分支/worktree和报告；不自动 merge、push、deploy、restart 或删除用户文件。
- 开发测试使用假的 Pi 子进程，不发真实 Pi/provider 请求。

---

## 文件结构与责任

- `scripts/pi_improvement/__init__.py`：包入口和公共版本常量。
- `scripts/pi_improvement/models.py`：不可变配置、轮次结果、验证结果和最终报告类型。
- `scripts/pi_improvement/worktree.py`：固定参数 Git worktree、提交、diff 与状态操作。
- `scripts/pi_improvement/repo_path_guard.mjs`：纯 Node.js 仓库内路径解析与保护策略，无 Pi 依赖，便于直接测试。
- `scripts/pi_improvement/pi_tools_core.mjs`：无 Pi 包依赖的工具注册/执行核心，允许用 fake ExtensionAPI 做离线测试。
- `scripts/pi_improvement/pi_tools.ts`：Pi 扩展薄入口；注入 Pi TypeBox `Type` 与可信上下文，委托 core 注册 `repo_list`、`repo_search`、`repo_read`、`repo_edit`、`repo_write`、`run_validation`、`submit_round_report`。
- `scripts/pi_improvement/pi_runner.py`：Pi JSON CLI 启动、超时、输出事件解析和结构化轮次结果。
- `scripts/pi_improvement/validation.py`：`tests/unit/` 路径 allowlist、环境清理、macOS 沙箱 profile 和 pytest/static-check 执行。
- `scripts/pi_improvement/controller.py`：有界轮次状态机、一次修复重试、通过后提交和停止策略。
- `scripts/pi_improvement/reporting.py`：无私有思维链的 Markdown 运行报告。
- `scripts/pi_improvement/cli.py`：`argparse` 用户入口。
- `tests/unit/test_pi_improvement_paths.py`：文件路径及符号链接安全回归。
- `tests/unit/test_pi_improvement_worktree.py`：临时 Git 仓库 worktree 与提交隔离回归。
- `tests/unit/test_pi_improvement_runner.py`：假的 Pi CLI JSON/错误/超时 fixture。
- `tests/unit/test_pi_improvement_validation.py`：命令白名单、环境清理及沙箱 profile 回归。
- `tests/unit/test_pi_improvement_controller.py`：轮次上限、停止、重试、提交与报告行为。
- `tests/unit/test_pi_improvement_cli.py`：CLI 参数、无效配置和调用入口回归。
- `tests/unit/pi_improvement_testkit.py`：临时 Git 仓库、Node 路径调用、fake Pi 子进程、fake loop dependencies 和确定性报告的共享测试 helper。
- `docs/pi-improvement-loop.md`：在功能分支记录调用方式、安全边界和报告位置；`README.md` 与 `docs/FEATURE-CATALOG.md` 只在用户批准且实际合入后更新。
- `docs/FEATURE-CATALOG.md` 与 `docs/superpowers/DESIGN-REGISTRY.md`：按阶段实际交付状态更新；不将阶段 2 记为已实现。

## Task 1: 配置、数据模型与 CLI 参数契约

**Files:**
- Create: `scripts/pi_improvement/__init__.py`
- Create: `scripts/pi_improvement/models.py`
- Create: `scripts/pi_improvement/cli.py`
- Create: `tests/unit/pi_improvement_testkit.py`
- Test: `tests/unit/test_pi_improvement_cli.py`

**Interfaces:**
- `RunConfig(goal: str, base_ref: str, context_files: tuple[Path, ...] = (), max_rounds: int = 5, round_timeout_seconds: int = 1200, run_id: str | None = None)`；goal 上限共享 `MAX_GOAL_CHARS = 6000`，避免创建 worktree 后才因目标过长失败；`models.py` 显式导入 `Path`、`Literal`、`Sequence` 与 dataclass 工具。
- `UsageRecord(input_tokens: int | None, output_tokens: int | None, cost_usd: float | None, status: Literal["reported", "unknown"])`。
- `RoundReport(status: Literal["improved", "no_issue", "blocked"], title: str, hypothesis: str, acceptance: tuple[str, ...], summary: str, test_paths: tuple[str, ...], usage: UsageRecord)`
- `ValidationResult(passed: bool, command: tuple[str, ...], exit_code: int, output: str)`
- `RunReport(run_id: str, goal: str, branch: str, worktree: Path, rounds: tuple[RoundReport, ...], stop_reason: str, commits: tuple[str, ...], report_path: Path, round_changes: tuple[tuple[str, ...], ...] = (), pi_usage: tuple[UsageRecord, ...] = (), uncommitted_paths: tuple[str, ...] | None = None)`
- `build_parser() -> argparse.ArgumentParser`、`parse_cli_args(argv: Sequence[str] | None) -> argparse.Namespace` 与 `main(argv: Sequence[str] | None = None) -> int`；参数解析/目标条件校验在 Task 1 完成，预检查和运行分派在 Task 7 接线，避免中间阶段触发实际运行。

- `FakeLoopDependencies` 按 `LoopDependencies` 接口实现 `pi_reports`、`validation_results`、`pi_invocations` 与 `commit_count`，队列式返回预设结果，并为每次测试使用临时 Git 仓库；这些 helper 不启动真实 Pi 或访问真实 Provider。
- helper 行为与签名：`make_git_repo(tmp_path: Path) -> Path` 初始化 `main` 临时仓库并设置测试作者；`commit_all(repo: Path) -> str` 仅提交该临时仓库变更；`resolve_with_node(root: Path, requested: str, operation: str) -> CompletedProcess[str]` 使用 `node --input-type=module -e` 调用 `.mjs` 路径解析函数；`make_fake_pi(tmp_path: Path, events: list[dict], exit_code: int = 0, sleep_seconds: float = 0) -> Path` 写入可记录 argv、按给定顺序打印 JSONL、可控退出码/延迟的 Python 可执行 stub；`fake_extension(tmp_path: Path) -> Path` 在固定路径 `scripts/pi_improvement/pi_tools.ts` 创建 fixture；`fake_pi_recorded_args(tmp_path: Path) -> list[str]` 读取 stub 记录的 argv；`valid_submit_round_report() -> list[dict]` 返回包含 `message_end` 中结构化 `toolCall` 与对应成功 `tool_execution_end` 的两条 JSONL event；`make_fake_dependencies(tmp_path: Path, pi_reports: list[RoundReport], validation_results: list[ValidationResult]) -> tuple[Path, FakeLoopDependencies]`；`config(**overrides) -> RunConfig`、`improved_report(index: int) -> RoundReport`、`passed() -> ValidationResult`、`success_report() -> RunReport` 构造确定性 dataclass 值。

- [x] **Step 1: 写参数边界失败测试**

```python
def test_max_rounds_is_clamped_to_one_through_five():
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["--goal", "目标", "--max-rounds", "6"])
    assert parser.parse_args(["--goal", "目标"]).max_rounds == 5
```

- [x] **Step 2: 运行该测试确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_cli.py::test_max_rounds_is_clamped_to_one_through_five -q`
Expected: FAIL，因为 CLI/parser 尚不存在。

- [x] **Step 3: 添加模型和参数解析**

在 `models.py` 中用 `dataclass(frozen=True)` 定义上述类型；在 `tests/unit/pi_improvement_testkit.py` 实现前述 helper，fake Pi 仅输出给定 JSONL 并记录 argv；`cli.py` 使用标准库 `argparse`，提供必填 `--goal` 或 `--goal-file`（二选一）、零个或多个 `--context-file`、`--base-ref`（默认 `main`）、`--max-rounds`（1 至 5，默认 5）、`--round-timeout-seconds`（正整数，默认 1200）、可选 `--run-id` 及只读 `--preflight`。真实可执行文件固定通过 `shutil.which("pi")` 解析，不提供自定义命令入口。goal/context 文件必须位于启动 CLI 的仓库目录内、通过同一受保护路径校验，且不能经符号链接逃逸。正常运行拒绝空目标和同时提供两种目标输入；`--preflight` 可不提供目标，但不能同时带目标文本/文件。Task 1 完成 parser 与目标条件校验，预检查和控制器分派在 Task 7 实现。拒绝超出轮数上限和非正超时。`--run-id` 只接受 `[a-z0-9][a-z0-9-]{0,50}`，冲突时 fail closed。预检查只核对基线/工具/沙箱前置条件，不创建 worktree 或调用模型。

- [x] **Step 4: 运行 CLI 单测**

Run: `python3 -m pytest tests/unit/test_pi_improvement_cli.py -q`
Expected: PASS；参数边界、默认值和错误输入均覆盖。

- [x] **Step 5: 提交**

```bash
git add scripts/pi_improvement/__init__.py scripts/pi_improvement/models.py scripts/pi_improvement/cli.py tests/unit/test_pi_improvement_cli.py
git commit -m "feat: define bounded improvement loop CLI"
```

## Task 2: 临时 Git 仓库与 worktree 控制

**Files:**
- Create: `scripts/pi_improvement/worktree.py`
- Test: `tests/unit/test_pi_improvement_worktree.py`

**Interfaces:**
- `common_git_root(repo_root: Path) -> Path`：通过 `git rev-parse --git-common-dir` 解析主仓库根目录。
- `create_worktree(repo_root: Path, base_ref: str, run_id: str) -> tuple[str, Path]`
- `changed_paths(worktree: Path) -> tuple[str, ...]`
- `commit_round(worktree: Path, round_number: int, summary: str) -> str`
- `assert_worktree_isolated(worktree: Path, expected_branch: str) -> None`

- [x] **Step 1: 写冲突和基线隔离失败测试**

```python
def test_worktree_is_created_from_committed_base_without_copying_untracked(tmp_path):
    repo = make_git_repo(tmp_path)
    (repo / "tracked.txt").write_text("base", encoding="utf-8")
    commit_all(repo)
    (repo / "tracked.txt").write_text("uncommitted user edit", encoding="utf-8")
    (repo / "user-local.txt").write_text("keep in source only", encoding="utf-8")
    branch, worktree = create_worktree(repo, "main", "run-123")
    assert branch == "agent/pi-improvement-run-123"
    assert (worktree / "tracked.txt").read_text(encoding="utf-8") == "base"
    assert not (worktree / "user-local.txt").exists()
    assert (repo / "tracked.txt").read_text(encoding="utf-8") == "uncommitted user edit"
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_worktree.py::test_worktree_is_created_from_committed_base_without_copying_untracked -q`
Expected: FAIL，因为 worktree helper 尚不存在。

- [x] **Step 3: 实现固定参数 Git 操作**

用 `subprocess.run([...], cwd=repo_root, shell=False, check=False)` 执行固定 Git 子命令；每次调用均禁用 hooks。通过 `git rev-parse --git-common-dir` 读取 common dir：相对值按 `repo_root` 解析、绝对值直接规范化，再取其父目录作为主仓库根目录。目标 worktree 一律放在该根目录 `.worktrees/` 下，不嵌套到当前 linked worktree；若 `.worktrees` 是符号链接、解析到仓库外或权限不可写，则拒绝启动。确认 base ref 可解析并基于其已提交 HEAD 创建 worktree；即使 main worktree 有 tracked/untracked/ignored 本地改动，也绝不暂存、复制、重置或覆盖这些改动；新 worktree 仅包含 committed base 内容。预检查使用 `git config --get-regexp '^filter\.'` 拒绝任一 scope 中会在 `git add` 时执行的自定义 filter 配置；所有 Git 调用均设置 `core.hooksPath=/dev/null`、`core.fsmonitor=false` 并禁用自动 GC/maintenance，避免 hooks/fsmonitor 外部命令；diff 检查禁用 external diff/textconv，commit 额外禁用签名。分支名固定为 `f"agent/pi-improvement-{run_id}"`；worktree 路径固定为 `common_git_root(repo_root) / ".worktrees" / f"pi-improvement-{run_id}"`；已存在的分支/路径直接失败，不覆盖。提交前检查所有 tracked/untracked 变更路径，拒绝任何受保护路径，只 stage 已逐项验证的文件路径。提交执行 `git -c core.hooksPath=/dev/null -c commit.gpgsign=false commit`，避免运行用户 hooks；并验证 `git diff --check` 成功。commit message 使用轮次号和经长度限制的摘要。

- [x] **Step 4: 覆盖失败边界并运行**

增加分支/目录冲突、无效 ref、Git 命令失败、commit 失败、tracked/untracked 本地修改保留且不被复制、worktree branch 不匹配测试。

Run: `python3 -m pytest tests/unit/test_pi_improvement_worktree.py -q`
Expected: PASS，所有 Git 操作只落在临时测试仓库或新 worktree。

- [x] **Step 5: 提交**

```bash
git add scripts/pi_improvement/worktree.py tests/unit/test_pi_improvement_worktree.py
git commit -m "feat: isolate improvement runs in git worktrees"
```

## Task 3: 路径受限的 Pi 文件工具

**Files:**
- Create: `scripts/pi_improvement/repo_path_guard.mjs`
- Create: `scripts/pi_improvement/pi_tools_core.mjs`
- Create: `scripts/pi_improvement/pi_tools.ts`
- Create: `tests/unit/test_pi_improvement_paths.py`
- Create: `tests/unit/test_pi_improvement_tools.py`

**Interfaces:**
- `resolveRepoPath(root: string, requested: string, operation: "read" | "write"): string`：规范化并返回 worktree 内绝对路径；越界/保护路径/不允许的符号链接一律抛 `PathPolicyError`。
- `registerImprovementTools(pi: ExtensionAPI, context: RunToolContext, Type: TypeBox): void`：只注册列目录、搜索、读、精确文本编辑、写文件、固定验证和结构化轮次报告工具；实现位于 `.mjs` core，`.ts` wrapper 只导入 `Type` 并调用 core。
- `RunToolContext(root: string, protectedPaths: readonly string[], roundNumber: number, pythonExecutable: string, gitExecutable: string, validationScript: string)`。`gitExecutable` 是外层控制器解析的绝对可执行文件路径，Git 子命令只允许 `check-ignore`/`ls-files` 固定参数、`shell: false` 和剥离全局配置/用户 PATH 的最小环境。`run_validation` 只能以 `shell: false` 启动该固定 Python 脚本，传入 worktree 和经 allowlist 校验的测试路径；子进程 PATH 只包含控制器提供 Python/Git 目录和固定系统目录，不继承 Pi provider secrets。

- [x] **Step 1: 写路径越界与符号链接失败测试**

```python
def test_guard_rejects_parent_absolute_protected_and_escaping_symlink(tmp_path):
    root = tmp_path / "worktree"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    (root / "escape.txt").symlink_to(outside)
    for path in ("../secret.txt", str(outside), ".git/config", ".env", "escape.txt"):
        assert resolve_with_node(root, path, "read").returncode != 0
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_paths.py::test_guard_rejects_parent_absolute_protected_and_escaping_symlink -q`
Expected: FAIL，因为路径 guard 尚不存在。

- [x] **Step 3: 实现纯 Node 路径策略与显式 Pi 扩展**

在 `.mjs` 中用 `path.resolve`/`realpath` 校验候选路径，拒绝绝对输入、`..`、worktree 外路径、`.git`、`.env*`、`data/`、`reports/`、`.worktrees/`、缓存/构建目录、`PI-IMPROVEMENT-REPORT.md`、`scripts/pi_improvement/` 控制器、所有 `AGENTS.md`、`.gitattributes`、`.gitignore`、`.gitmodules` 及任何最终路径解析到受保护目录的 symlink。新建文件须逐级 realpath 最近已存在父目录并确认其仍在 worktree 内。Pi 扩展只读取控制器提供的 `RunToolContext`，不能从用户参数替换 root 或 protected list；`repo_search` 通过 Node fs 遍历并跳过保护路径、超大文件及 ignored 路径，不运行外部命令；不注册 `bash`、MCP、通用子进程或动态扩展工具。精确替换要求 oldText 唯一；对读取/写入字节数、搜索命中数和目录枚举深度设上限，并将工具输出限制在 Pi 可接受大小；创建新文件时先用控制器提供的绝对 Git 可执行文件运行固定参数 `check-ignore --no-index` 检查并拒绝被忽略路径；所有写入在检查父目录和最终目标后原子落盘。`submit_round_report` 只接受单次 schema 合法输入，并返回 Pi terminal tool result，使本轮立即结束。

- [x] **Step 4: 验证工具表与路径策略**

增加 root 注入、重复 oldText、只读保护文件、写保护文件、合法嵌套路径、创建新文件、编码错误与工具列表测试。`test_pi_improvement_tools.py` 以 Node fake `ExtensionAPI` 和 fake `Type` 导入 `.mjs` core，断言只注册七个允许工具；`setActiveTools` 必须在 `session_start` runtime hook 中调用，不得在扩展 factory 加载期调用；路径测试通过 Node 子进程对 `.mjs` 导出执行，不加载 Pi 或调用 Provider。

Run: `python3 -m pytest tests/unit/test_pi_improvement_paths.py -q`
Expected: PASS。

- [x] **Step 5: 提交**

```bash
git add scripts/pi_improvement/repo_path_guard.mjs scripts/pi_improvement/pi_tools_core.mjs scripts/pi_improvement/pi_tools.ts tests/unit/test_pi_improvement_paths.py tests/unit/test_pi_improvement_tools.py
git commit -m "feat: scope Pi repository tools to worktree paths"
```

## Task 4: Pi JSON runner 与结构化轮次收尾

**Files:**
- Create: `scripts/pi_improvement/pi_runner.py`
- Create: `tests/unit/test_pi_improvement_runner.py`

**Interfaces:**
- `resolve_pi_cli() -> Path`：只解析 PATH 中名为 `pi` 的可执行文件并执行无模型请求的版本检查。
- `run_pi_round(worktree: Path, extension: Path, goal: str, context_files: Sequence[Path], previous_result: str, round_number: int, timeout_seconds: int, pi_executable: Path) -> RoundReport`
- `RoundReport` 必须从 `submit_round_report` 工具的 JSON 输入及可用 usage 元数据构建；不将 assistant 私有思维链、完整 stdout/stderr 或原始会话 transcript 写入日志或报告。

- [x] **Step 1: 写 fake Pi JSON 成功/失败/超时测试**

```python
def test_runner_uses_json_one_shot_and_parses_structured_round_report(tmp_path):
    fake_pi = make_fake_pi(tmp_path, events=valid_submit_round_report())
    result = run_pi_round(tmp_path, fake_extension(tmp_path), "目标", (), "", 1, 30, fake_pi)
    assert result.status == "improved"
    assert result.title == "可验证的修复"
    args = fake_pi_recorded_args(tmp_path)
    tools = args[args.index("--tools") + 1].split(",")
    assert "bash" not in tools
    assert tools[-1] == "submit_round_report"
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_runner.py::test_runner_uses_json_one_shot_and_parses_structured_round_report -q`
Expected: FAIL，因为 runner 尚不存在。

- [x] **Step 3: 实现显式 CLI 命令与 JSONL 解析**

定义 `TOOL_NAMES = ("repo_list", "repo_search", "repo_read", "repo_edit", "repo_write", "run_validation", "submit_round_report")`。调用 `resolve_pi_cli()` 得到 `pi_executable`，以参数数组启动：`argv = [str(pi_executable), "--mode", "json", "--print", "--no-session", "--no-mcp", "--no-extensions", "--no-skills", "--no-prompt-templates", "--no-context-files", "--extension", str(extension), "--tools", ",".join(TOOL_NAMES), "--append-system-prompt", fixed_policy, prompt]`。`fixed_policy` 包含已审阅的安全契约及从 `base_ref:AGENTS.md` 读取的可信仓库规则；`prompt` 合并目标、被限制在仓库内的 context file 内容、轮次号和前轮结果。不得用 shell 拼接。CLI `--tools` 使用固定 allowlist；扩展在 Pi runtime 已启动后的 `session_start` hook 中以 `pi.setActiveTools(TOOL_NAMES)` 再次限制模型可见工具，不得在 extension factory 加载期调用 action method；普通 built-in tools 不启用。从 `message_end.message.content` 中提取唯一 `submit_round_report` toolCall，并按 `toolCall.id` 关联确认 `tool_execution_end.isError == false`；普通 assistant 文本不能作为成功证据。保留用户 Pi provider/model 配置，但不加载其他扩展/工具；cwd 固定为 worktree。超时则 terminate 后 kill 子进程组并返回明确失败。收到唯一且 schema 合法的 `submit_round_report` 成功 tool result 后，runner 立即终止 Pi 进程组，防止同一轮再触发模型 follow-up。解析 JSONL 时只接受恰好一个 schema 合法的 `submit_round_report`；缺失、重复、错误 JSON、非终结结果后的非零退出、拒绝 tool protocol 或被超时打断均报错停止。

- [x] **Step 4: 运行 fake process 回归**

覆盖 JSON event chunks、assistant 普通文本不作为成功依据、错误结构、多个提交、异常退出、超时与命令参数固定性。

Run: `python3 -m pytest tests/unit/test_pi_improvement_runner.py -q`
Expected: PASS，测试通过 fake Pi，不访问真实 provider。

- [x] **Step 5: 提交**

```bash
git add docs/superpowers/plans/2026-10-22-pi-improvement-loop.md scripts/pi_improvement/pi_runner.py tests/unit/pi_improvement_testkit.py tests/unit/test_pi_improvement_runner.py
git commit -m "feat: run Pi rounds through structured JSON CLI"
```

## Task 5: 隔离验证器和受限测试工具

**Files:**
- Create: `scripts/pi_improvement/validation.py`
- Create: `tests/unit/test_pi_improvement_validation.py`
- Modify: `scripts/pi_improvement/pi_tools_core.mjs`
- Modify: `tests/unit/test_pi_improvement_tools.py`

**Interfaces:**
- `validate_test_paths(worktree: Path, paths: Sequence[str]) -> tuple[Path, ...]`：仅接受存在的 `tests/unit/test_*.py` 路径，拒绝 option-like、绝对路径、父目录、symlink escape 和其他测试目录。
- `run_allowed_validation(worktree: Path, paths: Sequence[str]) -> ValidationResult`：先对每条路径执行 allowlist 校验，以 `sandbox-exec -p <profile> sys.executable -m pytest -q <relative paths>` 执行；先运行无副作用 profile preflight，再运行固定 `git diff --check`。
- `main(argv: Sequence[str] | None = None) -> int`：验证脚本子进程入口，只接受 `--worktree` 和一个或多个 `--test-path`，向 stdout 输出单个 JSON 结果，不接受命令字符串。
- `build_sandbox_profile(worktree: Path, temp_home: Path, python_executable: Path) -> str`：限制测试进程读写 worktree/temp/toolchain，拒绝网络及生产用户数据访问。

- [x] **Step 1: 写网络/凭据/命令白名单失败测试**

```python
def test_validation_rejects_arbitrary_commands_and_test_paths(tmp_path):
    for path in ("../../data/private.py", "/tmp/evil.py", "--help", "tests/browser/test_live.py"):
        with pytest.raises(ValueError):
            validate_test_paths(tmp_path, [path])
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_validation.py::test_validation_rejects_arbitrary_commands_and_test_paths -q`
Expected: FAIL，因为验证器尚不存在。

- [x] **Step 3: 实现最小权限验证进程**

验证器只构建 argv，不接受任意命令字符串。为进程生成临时 HOME、最小环境和 sandbox profile；清除所有未列入 allowlist 的环境变量（包括 Provider key），设置 `PYTHONNOUSERSITE=1`、`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1`，cwd 为目标 worktree。沙箱拒绝网络及 worktree 外用户数据读写；先枚举已跟踪路径，再以 deny-by-exclusion 限制 worktree 内的 `data`、reports/caches、`.env*` 等保护路径内容读取与写入，同时禁止写入 `.git`、`AGENTS.md` 和 `scripts/pi_improvement`（项目单测仍可读取 AGENTS.md 来验证流程契约）；Pytest 仅获得保护目录的元数据以完成遍历，且关闭 cache provider、显式忽略保护路径。仅允许读取 Python/toolchain/dependencies 与未受保护的 worktree 内容，写入 worktree 中未受保护的代码及隔离 temp；子进程只显式 allow Python、Git、Node 与 `/usr/bin/env`；为测试框架 fake-process stub，额外许可隔离 temp 内的执行文件；`/bin/sh` 不允许。通过最小环境中的固定 `git --exec-path` 查询加入 Git 后端可执行文件；profile 用无副作用的 `python -c pass` 先行预检，沙箱拒绝执行时立即返回 blocked，不进入 pytest。Pi tool 将其运行 Node 的可执行目录加入最小 PATH，供受限 Node 单测使用。没有可用 `/usr/bin/sandbox-exec` 或 profile 拒绝执行时直接返回 blocked，不回退到无沙箱 pytest。验证器 Python CLI 仅输出一个 schema 化 JSON 结果；Pi tool 只把此结构化摘要返回模型。

- [x] **Step 4: 运行验证器单测和安全 smoke test**

测试 argv 不含 shell、环境中无 provider key、路径只在 allowlist 内、环境关闭 pytest 插件自动发现/cache provider、profile 中拒绝网络且沙箱缺失/预检拒绝时 fail closed。另在宿主侧运行临时 Git fixture 做真实 sandbox smoke，确认网络、用户目录/外部文件读写、受保护 data 与 `.env` 文件读写、控制器代码写入和 shell 均被拒绝；项目 AGENTS.md 只允许只读，不影响该文档的受限契约测试。由于 macOS 不允许从活动沙箱再嵌套启用 sandbox-exec，验证器通过 `PI_IMPROVEMENT_VALIDATION_SANDBOXED=1` 标记并跳过仅需嵌套沙箱的两项集成测试；这两项由宿主侧 smoke 单独验证。

Run: `python3 -m pytest tests/unit/test_pi_improvement_validation.py -q`
Expected: PASS；测试 fixture 不启动 Web 服务、不访问 Provider 或线上服务。

- [x] **Step 5: 提交**

```bash
git add docs/superpowers/plans/2026-10-22-pi-improvement-loop.md scripts/pi_improvement/pi_tools_core.mjs scripts/pi_improvement/validation.py tests/unit/test_pi_improvement_tools.py tests/unit/test_pi_improvement_validation.py
git commit -m "feat: sandbox offline improvement validation"
```

## Task 6: 五轮控制器、重试、提交与报告

**Files:**
- Create: `scripts/pi_improvement/controller.py`
- Create: `scripts/pi_improvement/reporting.py`
- Modify: `scripts/pi_improvement/cli.py`
- Modify: `scripts/pi_improvement/models.py` (include the user goal, per-round changed paths and per-call usage in the run report contract)
- Modify: `scripts/pi_improvement/pi_runner.py` (reuse the shared goal-length limit)
- Modify: `scripts/pi_improvement/worktree.py` (expose pre-validation changed-path safety check)
- Modify: `tests/unit/pi_improvement_testkit.py`
- Modify: `tests/unit/test_pi_improvement_worktree.py`
- Modify: `tests/unit/test_pi_improvement_cli.py` (assert the shared goal boundary)
- Create: `tests/unit/test_pi_improvement_controller.py`

**Interfaces:**
- `run_improvement_loop(config: RunConfig, repo_root: Path, dependencies: LoopDependencies) -> RunReport`
- `LoopDependencies` 是冻结 dataclass：`resolve_pi_cli: Callable[[], Path]`、`create_worktree: Callable[[Path, str, str], tuple[str, Path]]`、`run_pi_round: Callable[[Path, Path, str, Sequence[Path], str, int, int, Path], RoundReport]`、`run_allowed_validation: Callable[[Path, Sequence[str]], ValidationResult]`、`commit_round: Callable[[Path, int, str], str]`、`make_run_id: Callable[[], str]`。控制器只从该依赖对象执行外部操作，便于全程 fake 测试。
- `render_report(report: RunReport, validation_results: Sequence[ValidationResult]) -> str`：输出 Markdown，不含私有思维链、provider secret 或完整会话 transcript。

- [x] **Step 1: 写轮数、修复一次和无改进停止测试**

```python
def test_controller_commits_only_verified_rounds_and_stops_after_five(tmp_path):
    repo, dependencies = make_fake_dependencies(
        tmp_path,
        pi_reports=[improved_report(i) for i in range(6)],
        validation_results=[passed() for _ in range(6)],
    )
    report = run_improvement_loop(config(max_rounds=5), repo, dependencies)
    assert len(report.rounds) == 5
    assert len(report.commits) == 5
    assert dependencies.pi_invocations == 5
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_controller.py::test_controller_commits_only_verified_rounds_and_stops_after_five -q`
Expected: FAIL，因为 controller 尚不存在。另一个 pre-validation changed-path 检查测试在实现前因 helper 缺失失败。

- [x] **Step 3: 实现状态机**

每轮首个 `run_pi_round` 必须提交问题、假设、验收和建议测试文件。`no_issue` 无新改进时停止。`improved` 必须有 worktree diff，先检查全部 tracked/untracked changed paths、保护路径和 symlink destination，再运行离线沙箱验证；验证通过才由 controller commit。验证失败时仅再调用一次 Pi，输入原验收标准、失败测试路径和脱敏摘要；修复不能改变原验收标准；第二次仍失败则停止，不提交、不 reset、不清理。`blocked`、空 diff、受保护路径变更、无效验收、JSON/工具异常和超时均停止。任何终态都写脱敏 Markdown 报告并保留 worktree；报告记录目标、每轮假设/验收/摘要/变更路径、终态未提交路径、每次 Pi 调用的 usage（不可用则 unknown）、验证命令与结果、提交 SHA 和停止原因，不包含原始 validation transcript。报告以 run-id 唯一文件写在 `.worktrees/` 下与 worktree 并列（不在 Pi/测试沙箱可写范围）。

- [x] **Step 4: 运行状态机矩阵**

覆盖 max_rounds 1/5、no_issue、通过提交、首测失败/修复通过与测试路径并集、两次失败停止、验收条件漂移停止、无 diff、diff 超出保护区、Pi blocked/协议异常/超时、无效报告、验证环境 blocked、验证阶段新增保护路径、侧车报告写入及既有文件不覆盖、凭据脱敏、usage 缺失标 unknown 和禁止自动合并/重启。

Run: `python3 -m pytest tests/unit/test_pi_improvement_controller.py tests/unit/test_pi_improvement_worktree.py -q`
Expected: PASS；所有 Pi/Provider 调用均由 fake dependencies 截获。

- [x] **Step 5: 提交**

```bash
git add docs/superpowers/plans/2026-10-22-pi-improvement-loop.md scripts/pi_improvement/controller.py scripts/pi_improvement/reporting.py scripts/pi_improvement/cli.py scripts/pi_improvement/models.py scripts/pi_improvement/pi_runner.py scripts/pi_improvement/worktree.py tests/unit/pi_improvement_testkit.py tests/unit/test_pi_improvement_cli.py tests/unit/test_pi_improvement_worktree.py tests/unit/test_pi_improvement_controller.py
git commit -m "feat: bound Pi improvement rounds and verify each change"
```

## Task 7: CLI 集成、文档与端到端 fake 流程

**Files:**
- Modify: `scripts/pi_improvement/cli.py`
- Modify: `scripts/pi_improvement/worktree.py` (read-only base-ref preflight helper)
- Create: `docs/pi-improvement-loop.md`
- Modify: `docs/superpowers/DESIGN-REGISTRY.md`
- Modify: `tests/unit/test_design_registry.py`
- Test: `tests/unit/test_pi_improvement_cli.py`
- Test: `tests/unit/test_pi_improvement_worktree.py`
- Test: `tests/unit/test_pi_improvement_controller.py`

**Interfaces:**
- CLI 支持 `python3 -m scripts.pi_improvement.cli --goal "优化智能问答记忆" --context-file docs/superpowers/specs/2026-10-22-pi-improvement-loop-design.md --base-ref main --max-rounds 5`，输出 run id、分支、worktree、报告路径和停止原因；`--preflight` 只读检查启动条件，不创建 worktree 或调用模型。可选 `--run-id` 让调用方确定性指定唯一 run id。真实 Pi 可执行文件固定解析为 `pi`，不提供任意命令覆盖。
- 测试入口提供 `--help`、无效参数错误码和依赖注入入口；用户常规运行不会启用 mock Pi。

- [x] **Step 1: 写端到端 fake CLI 测试**

```python
def test_cli_passes_goal_and_limit_to_controller_without_live_provider(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(cli, "run_improvement_loop", lambda config, repo_root, dependencies: captured.update(goal=config.goal, rounds=config.max_rounds) or success_report())
    assert cli.main(["--goal", "优化记忆", "--max-rounds", "5"]) == 0
    assert captured == {"goal": "优化记忆", "rounds": 5}
```

- [x] **Step 2: 确认失败**

Run: `python3 -m pytest tests/unit/test_pi_improvement_cli.py::test_cli_passes_goal_and_limit_to_controller_without_live_provider -q`
Expected: FAIL，当前 CLI 集成尚未完成。

- [x] **Step 3: 完成入口和用户说明**

实现 `--goal-file`、repeatable `--context-file`、`--base-ref`、`--max-rounds`、`--round-timeout-seconds`、可选 `--run-id` 和只读 `--preflight`。在 `docs/pi-improvement-loop.md` 记录显式命令、安全限制、模型 API 成本、运行分支/worktree 与 `.worktrees/<worktree-name>-REPORT.md` 侧车报告位置和人工审查步骤；不得声称沙箱能完全抵御恶意代码。未合入前不修改 README 的功能说明或 FEATURE-CATALOG。更新设计台账阶段 1 计划链接；阶段 2 状态保持待实现。

- [x] **Step 4: 执行聚焦完整回归**

Run: `python3 -m pytest tests/unit/test_pi_improvement_cli.py tests/unit/test_pi_improvement_worktree.py tests/unit/test_pi_improvement_paths.py tests/unit/test_pi_improvement_tools.py tests/unit/test_pi_improvement_runner.py tests/unit/test_pi_improvement_validation.py tests/unit/test_pi_improvement_controller.py tests/unit/test_design_registry.py -q`
Expected: PASS。另运行 `python3 -m compileall -q scripts/pi_improvement`、`node --check scripts/pi_improvement/repo_path_guard.mjs`、`node --check scripts/pi_improvement/pi_tools_core.mjs`、`git diff --check`。不得调用真实 `pi` 或 Provider。

- [x] **Step 5: 提交**

```bash
git add scripts/pi_improvement docs/pi-improvement-loop.md docs/superpowers/DESIGN-REGISTRY.md docs/superpowers/plans/2026-10-22-pi-improvement-loop.md tests/unit/test_pi_improvement_*.py tests/unit/test_design_registry.py
git commit -m "feat: add bounded Pi improvement CLI and guide"
```

## 执行停止条件

- 任一安全路径、MCP/shell 禁用、OS sandbox、凭据剥离或 worktree 隔离测试失败：停止，不运行实际 Pi。
- 本机 Pi CLI 不支持明确列出的参数、无可用认证或 JSON 协议不匹配：停止并修正文档/实现，不换用 Codex 或其他 CLI。
- 不执行记忆阶段真实五轮，除非阶段 1 完整验证通过且用户再次确认阶段 2 启动。
