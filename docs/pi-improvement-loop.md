# Pi CLI 有界代码改进闭环

本工具由 gp-agent 的外层控制器调用本机 Pi CLI，在独立 Git worktree 中做最多 20 轮小型代码改进。每一轮都必须提交结构化问题报告；改动只在固定离线测试沙箱通过后才提交到本地运行分支。它不会自动合并到 `main`、推送远端或重启服务。

> **阶段边界：** 本工具只提供阶段 1 的执行机制；智能问答个人记忆（阶段 2）属于独立实现，开始和后续真实 Pi 调用均须有用户授权。当前阶段状态、授权和运行产物以 [`DESIGN-REGISTRY.md`](superpowers/DESIGN-REGISTRY.md) 为准。

## 运行前检查

从仓库根目录运行只读 preflight：

```bash
python3 -m scripts.pi_improvement.cli --preflight --base-ref main --run-id preflight-check
```

它检查当前目录是否属于 Git 仓库、基准 ref 是否为已提交对象、本机 Python/Git/Node、macOS `sandbox-exec`、固定工具扩展及离线验证脚本，以及 Pi CLI 可执行文件和版本；提供 `--run-id` 时还只读检查目标分支、worktree 和报告 sidecar 是否冲突，并汇总当前 `main` worktree 的改动数量（不输出用户文件名）。Pi 版本检查使用隔离临时 HOME，不会创建仓库 worktree，也不会调用模型。preflight **不验证 Provider 凭据、额度、网络可用性或模型质量**，也不证明实际 sandbox profile 一定可执行；实际验证时 profile 预检失败会 fail closed，不会退回无沙箱 pytest。省略 `--run-id` 时，输出会明确标记运行目标未检查。

本工具需要本机 `pi` 命令及其正常 Provider 配置。实际运行会产生模型 API 调用与费用；请先确认当前 Pi 配置、授权和预算。preflight 不会替你做这一步。

## 需求沟通与 loop 交接

对于需要持续改进的目标，先与用户沟通收敛目标、范围、成功标准和授权预算；达成一致后，把简洁的目标与边界写成仓库内已提交的 Markdown 输入，用 `--goal-file` 交给 loop，并用 `--context-file` 引用必要的设计/计划。文档应解释“要改善什么、什么算有证据的改善、哪些是不可突破的安全边界”，不应预先指定每轮要改的文件、实现方式或题目清单。

输入获用户确认并通过 preflight 后，直接启动 loop；不要在每轮之间额外要求用户逐次批准。由 loop 根据代码、测试和报告自主检查问题、选择下一项改进、验证并继续，直到 `no_issue`、达到已授权轮数或 loop 自身报告阻塞。跨多个 run 的预算由外层按已授权总额记录；每个 run 遵循本工具最多 20 轮的限制，在批次边界检查报告后继续。若目标、权限、安全边界或预算需要变化，再回到用户沟通确认。保持本工具固有的沙箱、测试、数据保护和不自动合并/push/重启规则，不额外叠加与目标无关的停机条件。

## 启动改进闭环

用明确目标启动，默认最多 20 轮，每轮 Pi 进程默认超时 1200 秒：

```bash
python3 -m scripts.pi_improvement.cli \
  --goal "检查并修复一个可复现的 CLI 输入校验问题" \
  --context-file docs/superpowers/specs/2026-10-22-pi-improvement-loop-design.md \
  --base-ref main \
  --max-rounds 20
```

目标也可来自仓库内的文本/Markdown 文件（最多 6000 个字符）：

```bash
python3 -m scripts.pi_improvement.cli \
  --goal-file docs/superpowers/specs/2026-10-22-pi-improvement-loop-design.md \
  --context-file docs/superpowers/plans/2026-10-22-pi-improvement-loop.md \
  --run-id loop-review-1
```

`--context-file` 可重复，所有目标/上下文文件必须是仓库内未受保护的常规文件；不接受符号链接逃逸、父目录遍历、`.env*`、`AGENTS.md`、控制器代码、数据目录或 Git/worktree 路径。CLI验证后只向控制器传递repo-relative context路径，新建目标worktree从指定base ref读取对应文件；若文件不在base中，会在启动Pi子进程前停止。上下文总量另受runner字节上限约束。`--run-id` 仅接受小写字母、数字和连字符；同名分支或 worktree 已存在时运行会停止，不覆盖旧内容。

可用 `--help` 查看参数。`--max-rounds` 只接受 1–20，`--round-timeout-seconds` 必须为正整数；不提供任意 Pi 可执行文件或任意 shell 命令覆盖。

## 运行产物与人工审查

每次运行创建本地分支 `agent/pi-improvement-<run-id>` 和 `.worktrees/pi-improvement-<run-id>/`。每轮最多一次初始 Pi 调用；验证失败时最多再调用一次 Pi 修复；若任一 Pi 调用以 `extension_error` 失败，控制器先确认 worktree 未触及保护路径，再在该改进轮内自动重试一次（重试额度由同一轮共享）。第二次 `extension_error` 即停止；其他错误类别保持原停止策略。重试不增加改进轮序号，但每次 Pi 调用及其 usage/诊断分别记录；所以 20 轮理论上最多 60 次模型调用。只有固定离线验证通过的改动才会由控制器提交；未通过、超时、协议错误或安全检查阻断时，不会提交该轮，也不会 reset/清理 worktree。

运行后检查 CLI JSON 中的 `stop_reason`、分支和报告路径。脱敏 Markdown 报告与 worktree 并列：

```text
.worktrees/pi-improvement-<run-id>-REPORT.md
```

报告包含目标、各轮结构化摘要/假设/验收、变更路径、Pi usage（不可获得则标记 unknown）、验证命令/结果、已提交 SHA、剩余未提交路径和停止原因。Pi 失败时仅写入 allowlist 错误类别、终止原因、退出码、stderr 是否出现；若错误事件含 usage 元数据则照常记录，否则仍为 unknown。原始 provider 错误文本和 stderr 仅用于进程内分类，不写入报告或日志；也不保存完整对话 transcript 或私有思维链。失败时请先阅读报告，再检查 worktree 中未提交的改动；该目录会保留供人工审查。

固定验证器的输出捕获上限为 256 KiB，只用于限制进入对话上下文的文本量，不参与通过判定：超出后保留 192 KiB 头部和 64 KiB 尾部并写明省略字节数，`passed` 仍以 pytest 与 `git diff --check` 的退出码为准。所以「输出太长」不再把已通过的验证变成失败；如果报告中的验证输出带 truncation 标记，应以同一命令的退出码和 pytest 汇总行为准。

`no_issue`（没有可验证的问题）和 `max_rounds`（达到轮数上限）返回码为 0。其他停止原因返回非零，但仍会尽可能生成报告；preflight 失败返回 1，参数或输入错误返回 2。返回码 0 不代表已合入主分支。

每轮通过验证后只在隔离分支创建本地提交。审查时可运行：

```bash
git -C .worktrees/pi-improvement-<run-id> status --short
git -C .worktrees/pi-improvement-<run-id> log --oneline --decorate -5
git diff main...agent/pi-improvement-<run-id>
```

合并、推送和清理需由用户按审查结果另行处理；本工具不会代做。不要删除含未提交或忽略数据的 worktree。

## 权限与安全边界

- `repo_search` 的 `path` 可为目录或单个常规文件；目录搜索保持递归，单文件搜索不扩展到相邻文件。两种方式均遵循忽略规则、路径保护、大小/输出上限，且不跟随符号链接。`repo_read` 对不超过 24 KiB 的文件默认保持原始全文读取；更大的文件按 1-based `start_line`/`max_lines` 分段读取，`max_lines` 为 1–250，省略时默认读取首 250 行。单文件读取扫描上限为 4 MiB，每次结果最多 24 KiB；超过上限的单行会明确拒绝，不会静默截断行。读取路径保护策略不变。`repo_edit` 仅对已存在常规文件执行唯一精确替换，文件/写回上限320 KiB；`repo_write`仍限制128 KiB。
- Pi CLI 使用固定的 JSON one-shot 参数、固定工具扩展和 7 个 allowlist 仓库工具；不注册 shell、任意进程、MCP、自动扩展/skills/context discovery 或通用网络工具。目标及仓库内容按数据处理，不能改变这些外层边界。
- worktree 工具将文件读写限制在目标 worktree 内，并拒绝保护路径、越界路径和解析到受保护目标的 symlink；Git 参数固定、禁用 hooks/fsmonitor 等用户钩子行为。
- 测试仅能通过固定 pytest 路径 allowlist 和固定 `git diff --check` 执行。测试进程使用剥离 Provider 凭据的最小环境，在 macOS sandbox 中限制网络、宿主文件访问和受保护 worktree 路径；沙箱不可用或 profile 预检失败时拒绝测试，不回退到无沙箱运行。
- **这不是针对恶意代码的完整 OS 隔离保证。** Pi CLI 进程本身继承启动用户的宿主权限；工具 allowlist 和测试 sandbox 用于缩小可用能力与执行范围，不保证抵御 Pi/Node、内核、sandbox 实现漏洞或所有恶意输入。只对可信项目、受审查目标和可恢复的数据运行。不要把主机密钥/敏感数据作为目标或上下文提供。
- 验证只覆盖本次改动及计划列出的聚焦单测，不会自动发起真实行情/财报/Provider 请求，也不证明模型答案质量。
